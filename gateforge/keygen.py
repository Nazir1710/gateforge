"""Create an API key and its hashed record: python -m gateforge.keygen --client NAME --service NAME."""

import argparse
import json
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

from gateforge.auth import generate_key, hash_key
from gateforge.config import load_api_keys


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m gateforge.keygen", description=__doc__)
    parser.add_argument("--client", required=True, help="client name; its keys share one rate limit")
    parser.add_argument("--service", action="append", default=[],
                        help="service this key may call (repeatable; '*' allows every service)")
    parser.add_argument("--admin", action="store_true",
                        help="allow administrative routes and metrics")
    parser.add_argument("--metrics", action="store_true", help="allow Prometheus scrapes at /metrics")
    parser.add_argument("--expires-days", type=int, help="lifetime in days; omit for no expiry")
    args = parser.parse_args(argv)
    if not args.service and not args.admin and not args.metrics:
        parser.error("give at least one --service, --admin or --metrics")

    key_id, api_key = generate_key()
    record = {"id": key_id, "client": args.client, "hash": f"sha256:{hash_key(api_key).hex()}",
              "services": args.service}
    if args.admin:
        record["admin"] = True
    if args.metrics:
        record["metrics"] = True
    try:
        if args.expires_days is not None:
            if args.expires_days <= 0:
                parser.error("--expires-days must be positive")
            expires = datetime.now(timezone.utc) + timedelta(days=args.expires_days)
            record["expires_at"] = expires.strftime("%Y-%m-%dT%H:%M:%SZ")
        load_api_keys([record])  # Reject bad client or service names before handing out a key.
    except (ValueError, OverflowError) as exc:
        parser.error(str(exc))

    # The only time the key exists outside the caller. Store "record" in the gateway config.
    print(json.dumps({"api_key": api_key, "record": record}, indent=2))


if __name__ == "__main__":
    main()
