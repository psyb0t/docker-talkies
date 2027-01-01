#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."
export TALKIES_AUTH_TOKEN=example-compose-audit-token
export TS_HOSTNAME=talkies-audit
export TS_SERVE_CONFIG_FILE=./tailscale-serve.example.json
unset TS_AUTHKEY

for mode in cpu cuda; do
    files=(-f docker-compose.yml)
    if [[ "$mode" == cuda ]]; then
        files+=(-f docker-compose.cuda.yml)
    fi
    for network in bridge tailscale; do
        variant=("${files[@]}")
        if [[ "$network" == tailscale ]]; then
            variant+=(-f docker-compose.tailscale.yml)
        fi
        docker compose --env-file .env.example "${variant[@]}" config --format json |
            python3 -c '
import json
from pathlib import Path
import sys

config = json.load(sys.stdin)
mode, network = sys.argv[1:]
services = config["services"]
expected = {"talkies", "tailscale"} if network == "tailscale" else {"talkies"}
assert services.keys() == expected
assert services["talkies"]["image"].endswith(":latest-cuda" if mode == "cuda" else ":latest")
for service in services.values():
    assert not service.get("ports"), "no ports should be published on the host"
    assert not service.get("privileged") and not service.get("cap_add")
    assert service["cap_drop"] == ["ALL"]
    assert service["read_only"] and service["init"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["healthcheck"]["test"]
    limits = service["deploy"]["resources"]["limits"]
    assert int(limits["pids"]) > 0 and limits["memory"] and limits["cpus"]
    assert service["logging"]["options"] == {"max-size": "10m", "max-file": "5"}
if network == "tailscale":
    serve = json.loads(Path(config["configs"]["tailscale_serve"]["file"]).read_text())
    assert serve["Web"]["talkies-node.example.ts.net:80"]["Handlers"]["/"]["Proxy"] == "http://talkies:8000"
    assert "AllowFunnel" not in serve
    assert "@sha256:" in services["tailscale"]["image"]
    assert not services["tailscale"].get("devices")
    assert "TS_AUTHKEY" not in services["talkies"]["environment"]
print(f"{mode}/{network} Compose audit passed")
' "$mode" "$network"
    done
done

export TALKIES_HOST_DATA_DIR=/mnt/example/talkies-data
export TALKIES_RESTART_POLICY=no
docker compose --env-file .env.example \
    -f docker-compose.yaml.example \
    config --format json |
    python3 -c '
import json
import os
import sys

services = json.load(sys.stdin)["services"]
data, = [mount for mount in services["talkies"]["volumes"] if mount["target"] == "/data"]
assert data["type"] == "bind"
assert data["source"] == os.environ["TALKIES_HOST_DATA_DIR"]
assert data["bind"]["create_host_path"] is False
assert all(service["restart"] == "no" for service in services.values())
assert services["talkies"]["deploy"]["resources"]["reservations"]["devices"][0]["driver"] == "nvidia"
assert "tailscale" in services
print("CUDA tailnet example, shared data and host restart policy Compose audit passed")
'
