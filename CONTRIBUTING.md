# Contributing to GateForge

GateForge is a backend-first API gateway with a companion dashboard. Keep changes focused and use the [roadmap](docs/ROADMAP.md) and [architecture](docs/ARCHITECTURE.md) to check where a change belongs. For larger changes, open an issue before implementation.

## Local checks

Use Python 3.11 or newer and a disposable Redis 7 server for integration tests. See [development setup](README.md#development) for the exact commands. For dashboard changes, use the Node version in `frontend/.nvmrc`, run `npm ci`, then run lint, type checks, unit tests, both builds, and the Chrome integration test from `frontend/`.

Add regression tests for failure paths and security fixes. Update the changelog and the documentation for any visible behavior change. Include test commands and outcomes in the pull request. Record the environment, workload and raw data with any benchmark numbers. [Benchmark guide](docs/BENCHMARKS.md)

Keep API keys, `.env` files, Redis credentials, browser state, and generated build directories out of commits. Use temporary keys and loopback fixtures for tests. Report security issues through the private process in [SECURITY.md](SECURITY.md).
