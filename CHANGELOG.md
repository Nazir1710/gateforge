# Changelog

## Unreleased

- Isolated caller cookies while retaining pooled upstream connections. Validated destination URLs at startup and rejected ambiguous path forms before forwarding.
- Added upload and upstream deadlines, per-worker admission control, and early rejection of oversized bodies. Added `Via` on forwarded requests and corrected body and header semantics for `HEAD`, `204`, `205`, and `304`.
- Added config and proxy regressions and a live loopback pooling test. Tightened CI token permissions and added HTTP health checks for both Compose services, with the gateway starting after the sample upstream is healthy.
