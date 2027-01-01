# Release guide

[v0.2.0 on GitHub](https://github.com/Nazir1710/gateforge/releases/tag/v0.2.0) is the published release and contains the release notes. The [changelog](../CHANGELOG.md) records changes by phase, and the [benchmark report](BENCHMARKS.md#v020-release-verification) records dated measurements and their limitations.

## Verify the candidate locally

Align the Python package, gateway, and dashboard versions. Run the backend suite against disposable Redis and from a default Python install. Run both Docker smoke tests with a current Compose CLI. The monitoring smoke test checks all eight provisioned Grafana panels and verifies that paired cache hits and misses yield a 50% hit ratio. [Backend and Docker commands](../README.md#development)

Run the frontend release checks with the Node version from [`frontend/.nvmrc`](../frontend/.nvmrc). Use a separate checkout if the manual lab is running, because the generic demo and Pages builds both write to `dist-demo/`.

```bash
cd frontend
npm ci
npm run lint && npm run typecheck && npm test
npm run build && npm run build:demo && npm run e2e
npm run build:pages && npm run e2e:demo
npm audit --audit-level=low
```

Check Python dependency advisories. Run a redacted secret scan over Git history, the candidate tree, and the built artifacts. Lab credentials belong in the ignored `.manual-testing/` directory. [Manual acceptance and Grafana verification](MANUAL_TESTING.md)

## Publish source and verify hosted CI

Public operations require maintainer approval. Confirm that `origin` points to [Nazir1710/gateforge](https://github.com/Nazir1710/gateforge), that `main` is the default branch, and that private vulnerability reporting is enabled. Confirm the remote branch is an ancestor of your release SHA before pushing. Use the repository's normal pull request process when required.

```bash
git switch main
git fetch origin
git merge-base --is-ancestor origin/main HEAD && git push origin main
gh run list --workflow ci.yml --branch main --commit "$(git rev-parse HEAD)"
gh run watch RUN_ID --exit-status
```

## Deploy the offline demo

Keep GitHub Pages configured to use **GitHub Actions** and restrict the `github-pages` environment to `main`. Dispatch the Pages workflow after hosted CI passes and deployment is approved.

```bash
gh workflow run pages.yml --ref main
gh run list --workflow pages.yml --branch main
gh run watch RUN_ID --exit-status
```

Open the URL from the deployment job. Verify the sample-data banner, assets under `/gateforge/`, hash navigation after reloading, and sample interactions. Confirm the demo sends no gateway fetch, XHR, or WebSocket requests. [Offline dashboard](https://nazir1710.github.io/gateforge/) · [Pages workflow setup](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)

## Publish a new release

Prepare version-specific release notes with user-facing changes, compatibility, verified test results, and known limitations. For v0.2.0, these include partial cache-directive support, single-worker live dashboard readings, a possible stale-entry window after failed distributed invalidation, and unsupported mixed-policy rolling deployments. [Cache directive behavior and rollout guidance](../README.md#request-directives)

Tag the exact SHA that passed hosted CI and Pages verification after checking that the new tag and release name are unused. Set the example variables before running the commands.

```bash
git tag -a "$VERSION" "$VERIFIED_SHA" -m "GateForge $VERSION"
git push origin "refs/tags/$VERSION"
gh release create "$VERSION" --verify-tag --title "GateForge $VERSION" --notes-file "$NOTES_FILE"
gh release view "$VERSION"
```

Any live gateway deployment needs an ingress and TLS review, egress restrictions, private management routes, and an operator-owned Redis configuration.

## v0.2.0 verification record

Local verification of candidate `f215685` passed 237 backend tests with Redis and 83 frontend unit tests. The loopback lab checked overlapping requests, fail-closed Redis quotas, cross-replica invalidation, and the offline playground. The release review also checked access controls, key handling, destination validation, cache and cookie isolation, bounded requests, retry safety, concurrent state, and management endpoint protections. The Python and npm advisory checks and redacted Gitleaks scan reported no findings at the time of the review. Browser verification covered Chrome.

The review fixed upstream document containment on the live dashboard origin, bounded playground response preview reads, validated nested analytics payloads, and aligned the supported Node engine range with the frontend toolchain. Chrome verified direct document downloads and readable fetch responses with inert fixtures. [Changelog](../CHANGELOG.md#v020) · [Dashboard security](../frontend/README.md#security) · [Live hosting](../frontend/README.md#self-hosting-live-mode)

The rewritten default branch preserves the original release source tree. The published tag retains its original commit. [Hosted CI](https://github.com/Nazir1710/gateforge/actions/runs/52003634272) · [Offline Pages deployment](https://github.com/Nazir1710/gateforge/actions/runs/52003846271)
