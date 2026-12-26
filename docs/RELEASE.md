# GateForge v0.2.0 publication checklist

The gateway, Python package and dashboard metadata use `0.2.0`. Use the [v0.2.0 release notes](RELEASE-NOTES-v0.2.0.md) for the GitHub release. Public operations require maintainer approval.

## Local release gate

Run the backend suite against a disposable Redis and from a default Python install. Run both Docker smoke tests with a current Compose CLI. The monitoring smoke test queries all eight provisioned panels through Grafana's datasource and requires a cache-hit sample of 50% from paired hits and misses. [Backend and Docker commands](../README.md#development)

With the Node version from `frontend/.nvmrc`, run the browser checks from a fresh checkout. The Pages build writes to the same output directory as the generic demo build, so use a separate checkout if the manual lab is serving the generic build.

```bash
cd frontend
npm ci
npm run lint && npm run typecheck && npm test
npm run build && npm run build:demo && npm run e2e
npm run build:pages && npm run e2e:demo
npm audit --audit-level=low
```

Check the Python dependency advisories and run a redacted secret scan over Git history, the release tree, and the built artifacts. Host credentials for the lab stay in the ignored `.manual-testing/` directory. [Manual acceptance and Grafana verification](MANUAL_TESTING.md)

## Publish the source and verify hosted CI

1. Confirm `origin` points to [Nazir1710/gateforge](https://github.com/Nazir1710/gateforge). Fetch and confirm that the remote branch is an ancestor of the local release. If histories have diverged, review the remote changes before continuing.
2. Push the prepared local `main` without force, using the repository's normal pull request process if branch protection requires it. Confirm `main` is the default branch. For an existing private repository, review Settings → General → Danger Zone → Change repository visibility before making it public. Enable private vulnerability reporting.
3. In Actions, open **GateForge verification** on `main` for the release SHA and wait for every job to pass.

```bash
git switch main
git fetch origin
git merge-base --is-ancestor origin/main HEAD && git push -u origin main
gh run list --workflow ci.yml --branch main --commit "$(git rev-parse HEAD)"
gh run watch RUN_ID --exit-status
```

## Deploy the offline demo

In Settings → Pages, choose **GitHub Actions** as the source. The project site is configured for the `/gateforge/` asset path at `https://nazir1710.github.io/gateforge/`. Configure the `github-pages` environment for `main`. Dispatch the workflow after hosted CI passes and deployment is approved.

```bash
gh workflow run pages.yml --ref main
gh run list --workflow pages.yml --branch main
gh run watch RUN_ID --exit-status
```

Open the URL from the deployment job. Check that the sample data banner appears, assets load under `/gateforge/`, a hash route survives reload, and the sample playground sends no fetch, XHR, or WebSocket requests. Update the README demo placeholder once the URL is verified. [GitHub Pages workflow setup](https://docs.github.com/en/pages/getting-started-with-github-pages/using-custom-workflows-with-github-pages)

## Publish the release

Tag the SHA that passed hosted CI, even if `main` later moves. Replace `VERIFIED_SHA` with that SHA.

```bash
git tag -a v0.2.0 VERIFIED_SHA -m "GateForge v0.2.0"
git push origin refs/tags/v0.2.0
gh release create v0.2.0 --verify-tag --title "GateForge v0.2.0" --notes-file docs/RELEASE-NOTES-v0.2.0.md
gh release view v0.2.0
```

Any live gateway deployment needs an ingress and TLS review, egress restrictions, private management routes, and an operator-owned Redis configuration.

## Local release review findings

| Severity | Finding and resolution |
| --- | --- |
| High | In both Vite modes, upstream HTML or SVG could be delivered as a document from the live dashboard origin. The forwarding layer now forces attachment delivery, sets a restrictive response sandbox, and removes browser-control headers. Chrome verifies direct downloads and readable fetch responses with inert fixtures. The live hosting example applies the same boundary. |
| Medium | The playground limited displayed text after reading the entire response. It now stops consuming the stream when the preview limit is exceeded and bounds request time. |
| Low | Analytics accepted mostly unchecked JSON after a schema-version check, and the engine declaration included Node 25 even though Vitest excluded it. Live responses now validate nested required fields and types. CI uses the verified Node 22.24.0 release and unsupported Node versions fail the install early. |

The backend review covered access checks, key handling, configured destinations, path and header filtering, cache and cookie isolation, fail-closed Redis quotas, request limits, retry safety, concurrent state, and management endpoint protection. Local backend and Docker checks passed. The Python and npm advisory scans reported zero known findings for the versions checked, and a redacted Gitleaks scan of all local refs found no leaks. Author identities and license attribution remain in history. The publication checklist requires hosted CI and Pages verification on the release commit. Browser verification covers Chrome.
