# First public release checklist

## Version recommendation

Use **v0.2.0** for the first public portfolio release. This is a substantial update from the package's current `0.1.0` metadata and introduces a dashboard, versioned analytics, and operational changes. A major-zero release leaves room to refine deployment and compatibility contracts before offering a `1.0` API guarantee. The release-review branch leaves version metadata and tags for publication approval.

## Draft v0.2.0 notes

- API-key access controls, memory and Redis quotas, configurable pools, health checks, bounded failover, circuit breakers, and opt-in caching.
- Protected analytics and metrics, structured logs, and a loopback-only Prometheus and Grafana profile.
- A private live dashboard and a separate offline demo with simulated traffic. Dev and preview contain upstream documents, and the playground bounds the body preview.
- Reproducible backend, frontend and Compose tests, plus a bounded loopback benchmark with raw results. [Benchmark guide](BENCHMARKS.md)

## Before publication

- [ ] Review the release branch diff and the security findings. Re-run dependency and secret scans on the publication commit.
- [ ] Align the Python package, gateway version and dashboard metadata with the approved version, then rerun the documented checks and build the wheel and both dashboard distributions.
- [ ] Verify hosted CI on the publication commit and review the public files and dashboard screenshots for credentials and private information.
- [ ] Enable GitHub private vulnerability reporting and publish the reviewed tag with the release notes.
- [ ] If a public demo is approved, build `frontend/dist-demo/` using `npm ci` and `npm run build:demo`. Publish only that directory to a static host such as GitHub Pages for a public repository. [GitHub Pages availability](https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages)
- [ ] Smoke-test the published sub-path, hash routes, sample-data banner, and static-only network behavior. Keep the real gateway, live build, admin keys, and monitoring services outside that demo.

Any separate network deployment of the live gateway needs an ingress and TLS review, egress restrictions, private management routes, and an operator-owned Redis configuration.

## Local release review findings

| Severity | Finding and resolution |
| --- | --- |
| High | In both Vite modes, upstream HTML or SVG could be delivered as a document from the live dashboard origin. The forwarding layer now forces attachment delivery, sets a restrictive response sandbox, and removes browser-control headers. Chrome verifies direct downloads and readable fetch responses with inert fixtures. The live hosting example applies the same boundary. |
| Medium | The playground limited displayed text after reading the entire response. It now stops consuming the stream when the preview limit is exceeded and bounds request time. |
| Low | Analytics accepted mostly unchecked JSON after a schema-version check, and the engine declaration included Node 25 even though Vitest excluded it. Live responses now validate nested required fields and types. CI uses the verified Node 22.24.0 release and unsupported Node versions fail the install early. |

The backend review covered access checks, key handling, configured destinations, path and header filtering, cache and cookie isolation, fail-closed Redis quotas, request limits, retry safety, concurrent state, and management endpoint protection. Local backend and Docker checks passed. The Python and npm advisory scans reported zero known findings for the versions checked, and a redacted Gitleaks scan of all local refs found no leaks. Author identities and license attribution remain in history. Remote CI and Firefox/Safari remain unverified.
