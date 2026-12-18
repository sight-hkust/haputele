"""Check both production Caddy log filters in an isolated Docker container.

    docker build -t haputele-caddy:local deployment/caddy
    python ory/spikes/subpath/check_logs.py haputele-caddy:local

Requires Jinja2 and PyYAML. No network or published ports. With no upstream
running, each request generates both an access entry and a proxy error.
"""
import json
from pathlib import Path
import subprocess
import sys

import jinja2
import yaml

ANSIBLE = Path(__file__).resolve().parents[3] / "deployment/ansible"
PATHS = [
    "/capture/PRIVATE",
    "/api/capture//PRIVATE",
    "/%63apture/PRIVATE",
    "/doctor-onboarding//PRIVATE",
    "/api/doctor-onboarding/./PRIVATE",
    "/doctor-onboarding%2FPRIVATE",
    "/api/auth/callback?code=PRIVATE&state=PRIVATE",
]


def main(image: str) -> None:
    variables = yaml.safe_load((ANSIBLE / "group_vars/all.yml").read_text())
    template = (ANSIBLE / "templates/Caddyfile.j2").read_text()
    variables["domain"] = "http://127.0.0.1:8080"
    config = jinja2.Template(template, undefined=jinja2.StrictUndefined, trim_blocks=True).render(variables)
    # BusyBox nc sends the raw path, with no URL normalization by a client.
    script = r"""
        cat > /tmp/Caddyfile
        caddy run --config /tmp/Caddyfile --adapter caddyfile &
        pid=$!
        for i in $(seq 1 50); do
            nc -z 127.0.0.1 8080 2>/dev/null && break
            kill -0 "$pid"
            sleep 0.1
        done
        for path do
            # Keep stdin open until Caddy answers. Early EOF makes nc cancel the request.
            { printf 'GET %s HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nConnection: close\r\n\r\n' "$path"; sleep 0.2; } |
                nc -w 5 127.0.0.1 8080 >/dev/null
        done
        kill -TERM "$pid"
        wait "$pid"
    """
    result = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "-i", image, "sh", "-ec", script, "sh", *PATHS],
        input=config, text=True, capture_output=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr
    for stream, logger in [(result.stdout, "http.log.access"), (result.stderr, "http.log.error")]:
        assert "PRIVATE" not in stream, stream
        rows = [json.loads(line) for line in stream.splitlines() if line.startswith("{")]
        entries = [row for row in rows if row.get("logger", "").startswith(logger)]
        assert len(entries) == len(PATHS), stream
        for entry in entries:
            assert entry["status"] == 502 and "REDACTED" in entry["request"]["uri"], entry
        print(f"{logger}: {len(entries)} redacted requests")


if __name__ == "__main__":
    main(sys.argv[1])
