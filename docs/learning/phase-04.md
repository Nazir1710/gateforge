# Phase 4 · Response caching and circuit breakers

Phase 4 asks two questions before the gateway contacts an upstream: *do we already know the answer?* and *is it worth asking this instance?* The [README](../../README.md) is the reference for configuration and exact rules; this note explains why it works that way. The request order is in the [architecture](../ARCHITECTURE.md).

## Caching fundamentals

A cache keeps the result of work so it can be reused. It buys lower latency and less upstream load, and pays for it in **staleness** (the copy can be older than the truth), memory, and a new way to be wrong: handing one caller something meant for another. The last one is why this gateway's rules all lean towards not caching.

- **Hit:** answered from the cache. **Miss:** fetched and possibly stored. **Bypass:** the cache takes no part.
- **Hit ratio** is hits over lookups. It depends on how often identical requests repeat within one TTL, so it has to be measured per workload. No ratio or speed-up is claimed here, since none was measured.

## Cache-aside

The application, not the cache, is responsible for filling it:

```text
entry = cache.get(key)
if entry: return entry
response = upstream(request)
if cacheable(response): cache.set(key, response, ttl)
return response
```

| Pattern | Who loads and writes | Fit |
| --- | --- | --- |
| **Cache-aside** (chosen) | The application, on a miss | A gateway in front of data it does not own |
| Read-through | The cache itself on a miss | A cache library that knows the data source |
| Write-through | Writes go to cache and store together | The writer owns both and wants fresh reads |
| Write-behind | Cache accepts the write and flushes later | Write-heavy work that can tolerate loss |

Cache-aside also fails well: if the cache is gone, the same code path still reaches the upstream.

## HTTP caching

HTTP already lets both sides say what may be reused ([RFC 9111](https://www.rfc-editor.org/rfc/rfc9111.html)). A gateway cache is a **shared** cache: it serves many users, so it must be stricter than a browser's private cache. The pieces GateForge honors:

| Signal | Meaning | What GateForge does |
| --- | --- | --- |
| `max-age`, `s-maxage`, `Expires` | How long the reply stays fresh; `s-maxage` is for shared caches | Uses them, capped by the configured TTL |
| `Age` | Time already spent in earlier caches | Subtracts it |
| `private`, `no-store` | Not for shared caches; do not keep it | Does not store |
| `no-cache` | Store, but check with the origin before every reuse | Does not store, because there is no revalidation |
| `Vary` | Which request headers change the answer | All forwarded headers are in the key; `*` is not stored |
| `Set-Cookie` | Creates a session for one caller | Never stored |
| Request `no-cache`, `max-age` | The caller wants something fresher | Fetches, or accepts only a young enough entry |

**Why put every forwarded header in the key instead of reading `Vary`?** A `Vary`-based cache needs two steps: look up which headers matter for this URL, then build the key. An upstream that forgets `Vary` then leaks one variant to another. Hashing everything the upstream receives is one step and cannot be wrong that way: the same input gets the same entry. The price is fewer hits, since any changing header (a request id, a slightly different `User-Agent`) makes a new entry.

**A bug found while building this.** The first key also included the caller's `Cache-Control`. A request with `no-cache` therefore refreshed an entry under a key that ordinary requests never looked up, so the "refresh" changed nothing they saw. Cache directives are instructions to the cache, not part of the question being asked, so the gateway now consumes them: not forwarded and not hashed. The lesson is that a key must contain what determines the answer, and nothing else.

## TTL and LRU eviction

They solve different problems. **TTL** bounds how stale an entry may be. **LRU** bounds how much memory the cache takes by dropping what was used longest ago.

`MemoryCache` is an `OrderedDict`: `move_to_end` on a hit and remove from the front when over budget, both constant time. It counts **bytes**, not entries, because one large response costs more than many small ones, and charges a fixed overhead per entry so tiny entries cannot grow without limit. Expiry is lazy: a dead entry is removed when it is next looked up, or pushed out by newer ones.

| Policy | Idea | Weakness |
| --- | --- | --- |
| **LRU** | Drop the least recently used | One scan over many keys flushes the useful ones |
| LFU | Drop the least often used | Old popular entries linger; needs counters |
| FIFO | Drop the oldest insert | Ignores use |

Expiry uses a monotonic clock, so a wall-clock jump cannot extend or cut short an entry. `Age` uses wall-clock time, because Redis entries are read by other processes.

## Cache invalidation

The hard part is knowing when a copy became wrong. GateForge combines:

1. **TTL**, the backstop that needs no knowledge at all.
2. **Write-through invalidation:** an unsafe method drops the service's entries *before* its reply is sent, so the writer's next read is fresh.
3. **Manual** invalidation for changes the gateway cannot see.

It invalidates the whole service because it cannot know that `POST /orders` also changes `/users/7/summary`. That is safe and coarse; a write-heavy service gets few hits.

The write outcome matters. Failed connection establishment means the request was not sent, so entries stay. A timeout, a lost connection or an application error can occur after a mutation. Phase 5 therefore invalidates conservatively even on a `4xx` response.

**The read-write race:**

```text
read A:  miss, asks upstream (old data)
write B: applies, invalidates
read A:  reply arrives, stores old data      <- stale until TTL
```

The fix is a **generation token** per service. The reader remembers the token from its lookup. Phase 5 makes Redis check that token and store the entry in one operation so an old fill cannot overwrite a new one. Random tokens ensure an evicted generation cannot reappear when it is recreated. The [Phase 5 notes](phase-05.md) describe recovery when invalidation itself fails.

## Cache stampedes

When a popular entry expires, every concurrent request misses together and hits the upstream at once, just when it is least able to cope. Options:

| Approach | Trade-off |
| --- | --- |
| **Request coalescing** (chosen, per worker) | One fetch per key per worker; simple, no extra store calls |
| Distributed lock | One fetch across replicas; lock expiry and failure cases |
| Serve stale while refreshing | No waiting; callers get old data |
| Jittered or early expiry | Spreads refreshes; does not stop a cold start |

Two details make coalescing safe. A waiter receives the leader's reply **only if it was storable**, because a `private` or `Set-Cookie` reply belongs to one caller. And waiters `shield` the shared future, so one caller disconnecting cannot cancel the result for the rest. The cost is that if the reply turns out to be uncacheable or the leader fails, the waiters each fetch for themselves, having waited first.

## Distributed caching

| | `memory` | `redis` |
| --- | --- | --- |
| Shared between replicas | No | Yes |
| Invalidation reaches | This process | Everyone |
| Extra latency | None | A network round trip per lookup |
| Fails | With the process | On its own; the gateway bypasses it |

**Two Redis failure policies in one gateway.** The rate limiter fails **closed**, because serving an unmetered request removes a protection. The cache fails **open** to the upstream, because a miss is always a correct answer. That only holds if the two cannot take each other down, hence separate Redis servers: the limiter needs `noeviction`, the cache wants `allkeys-lru`, and a cache filling a `noeviction` server would make the limiter reject everything.

Entries are a JSON header plus raw bytes. `pickle` would be shorter and would let anyone who can write to Redis run code in the gateway.

## Circuit breaker

Calling a failing dependency wastes time, holds connections and slots while waiting for timeouts, and keeps load on something trying to recover. A circuit breaker stops calling for a while, then tests carefully.

```mermaid
stateDiagram-v2
    [*] --> CLOSED
    CLOSED --> OPEN: N consecutive failures
    OPEN --> HALF_OPEN: recovery timeout passed and a request arrives
    HALF_OPEN --> CLOSED: trial succeeds
    HALF_OPEN --> OPEN: trial fails
```

- **CLOSED:** traffic flows; consecutive failures are counted and any success resets the count.
- **OPEN:** the instance is skipped. Nothing is sent to it.
- **HALF_OPEN:** a limited number of real requests are let through as trials.

The transition out of `OPEN` is lazy: no timer runs, and the next selection after the timeout makes it.

**Only infrastructure failures count.** A `404` or `401` shows the instance working correctly. Counting them would let any caller open everyone's circuit with bad requests. `500` is not counted either: it is usually one request hitting one bug. The trade-off is that an instance answering only `500` stays in rotation. A caller disconnecting says nothing about the upstream and counts as neither.

**The total deadline** needs care. If 15 seconds expire on an instance, that is a failure, or a hanging instance would never open its circuit. If a failover reached the alternate with one second left, blaming it would be wrong, so expiry counts only when the attempt had at least half the budget.

**Consecutive failures or a failure rate?** Consecutive is simple and deterministic, but an instance failing every other request never trips it. A rate over a sliding window catches that and needs a minimum volume, window bookkeeping, and more to tune.

## Fault tolerance and cascading failures

A cascading failure is one component's failure causing the next: an upstream slows, gateway slots fill with waiting requests, callers time out and retry, the load moves to the survivors, and they fall over too. Each defense here cuts one link:

| Defense | Link it cuts |
| --- | --- |
| Deadlines | Waiting forever |
| Concurrency ceiling | Unbounded queueing |
| Rate limiting | One caller's flood |
| Health checks and circuit breakers | Sending work to what is broken |
| One safe retry, no more | Retry amplification |
| Cache | Repeated work |

The breaker never adds an attempt. It only removes candidates, so the Phase 3 bound of two attempts per request, for bodyless safe methods after a connection failure, still holds. If every circuit is open the gateway answers `503` with `Retry-After` rather than trying anyway. That sheds load, at the price of rejecting requests that might have succeeded.

## Health checks versus circuit breakers

They look alike and answer different questions.

| | Active health check | Circuit breaker |
| --- | --- | --- |
| Question | Does `/health` answer? | Are real requests succeeding? |
| Signal | Probes (passive failures also count) | Real requests only |
| Recovery | Consecutive successful probes | A real trial request |
| Works when idle | Yes | No |

GateForge keeps them separate and requires both. Suppose an instance's database connection is broken while `/health` still returns `200`. Passive checks may exclude it briefly, then two good probes restore it, and it fails again. The breaker is not moved by probes, so it stays open until a real request succeeds. In the other direction, probes remove a dead instance before any caller reaches it.

The interaction has a subtlety. With both enabled and default settings, the health threshold (2) is lower than the breaker's (5), so health usually acts first, and a flapping instance needs several rounds before the breaker accumulates enough failures. Failures accumulate across health exclusions, because only a success resets them.

## Concurrency

One worker runs one event loop, and tasks switch only at `await`. Code that checks and changes state with no `await` in between is atomic, with no lock:

- `lease()` and `Permit` take a half-open trial place in the same step that checked it was free. Hundreds of concurrent requests cannot all become the "one trial".
- `MemoryCache` methods contain no `await`.
- The in-flight map is checked and filled without yielding.

This does not survive threads, and it says nothing about other workers. Two more hazards are about *time* and not parallelism: a result arriving after the state changed (generation numbers, in both the breaker and the cache) and cancellation (`finally` returns trial places and removes flights).

## Engineering trade-offs

| Decision | Gained | Given up |
| --- | --- | --- |
| Opt-in caching, `client` scope by default | No accidental cross-client sharing | Fewer hits until configured |
| TTL applies when the upstream sends no freshness headers | Works with upstreams that send none | The operator must know the service is safe to cache |
| All forwarded headers in the key | No `Vary` mistakes | Lower hit ratio |
| Service-wide invalidation | Related entries miss after a successful rotation | Writes flush a lot |
| Per-worker breaker state | No shared store on the routing path | Each worker learns separately; N workers send up to N sets of trials |
| Breaker on by default for service objects | Protection without configuration | A behavior change for existing pools |
| No revalidation or stale serving | Far less code to get wrong | Every expiry is a full fetch |

## Phase 3 review

Selection, failover limits, the shared deadline, and once-per-request quota accounting were read through and left as they were. One defect was confirmed by running it: `probe_backend()` caught timeouts and HTTP errors only. Any other exception escaped into the `TaskGroup`, which cancelled its siblings **and the lifespan task that owned the HTTP client**. `/health` kept returning `200` while every proxy request failed with `500`. The fix records a failed probe and logs the exception type, with a regression test. The general lesson: in structured concurrency a child's unhandled error is the parent's error, so long-running loops need a boundary of their own.

## Source walkthrough

1. [`request_policy()`, `response_lifetime()`, `cache_key()`](../../gateforge/cache_policy.py) are pure functions holding every caching rule.
2. [`ResponseCache`](../../gateforge/cache.py): `plan()`, `lookup()`, `coalesce()`, `invalidate()`.
3. [`MemoryCache`](../../gateforge/memory_cache.py) and [`RedisCache`](../../gateforge/redis_cache.py) implement one `CacheStore` contract.
4. [`forward()`](../../gateforge/proxy.py) orders lookup, availability, deadline, and invalidation; `exchange()` classifies each outcome for health and breaker.
5. [`CircuitBreaker` and `Permit`](../../gateforge/circuit.py) are the whole state machine.
6. [`BackendPool._candidates()`](../../gateforge/balancing.py) is where health and circuit state combine.
7. [`ProxyRoute.handle()`](../../gateforge/access.py) shows that authentication, authorization, and quota finish before any of this runs.

Tests worth reading: [`test_circuit.py`](../../tests/test_circuit.py) drives the states with a fake clock; [`test_breaker_routing.py`](../../tests/test_breaker_routing.py) covers concurrent trials and probe interaction; [`test_cache.py`](../../tests/test_cache.py) covers isolation, stampedes, the read-write race, and outages; `CacheContract` in [`support.py`](../../tests/support.py) runs the same checks against both stores.

## Interview questions

### Basic

1. **What is a cache hit, miss, and bypass?** Served from cache, fetched because absent, or deliberately not involving the cache.
2. **What is cache-aside?** The application checks the cache, fetches on a miss, and fills the cache itself.
3. **TTL or LRU?** TTL limits age; LRU limits memory. Most caches need both.
4. **Name the three breaker states.** Closed (traffic flows), open (rejected), half-open (limited trials).
5. **Why should a `Set-Cookie` response never be shared?** It would hand one caller's session to another.

### Intermediate

6. **What is the difference between `no-cache` and `no-store`?** `no-cache` may be stored but must be revalidated before reuse; `no-store` must not be kept.
7. **Why check authentication before the cache?** Otherwise a hit serves data to someone who was never allowed to ask.
8. **What belongs in a cache key?** Everything that can change the answer: method, path, query, relevant headers, and identity when the answer is per-caller.
9. **What is a cache stampede and how do you limit it?** Many simultaneous misses for one key; coalesce, lock, serve stale, or jitter expiry.
10. **Why must a breaker not count `4xx`?** They are the caller's fault, and counting them lets one caller cut off everyone.
11. **Health check or circuit breaker?** Probes test reachability, breakers judge real requests. An instance can pass one and fail the other.
12. **Why limit half-open trials?** A recovering instance should not receive the full backlog at once.

### Advanced

13. **A read misses, a write invalidates, then the read stores. What happens?** Stale data, unless stores are tied to a generation that the write replaced.
14. **Why random generation tokens instead of a counter?** An evicted counter restarts and can revive old entries.
15. **Should the cache and rate limiter fail the same way?** No. Skipping a cache gives a correct answer; skipping a limiter removes protection.
16. **How can a retry policy and a circuit breaker interact badly?** Retries multiply attempts and failures; bound retries, and have the breaker remove candidates rather than add attempts.
17. **Where is the race in a half-open circuit, and how is it closed here?** Many tasks seeing "one slot free". Check and take happen with no `await` between them; with threads you would need a lock.
18. **What happens to a trial that is cancelled?** It reports nothing and must return its place, or the circuit stays half-open forever.
19. **Should breaker state be shared through Redis?** It gives faster agreement and fewer trials, but puts a dependency on the routing path and mixes different network viewpoints. Justify it with measurements first.
20. **Invalidation failed because Redis was down, but the write succeeded. What now?** Failing the write would invite a duplicate. Remember the pending operation, retry it in the background, and use short TTLs to bound stale reads from other replicas.
21. **How would you add revalidation?** Keep validators with the entry, send `If-None-Match` when stale, handle `304` by refreshing headers and lifetime, and decide what coalescing and invalidation do during it.
