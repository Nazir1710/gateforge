# Security policy

## Reporting a vulnerability

Use GitHub's private vulnerability reporting for this repository when it is enabled. If it is unavailable, contact the maintainer privately through the repository owner’s GitHub profile. Use a public issue only to ask for a private reporting channel. Include the affected commit or release, the relevant configuration, the observed impact, and any redacted verification evidence. Keep real keys, internal URLs, and user data out of reports.

## Security boundaries

- Proxy targets are defined by trusted operators. Give the gateway access only to approved origins through network egress controls.
- Store only API-key hashes in configuration. Send secrets in `X-API-Key` over TLS or a trusted loopback link. Restrict management paths to private ingress and use a separate scrape-only key for Prometheus.
- Keep Redis private. Quota errors fail closed. Use a separate Redis server for caching. Configure all upstream credential fields that must bypass caching, and leave personalized services uncached unless their cache policy has been reviewed.
- Live dashboard dev and preview are for loopback. Keep the equivalent `/proxy` containment headers in the private live host or isolate upstream documents on another origin. Publish only the offline demo on a public static host.
- Apply request, header, connection, and timeout limits at ingress. Configure logs at every proxy and upstream to exclude authorization material and other sensitive request data.

The release review covers the supported local configuration and dependency versions described in the [release checklist](docs/RELEASE.md). Re-run tests and dependency scans before a public deployment.
