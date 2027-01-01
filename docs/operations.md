---
title: "Operations and security"
description: "Run Talkies safely: loopback or authenticated exposure, shared file staging, URL download guard, model memory, eviction and logs."
nav_order: 7
---

# Operations and security

## Network exposure

Talkies binds to `0.0.0.0:8000` inside the container. Prefer a local mapping:

```bash
-p 127.0.0.1:8000:8000
```

For a network-facing deployment, set `TALKIES_AUTH_TOKEN`, terminate TLS at a
reverse proxy or load balancer, and add request-size and rate limits there. The
built-in token is one shared credential, not per-user authorization. It covers
HTTP, WebSocket, and the mounted MCP service; `/healthz` is deliberately open
for health probes.

## Remote files and staged data

`file_path` accepts a staged relative path or an `http(s)` URL. URL downloads
are cached under the files area. File staging is server-wide: there is no caller
ownership model, automatic expiry, or retention policy.

- Mount a dedicated `TALKIES_DATA_DIR` volume with appropriate host access.
- Do not give mutually untrusted clients the same Talkies instance.
- Set `TALKIES_BLOCK_PRIVATE_DOWNLOADS=true` for untrusted URL submitters.
- Delete workflow data with `DELETE /v1/files/{path}` when it is no longer needed.

The file API normalizes leading slashes and rejects traversal, backslashes,
null bytes, and paths whose resolved target escapes the staging root, but that
is not tenant isolation.

## Model lifecycle

Models load lazily. `GET /api/ps` lists loaded models, idle time, active
requests and streams, configured concurrency, and GPU status by instance.
`DELETE /api/ps/{model_id}` stops one model worker. `POST /v1/unload` stops
all resident workers on the receiving instance and returns their IDs in
`unloaded`. Unload returns HTTP 409 while the target is active or reserved.
Workers start again on demand.

`TALKIES_MODEL_TTL=0` disables automatic idle eviction. `TALKIES_PRELOAD`
attempts configured models during startup; preload failures are logged.

Eviction and manual unload stop each affected worker, releasing the model's
RAM, VRAM, and CUDA context. Talkies starts a fresh worker on the next request
for that model. Downloaded weights stay on disk.

Allow 16 GiB of container RAM when running VoxCPM2 on CUDA. Weight loading
can exceed 10 GiB of host RAM even when inference fits on the GPU.

Any active inference request pins its model. The pin releases on completion,
stream exhaustion, end, cancel, disconnect, timeout, or error. If there is no
eligible replica, a model conflict returns HTTP 409 and a concurrency limit
returns HTTP 429. Talkies does not queue excess requests.

List compatible models in `TALKIES_PARALLEL_MODELS` to run them together in
one instance. Each uses its own worker, so size RAM or VRAM for the combined
load, and account for CPU contention when setting per-model limits. Once the
listed models are idle, an unlisted request can evict them and run alone.

## Run on a tailnet

Use `docker-compose.tailscale.yml` with the base Compose file. The sidecar
serves HTTP on tailnet port 80 and forwards to Talkies on port 8000. It uses
userspace networking and leaves host ports unpublished. Tailnet access policy
controls who can reach the node, and Talkies checks the bearer token.

Set these values in an ignored `.env` file:

```dotenv
TS_HOSTNAME=talkies-node
TALKIES_AUTH_TOKEN=
TS_AUTHKEY=
```

Set `TALKIES_AUTH_TOKEN` to a private bearer token. For the first start,
put a non-ephemeral enrollment key in `TS_AUTHKEY`. On Headscale, set
`TS_EXTRA_ARGS=--login-server=https://headscale.example.com` to the actual
control URL. Use a distinct hostname per host. The sidecar reuses its saved
identity, so you can remove the enrollment key from `.env` after registration.

For a small CPU deployment, put `TALKIES_ENABLED_MODELS=kokoro-82m` in
`talkies.env` before the first start. Add the models you need later.

Copy `tailscale-serve.example.json` to `tailscale-serve.local.json` and
replace `talkies-node.example.ts.net` with the full MagicDNS name of the
node. Set `TS_SERVE_CONFIG_FILE` if you keep the file elsewhere.

Create `.tailscale` with mode 700 and ownership by UID 1000 before starting
the stack. Keep it when updating or restarting the containers.

```bash
install -d -m 700 .tailscale
docker compose -f docker-compose.yml -f docker-compose.tailscale.yml up -d
```

For GPU use, add `-f docker-compose.cuda.yml` between the two Compose files.
Put runtime settings such as `TALKIES_ENABLED_MODELS` in the ignored
`talkies.env` file. The default `talkies-data` volume stores weights,
uploads and custom voices. To reuse an existing data directory, use the shared
data overlay described below.

From a client on the tailnet, check the service:

```bash
curl -fsS http://talkies-node.example.ts.net/healthz
```

The same origin serves HTTP, WebSocket, and MCP requests. When using Aigate,
set its `TALKIES_URL` or `TALKIES_CUDA_URL` to that origin and configure
the same bearer token.

## Share data between hosts

Add `-f docker-compose.shared-data.yml` to the Compose command on each host
and set `TALKIES_HOST_DATA_DIR` to the existing absolute path on that host.
The storage host uses its local directory. Other hosts use the same directory
through their Samba mount. The overlay binds it at `/data` and fails if the
directory is missing. Ensure UID 1000 can write on both hosts. Keep each
node's deployment settings and `.tailscale` state on its own local disk.

On Samba clients, reserve startup for systemd. Copy
`deploy/talkies-mounted.service.example` to
`/etc/systemd/system/talkies-mounted.service`. Set `WorkingDirectory` to your
deployment directory and set both `RequiresMountsFor` and
`TALKIES_HOST_DATA_DIR` to the real data path. For CUDA, add
`-f docker-compose.cuda.yml` after the base file in both Compose commands.
Use a systemd-managed CIFS mount or automount, then run:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now talkies-mounted.service
```

The service waits for the mount and checks that the data path is on CIFS.
Systemd restarts the stack. `TALKIES_RESTART_POLICY=no` keeps Docker from
starting either container independently before Samba is ready. Let systemd
recreate any existing containers with this policy.

A shared data directory exposes staged files and voices to both instances.
Warm the required model weights on one host before starting the other so they
avoid downloading the same files at the same time.

## Run with replicas

The CUDA Compose example combines the GPU, shared-data and Tailscale
overlays. Copy it into place on the master and each CUDA worker:

```bash
cp docker-compose.yaml.example docker-compose.yaml
```

Set `TALKIES_HOST_DATA_DIR` in the Compose `.env` file to the existing
absolute path. On the storage host that can be `docker-talkies/.data`
under its checkout. On a worker that mounts the same disk over Samba, use
that worker's mounted path. Set `TALKIES_AUTH_TOKEN` and the Tailscale
settings in `.env` as described above. Set the instance ID, private
cluster token, and model settings in `talkies.env`. Keep both files
private. `docker-compose.yaml` is ignored so you can change local mount
paths and network settings without publishing them.

Use the same bearer token and cluster token on every instance. Generate a
separate cluster token with `openssl rand -hex 32`. The latter authorizes
internal cluster requests. Put these routing settings in the master's
`talkies.env`:

```dotenv
TALKIES_INSTANCE_ID=master
TALKIES_REPLICAS={"worker-a":"http://worker-a.example.ts.net"}
TALKIES_REPLICA_SHARED_DATA=true
```

Set `TALKIES_INSTANCE_ID=worker-a` on that worker and leave
`TALKIES_REPLICAS` empty there. Both instances should run the same Talkies
version and use the same download policy. Enable
`TALKIES_REPLICA_SHARED_DATA` only for instances that see the same files at
the same container paths. Use HTTPS for replica origins outside a private
encrypted network.

Point the stable client hostname at the master's Tailscale sidecar.
Give each worker its own hostname. Clients normally call the master.
You can call a worker directly for troubleshooting. The master's container must be able to resolve and reach each
origin. If your Docker network lacks tailnet DNS, use a local override
with `services.talkies.extra_hosts` to map the worker's hostname to its
tailnet IP. Keep the hostname in the origin so the worker's sidecar
receives the expected HTTP host header. For example:

```yaml
services:
  talkies:
    extra_hosts:
      worker-a.example.ts.net: "100.64.0.10"
```

Start the replicas before the master on hosts with local data:

```bash
docker compose -f docker-compose.yaml up -d --wait
```

If you have a local override, add
`-f docker-compose.override.yml` after the main file. On a Samba
client, use the mount-gated service described above and set its
Compose commands to use `docker-compose.yaml`. Keep the CIFS check
and the host-managed restart policy.

The master first tries its local scheduler. When the model or stream is at
capacity, or a conflicting model is busy, the master asks its replicas in
order for a short reservation. Reservations count against the worker's own
limits. The worker claims a reservation once and the slot stays occupied
until inference or streaming finishes. The master verifies the worker's ID
before sending the request. A request already handed to a worker isn't
replayed on another worker after a transport failure.

Relative staged paths and custom voices must be available on the selected
worker. With shared data enabled, the master temporarily stages multipart
uploads for the worker and removes them after the request. Otherwise,
the master sends direct uploads to the worker as multipart. URL downloads run on the chosen worker under its normal
download policy. Completed cached downloads are published with an atomic
rename. Separate workers may fetch the same uncached URL at the same time.

Query `GET /api/ps` on the master for active work, pending reservations and
GPU status by instance. Use `DELETE /api/ps/{model_id}?replica_id=worker-a`
to unload one worker's copy. Untargeted unloads still apply to the instance
that received the request. GPU metrics come from NVIDIA's tool when it is
installed and available to the service.

## Admission under memory pressure

With the [memory scheduler](configuration.md#memory-scheduler), a master
first admits locally when the request fits without eviction. On a conflict
or memory shortage it tries a warm replica, then local idle eviction when
it can make enough room, then a replica that can cold-load the model.
The receiving server rechecks memory when a remote reservation is claimed.

Eviction proceeds oldest idle worker first, excluding busy and reserved
workers and workers that cannot help meet a VRAM shortage. After each
worker exits Talkies re-samples available memory. Rejected requests do
not displace active work. The scheduler returns 429 when the modeled
allocation cannot fit and 503 when required memory telemetry is unavailable.

### Reading scheduler events

The daily JSON files include `scheduler_model_load_started`,
`scheduler_model_load_finished`, `scheduler_cuda_capacity`,
`scheduler_idle_eviction`, `scheduler_routed` and `scheduler_refused`.
Records include instance and model IDs, the load attempt, and sampled free
memory when relevant. `model_unloaded` identifies manual, conditional and
idle-timeout unloads. Use different instance IDs for servers sharing
the same mounted data directory.

## Logs and runtime

`TALKIES_DATA_DIR` contains model snapshots, uploads, URL cache entries, and
custom voices. Treat its mounted volume as application data. Structured logs
go to stdout; debug logging includes speech content. Both images run as the
non-root `talkies` user and expose a health check against `/healthz`. The CUDA
image needs an NVIDIA-compatible host runtime and an explicit GPU assignment.
