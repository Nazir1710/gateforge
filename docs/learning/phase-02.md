# Phase 2 · API keys and distributed rate limiting

Phase 2 puts two questions in front of the Phase 1 proxy: *who is calling and may they call this?* and *have they called too much?* The [README](../../README.md) is the reference for configuration and status codes; this note explains why it works that way. The request order is in the [architecture](../ARCHITECTURE.md).

## Authentication versus authorization

**Authentication** establishes identity. **Authorization** decides what that identity may do. In GateForge:

| | Authentication | Authorization |
| --- | --- | --- |
| Question | Is this a live key we issued? | May this client call `{service}`? |
| Input | `X-API-Key` | The record's `services` list and the URL |
| Failure | `401` with `WWW-Authenticate` | `403` |
| Code | `Authenticator.authenticate()` | `Principal.allows()` |

`401` means "I don't know who you are"; `403` means "I know, and the answer is no". Forbidden and unknown services both return `403` to a restricted key, so it cannot discover which services exist. Upstreams still need their own authorization: GateForge controls which *service* is reachable, not which records inside it.

## API key lifecycle and secure storage

1. **Generate.** `generate_key()` uses `secrets`, the operating system's cryptographic randomness. `random` is predictable and must never create credentials.
2. **Deliver once.** `keygen` prints the key and its record. The gateway never needs the key again.
3. **Store a digest.** The record holds `sha256(key)`. Someone who reads the configuration cannot use it to authenticate.
4. **Verify.** Parse the id, find the record, hash the presented key, compare digests.
5. **Expire or revoke.** Expiry is checked per request. Revocation is a record change that applies on restart.
6. **Rotate.** Two records may share a `client`, so old and new keys overlap without doubling the quota.

**Why SHA-256 and not bcrypt or Argon2?** Slow password hashes exist because people choose guessable passwords, so each guess must be expensive. A GateForge secret is 256 random bits; no hash speed makes that searchable. A slow hash here would also run on every request, blocking the event loop and handing attackers a cheap way to burn CPU. This reasoning does not transfer to passwords.

**Why an id plus a secret?** The id finds one record without hashing against every record, and it is a safe handle to mention when discussing a key. The digest covers the whole key, which binds the secret to its id.

**Timing attacks.** `==` can return early at the first differing byte, so response time may leak how much matched. `hmac.compare_digest` takes time independent of where the inputs differ. An unknown id is compared against a dummy digest so it does not take a visibly shorter path. The dictionary lookup on the id is not constant time, which is acceptable because the id is not the secret. This reduces the signal; it is not a claim of measured, identical timing.

**Leakage paths** and what closes them:

| Path | Control |
| --- | --- |
| Forwarding to upstream | `x-api-key` is in `CLIENT_HEADERS_TO_REPLACE` |
| Logs | Keys and headers are never logged; records hide the digest from `repr` |
| Error responses | One fixed `401` message; configuration errors name a record index and field, never a value |
| Repository | Only hashes belong in configuration; tests generate keys at run time |
| URLs | Query parameters are not accepted as credentials |

Plain HTTP exposes the header to anyone on the network path. TLS must be in front of any non-local deployment.

**A subtle configuration hazard:** JSON parsers keep the last of two duplicate fields, so `"revoked": true, ..., "revoked": false` would silently un-revoke a key. A misspelled `"revokd"` would be ignored the same way. Both stop startup.

## Token bucket

A bucket has a `capacity` (largest burst) and a `refill_rate` (sustained requests per second).

```text
tokens = min(capacity, tokens + elapsed * refill_rate)
if tokens >= 1: tokens -= 1, allow
else:           reject; retry after (1 - tokens) / refill_rate
```

With capacity 5 and rate 1, starting full:

| Time (s) | Event | Tokens after |
| --- | --- | --- |
| 0 | 5 requests, all allowed | 0 |
| 0 | 6th request rejected, retry in 1 s | 0 |
| 2.5 | 2 requests allowed | 0.5 |
| 100 | idle; refill is capped | 5 |

Refill is **lazy**: no timer adds tokens. Each request computes what has accrued since the last consumption, so storage is two numbers per bucket and idle clients cost nothing. Fractions are kept, or a rate below one token per request interval would never refill. A small epsilon absorbs float error. If the clock steps backwards, no tokens are granted and the stored timestamp does not move back.

## Alternatives

| Algorithm | Idea | Strength | Weakness |
| --- | --- | --- | --- |
| Fixed window counter | Count per calendar window | One counter, trivial | Up to 2× the limit across a boundary |
| Sliding window log | Keep a timestamp per request | Exact over any window | Memory grows with the limit |
| Sliding window counter | Weight the previous window into the current one | Cheap, smooths the boundary | Approximate |
| Leaky bucket (queue) | Queue requests and drain at a fixed rate | Smooth output to the upstream | Adds latency; queue needs bounds |
| Leaky bucket (meter) | A level that drains over time; reject on overflow | Same limiting behaviour as a token bucket | Mirror-image framing, easy to confuse with the queue |
| GCRA | Store one "theoretical arrival time" | One value per key | Less intuitive to read and explain |
| **Token bucket** | Spend accrued tokens | Allows bursts while bounding the average; small state | Two parameters to tune; a full bucket permits a spike |

Token bucket suits an API gateway: real clients are bursty, and capacity and sustained rate are separately adjustable.

## Redis fundamentals

Redis is an in-memory data store that executes commands on a single main thread. The pieces used here:

- **Hash** (`HMGET`, `HSET`): stores `tokens` and `updated_at` per bucket.
- **TTL** (`PEXPIRE`): removes a bucket once it would be full again, since a full bucket and a missing one behave identically. This is the cleanup mechanism.
- **Lua scripting** (`EVALSHA`): runs a script on the server. The client sends the script's SHA-1 and reloads it if the server's cache was flushed, for example by a restart.
- **`TIME`**: the server's clock.
- **Eviction policy**: what Redis does when memory is full. `noeviction` rejects writes; other policies delete keys, which here would reset limits.
- **Persistence** (RDB, AOF): off in the sample. A restart forgets consumption.

## Atomic operations and race conditions

The naive version has a check-then-act race:

```text
replica A: read tokens = 1        replica B: read tokens = 1
replica A: 1 >= 1, write 0        replica B: 1 >= 1, write 0     -> 2 requests for 1 token
```

`INCR` is atomic but cannot express "refill, compare, then consume". Options:

| Approach | Trade-off |
| --- | --- |
| Distributed lock | Extra round trips and lock expiry problems |
| `WATCH` / `MULTI` | Optimistic; retries pile up exactly when a client is hammering one key |
| **Lua script** | One round trip; Redis runs nothing else meanwhile. Scripts must stay short |

Atomic here means no interleaving. Redis does **not** roll back writes if a script fails halfway. The Phase 3 audit added a preflight that checks stored values and Redis 7 write permissions for every affected key before any write. The existing Redis keys and hash fields remain compatible across the upgrade.

The same all-or-nothing rule covers two buckets: if the service bucket is empty, the client bucket is not charged.

The memory store needs no lock because `consume()` has no `await` between reading and writing, so the event loop cannot switch tasks in the middle. It is not safe to share between threads. Adding an `await` there would reintroduce the race.

## Distributed rate limiting

With per-process buckets, N replicas allow about N times the limit. Sharing state in Redis fixes that, at the price of a network round trip per admitted or limited request and a dependency that can fail.

- **One clock.** Replicas' clocks drift. The script uses Redis `TIME`, so elapsed time is measured by one machine. Tests override it.
- **Floats.** Redis truncates Lua numbers to integers in replies and formats them imprecisely by default, so values are written and returned with `%.17g`.
- **Cluster hash tags.** Keys look like `gateforge:ratelimit:{client}:service:demo`. Only the braced part is hashed, so a client's buckets share a slot and one script may touch both. Cluster mode itself has not been implemented or tested.
- **Failover.** Redis replication is asynchronous; a promoted replica may miss recent consumption. Rate limiting tolerates this better than billing would.
- **Hot keys.** One very busy client concentrates load on one shard.

## Failure handling and trade-offs

| Policy when the store is down | Availability | Protection |
| --- | --- | --- |
| **Fail closed** (chosen) | Proxy returns `503` | Limits are never bypassed |
| Fail open | Unaffected | An outage, possibly one an attacker caused, removes all limits |
| Fall back to local buckets | Mostly unaffected | Limits become approximately N times looser, with more code paths |

Fail closed makes Redis part of the request path's availability. That is the deliberate cost. Supporting decisions:

- A 0.5-second bound on the whole store call, so a hung Redis does not hold slots indefinitely. Store-owned timeouts, pool limits, and retry settings take precedence over Redis URL options.
- No automatic retry: if the reply is lost after the script ran, a retry would charge twice.
- A blocking connection pool, so a burst waits briefly instead of failing immediately.
- redis-py 5.0.2 or newer: with 5.0.1, the test against an unresponsive server hung past its deadline because cancelling a connection attempt deadlocked the blocking pool.
- `503`, not `429`: the client did nothing wrong.
- Only the exception type is logged, because messages can include connection details.

Other trade-offs: keys load at startup (simple, but revocation needs a restart); a rejected request writes nothing (cheaper, and no drift from repeated tiny refills); unauthenticated floods are not limited, since there is no client to charge and source addresses are unreliable behind proxies.

## Source walkthrough

1. [`create_app()`](../../gateforge/main.py) loads settings, builds the `Authenticator`, and opens the store in the lifespan.
2. [`ProxyRoute.handle()`](../../gateforge/access.py) authenticates, authorizes, takes a concurrency slot, asks the limiter, and wraps `send` to add headers to whatever response follows.
3. [`Authenticator.authenticate()`](../../gateforge/auth.py) enforces one header, the key pattern, constant-time comparison, revocation, and expiry.
4. [`RateLimiter.check()`](../../gateforge/ratelimit.py) picks the client bucket and any service bucket, then reports the most restrictive one.
5. [`MemoryStore.consume()`](../../gateforge/memory_store.py) and [`CONSUME_SCRIPT`](../../gateforge/redis_store.py) implement the same refill rule.
6. [`request_headers()`](../../gateforge/proxy.py) strips the credential.
7. [`load_api_keys()` and friends](../../gateforge/config.py) reject bad configuration at startup.

Tests worth reading: `StoreContract` in [`tests/support.py`](../../tests/support.py) controls time instead of sleeping; [`tests/test_redis.py`](../../tests/test_redis.py) covers two replicas on one limit, a refused connection, and a silent server; `LeakageTests` in [`tests/test_access.py`](../../tests/test_access.py) searches forwarded headers, responses, and debug logs for the secret.

## Interview questions

### Basic

1. **Authentication or authorization: which produces `401` and which `403`?** Authentication `401`, authorization `403`.
2. **Why store a hash of an API key?** So that leaked configuration does not yield usable credentials.
3. **What do capacity and refill rate control?** Burst size and sustained rate.
4. **What should a `429` tell the client?** That it is limited and, through `Retry-After`, when to try again.

### Intermediate

5. **Why is a fast hash acceptable for API keys but not passwords?** Entropy: random 256-bit secrets cannot be guessed; human passwords can.
6. **What does `compare_digest` defend against?** Learning a secret value from how long comparison takes.
7. **Why limit by client rather than by key or IP?** Rotation should not add quota, and many callers can share an IP.
8. **How does a fixed window allow twice the limit?** A full burst just before the boundary and another just after.
9. **Why refill lazily?** No timers, constant state per bucket, no cost while idle.
10. **Why may an idle bucket be deleted?** Once full it is indistinguishable from a new one.
11. **Why authenticate before reading the body?** Anonymous callers should not consume buffers or upload time.

### Advanced

12. **Show the race in read-then-write limiting and two ways to fix it.** See above: Lua script, or optimistic transactions with retries.
13. **Is a Lua script a transaction with rollback?** No. It is isolated from other commands, but completed writes stay.
14. **Fail open or fail closed?** It depends on what the limit protects. Name the cost of each, and why this gateway rejects.
15. **A request times out calling Redis. Was a token consumed?** Unknown. Not retrying errs towards charging the client once.
16. **Why use Redis `TIME`?** Replica clock skew would otherwise create or destroy tokens.
17. **What breaks moving to Redis Cluster?** Multi-key scripts need one hash slot; hence the hash tag. Failover can still lose writes.
18. **How would an eviction policy bypass limits?** An evicted bucket is recreated full.
19. **How would you revoke keys without a restart?** A shared key store or a reload signal; then decide cache lifetime and behaviour when that store is down.
20. **The limiter's round trip is now the bottleneck. What next?** Measure first. Options include reserving token batches per replica, trading accuracy for fewer calls.
21. **Why check the rate limit after taking a concurrency slot? What could go wrong the other way round?** A `503 busy` request would spend a token, and store calls would be unbounded.
