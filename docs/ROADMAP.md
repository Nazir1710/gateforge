# Roadmap

GateForge is a backend portfolio project. Each phase should include tests and an implementation note with concepts, trade-offs, key functions, and interview questions. Use measured results for any performance claims.

| Phase | Status | Scope |
| --- | --- | --- |
| 1. Reverse proxy | Implemented | Fixed upstream routing, validated configuration, pooled async HTTP, bounded buffering and deadlines, header and cookie handling, liveness and OpenAPI, regression tests, local Docker sample, and GitHub Actions test matrix. [Phase 1 notes](learning/phase-01.md) |
| 2. Access policies | Next | API-key authentication and route authorization, configurable token-bucket rate limiting with an in-memory implementation and a Redis adapter if practical, and a documented gateway error contract. |
| 3. Upstream resilience | Planned | Weighted load balancing, upstream health checks, and circuit breakers. |
| 4. Observability and caching | Planned | Structured logs, Prometheus metrics, explicit cache policy, and load tests. |
| 5. Release review | Planned | Review deployment, ingress and egress controls, operational documentation, and release verification. Any public demo must use fixed sample upstreams and restricted functionality. |

Phase 2 should keep the existing proxy route and method contract, test authorization and quota failures, and distinguish per-caller rate limiting from Phase 1's per-worker concurrency cap. The default local sample should remain usable with documented credentials or configuration.
