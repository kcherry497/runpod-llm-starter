# RunPod Ollama reference image

## What it is

An Ollama server for RunPod GPU pods, reachable privately at `http://[<tailnet-ipv6>]:11434` through Tailscale userspace networking. It serves even if joining the tailnet fails. A desktop console supplies a single-use, ephemeral, pre-authorized Tailscale auth key as `TS_AUTHKEY`.

Image: `ghcr.io/kcherry497/runpod-llm-starter-ollama`. Release tags publish a version tag and `latest`; manual workflow builds publish only `sha-<short sha>`.

Image size: measured at build time — see "Image size" below.

## Quick start

With Docker, provide `TS_AUTHKEY` through your environment, then run:

```sh
docker run --rm --gpus all \
  --mount type=volume,source=llmstarter-workspace,target=/workspace \
  --env TS_AUTHKEY \
  --env OLLAMA_MODEL=qwen2.5:0.5b \
  ghcr.io/kcherry497/runpod-llm-starter-ollama:latest
```

Watch for `TAILNET_UP` and `READY`, then connect from an allowed tailnet device to the `url=` in the `READY` line (`http://[<tailnet-ipv6>]:11434`). Ollama's DNS-rebinding guard refuses a `100.x` Host header on a loopback bind, so use the IPv6 address. No published Docker port, TUN device, privileged mode, or network administration capability is required. The base image inherits port 11434 metadata; this does not publish it.

For RunPod:

1. Open the [published Pod template](https://console.runpod.io/deploy?template=54tgtc07m6) and select an NVIDIA GPU. The template uses `docker.io/kcherry/llm-starter-ollama:0.1.1`. Its defaults are recorded in [runpod-template.json](runpod-template.json).
2. Attach a network volume or pod volume at `/workspace` for models and Tailscale state. Keep the image entrypoint; leave the container command empty.
3. Set `TS_AUTHKEY` to the console-minted key. Optionally set `OLLAMA_MODEL` and `TS_HOSTNAME`.
4. Do **not** expose 11434 in the pod's HTTP/TCP ports.
5. Start the pod and use the address in `TAILNET_UP` from your tailnet.

Models and Tailscale state survive restarts while the volume survives. An ephemeral node can rejoin from saved state if it has not been removed from Tailscale. A removed node needs a fresh key. Network egress is needed for Tailscale and model downloads.

## Environment variables

| Variable | Default | Behavior |
| --- | --- | --- |
| `TS_AUTHKEY` | Unset | Single-use, ephemeral, pre-authorized, tagged key with short expiry. Without a key, saved state is used; without either, Tailscale stays off. |
| `TS_HOSTNAME` | `llm-${RUNPOD_POD_ID}`, otherwise `llm-$(hostname)` | Lowercased DNS label, invalid characters replaced with hyphens, edge hyphens removed, limited to 63 characters; empty result becomes `llm-pod`. |
| `OLLAMA_MODEL` | Unset | Model to check and pull if absent. Pull failure leaves the server running. |
| `OLLAMA_MODELS` | `/workspace/ollama/models` | Persistent model directory. |
| `LLMSTARTER_PUBLIC` | Unset | Only `1` enables `0.0.0.0:11434`. Otherwise loopback is enforced, overriding inherited `OLLAMA_HOST`. |
| `LLMSTARTER_READY_TIMEOUT` | `120` | Readiness wait in seconds. Invalid values fall back to the default. |
| `LLMSTARTER_PULL_TIMEOUT` | `3600` | Per-attempt pull timeout in seconds; three attempts with 5 s and 15 s backoffs. Invalid values fall back to the default. |

Timeout values must be positive decimal integers no greater than 2147483647; leading zeros are accepted. Each readiness request has its own 2 s bound. Shutdown forwards signals to all supervised processes and allows up to 10 s total before killing survivors.

## Log markers

All supervisor logs use a timestamp-free `LLMSTARTER` prefix on stderr. Tailscale output is redacted and prefixed with `[tailscaled]` or `[tailscale]`.

| Marker | Meaning |
| --- | --- |
| `LLMSTARTER TAILNET_UP ip=<100.x> hostname=<name>` | Join succeeded and an IPv4 address was obtained. |
| `LLMSTARTER TAILNET_JOIN_FAILED reason=<short reason>` | Join failed; Ollama still starts. |
| `LLMSTARTER TAILNET_OFF` | No usable key and no saved state (also logged after `key_file_write_failed`). |
| `LLMSTARTER WARNING PUBLIC_BIND ...` | Public bind enabled; Ollama has NO authentication and anyone who can reach the port can use it. |
| `LLMSTARTER MODEL_PULL_FAILED model=<name> ...` | Requested model remains absent; serving continues. |
| `LLMSTARTER READY model=<name\|none> tailnet=<ip\|off>` | Server is ready. The model is named only after a successful presence check; join failures report `off`. |
| `LLMSTARTER OLLAMA_EXITED rc=<rc>` | Ollama exited; the container exits with its status after stopping Tailscale. |
| `LLMSTARTER TAILNET_DOWN rc=<rc>` | Tailscaled exited; Ollama continues serving. |

Readiness and model pulls can take time after `TAILNET_UP`. `READY` reports the join result at startup; a daemon that comes up later does not change that earlier result. Fatal readiness errors use `LLMSTARTER OLLAMA_START_FAILED reason=...`.

## Security model

Ollama binds to loopback by default. Tailscale's userspace netstack delivers inbound tailnet connections to `127.0.0.1` listeners, so nothing listens on the pod's public interface. Ollama has no authentication. Setting `LLMSTARTER_PUBLIC=1` is dangerous: anyone who can reach port 11434 can use it.

The entrypoint writes the key with a shell builtin to a fresh mode-0600 tmpfs file, preferring `/dev/shm` and falling back to `/run` when necessary. It verifies the filesystem is tmpfs before writing. Re-exec removes `TS_AUTHKEY` from PID 1's own environment. The key is never placed in command arguments; `tailscale up` receives only `--auth-key=file:<path>`. The file is deleted immediately after that command, with an exit cleanup backstop. Ollama starts afterward and never inherits the key or internal handoff variables. All Tailscale output passes through a key redaction filter before display. No credential is baked into an image layer.

Normal RunPod/Docker deployments should provide writable `/dev/shm`. If neither runtime location is writable tmpfs, the entrypoint discards the environment key and logs a join failure; Ollama still starts.

The original key remains visible in RunPod's pod configuration and `docker inspect`. Treat it as leaked once supplied. It **must** be single-use, ephemeral, pre-authorized, tagged, and short-lived. Remove the consumed key from pod configuration before restarting with saved state; otherwise the entrypoint will attempt to reuse it.

A tailnet policy must restrict access to `tag:llm-starter` on port 11434. This minimal policy lets members own the tag and reach that port:

```json
{
  "tagOwners": {
    "tag:llm-starter": ["autogroup:member"]
  },
  "acls": [
    {
      "action": "accept",
      "src": ["autogroup:member"],
      "dst": ["tag:llm-starter:11434"]
    }
  ]
}
```

Mint the key with `tag:llm-starter`. Merge the policy into your existing policy and remove broader rules that would allow unwanted access; allow rules are additive. Narrow the member source and tag owners further for your deployment.

## Image size

- Total: 3.48 GB by `docker image inspect` (Docker Desktop lists 8.68 GB with its containerd store); this image adds about 85 MB to the base (Tailscale 78.3 MB, curl 6.6 MB, entrypoint 33 KB). Almost all of it is the base image's CUDA and ROCm libraries.
- Tailscale binaries layer: 78.3 MB (`tailscaled` 43.9 MB + `tailscale` 34.3 MB uncompressed; 41.4 MB as the upstream .tgz)
- Base ollama/ollama:0.40.19: 3.43 GB (`docker image inspect`)

## Pinned versions and building

- Base: `ollama/ollama:0.40.19` (Ubuntu 24.04).
- Tailscale: `1.104.7`, linux/amd64 only.
- Archive: `https://pkgs.tailscale.com/stable/tailscale_1.104.7_amd64.tgz`.
- SHA-256: `e56693ff74a64f2591b7e819c280635a100aae1ddfb0ef058fcd052b7cd8d16c`.

```sh
docker buildx build --platform linux/amd64 --load -t llmstarter-ollama:dev image/
```

To bump Tailscale, download the new version's archive, recompute its SHA-256, and compare it with `<url>.sha256` published alongside the archive. Update `TAILSCALE_VERSION`, `TAILSCALE_SHA256`, and this documentation together. Confirm flags and archive member paths still match, then build and test both join and failure cases. Only the two static binaries enter the final image, in a separate layer after curl.

The GitHub workflow publishes on `image-v*` tag pushes or manual dispatch. It uses only `GITHUB_TOKEN`, publishes linux/amd64 with provenance and an SBOM, and caches through GitHub Actions.

## Troubleshooting

- `TAILNET_JOIN_FAILED`: check whether the key expired or was already used, whether its creator owns the requested tag, and whether the pod has network egress. A failed join never prevents Ollama from starting. A missing socket or exited daemon reports `tailscaled_not_ready`; a failed CLI reports `tailscale_up_rc=<rc>`; missing IPv4 reports `no_ipv4`. `key_file_write_failed` means neither `/dev/shm` nor `/run` was a writable tmpfs, so the key was dropped without joining; `invalid_key_file*` means the runtime key file failed its ownership, mode or path checks.
- Saved state: preserve `/workspace/tailscale` with mode 0700. If the ephemeral node was removed, supply a fresh key.
- `MODEL_PULL_FAILED`: check the model name, registry egress, free space, volume permissions, and the per-attempt timeout. The server stays available; request another model or retry the pull from inside the pod with `OLLAMA_HOST=127.0.0.1:11434 ollama pull <model>`.
- `OLLAMA_START_FAILED`: check model directory permissions, server output, GPU compatibility, and readiness timeout. These failures stop the container.
- Private connection fails: check the tailnet policy, `TAILNET_DOWN` messages, and the recorded tailnet IP. Do not publish a public port to work around a join failure.
