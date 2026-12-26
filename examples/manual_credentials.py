"""Create private local credentials for the manual acceptance profile."""

import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import sys


def main():
    directory = Path(".manual-testing")
    os.umask(0o077)
    directory.mkdir(mode=0o700)

    records = []
    credentials = {}
    for variable, client, options in [
        ("DEMO_KEY", "acceptance", ["--service", "*"]),
        ("LIMITED_KEY", "limited", ["--service", "demo", "--service", "private-catalog"]),
        ("ADMIN_KEY", "operator", ["--admin"]),
        ("METRICS_KEY", "prometheus", ["--metrics"]),
    ]:
        generated = json.loads(subprocess.check_output([
            sys.executable, "-m", "gateforge.keygen", "--client", client,
            "--expires-days", "1", *options,
        ]))
        records.append(generated["record"])
        credentials[variable] = generated["api_key"]

    credentials["GRAFANA_PASSWORD"] = secrets.token_urlsafe(24)
    (directory / "access.sh").write_text("".join(
        f"export {name}={shlex.quote(value)}\n" for name, value in credentials.items()
    ))
    for name, value in [("metrics-key", credentials["METRICS_KEY"]),
                        ("grafana-password", credentials["GRAFANA_PASSWORD"])]:
        path = directory / name
        path.write_text(value)
        # Containers run as different UIDs. The parent stays private on the host.
        path.chmod(0o444)

    (directory / "compose.env").write_text(
        f"GATEFORGE_API_KEYS='{json.dumps(records, separators=(',', ':'))}'\n"
        "GATEFORGE_METRICS_KEY_FILE=./.manual-testing/metrics-key\n"
        "GATEFORGE_GRAFANA_PASSWORD_FILE=./.manual-testing/grafana-password\n"
        f"GATEFORGE_MANUAL_UID={os.getuid()}\n"
        f"GATEFORGE_MANUAL_GID={os.getgid()}\n"
    )
    print(f"Credentials created in {directory}/access.sh. Caller keys expire after 24 hours.")


if __name__ == "__main__":
    main()
