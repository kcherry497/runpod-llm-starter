# Worker protocol

The console GUI never holds a credential. It starts `llmstarter.worker` under a credential
backend (`cred exec …` or the keyring shim; see `llmstarter/creds.py: worker_command()`) and
talks newline-delimited JSON over stdin/stdout. `llmstarter/ui/workerclient.py` (`WorkerClient`)
wraps this for Qt.

## Messages

| Direction | Shape |
| --- | --- |
| GUI → worker | `{"id": 7, "method": "plan", "params": {...}}` |
| worker → GUI (reply) | `{"id": 7, "ok": true, "result": …}` or `{"id": 7, "ok": false, "error": {"message": str, "kind": "error"\|"auth"\|"capacity"\|"unknown_outcome"\|"cancelled"\|"worker", …}}` |
| worker → GUI (progress) | `{"event": "deploy", "id": <deploy request id>, "data": {"step", "status", "message", …}}` |
| worker → GUI (startup) | `{"event": "hello", "id": 0, "data": {"version", "image", "runpod": bool, "tailscale": bool}}` |

Requests run concurrently; replies can arrive in any order. Every line is passed through secret
redaction before it is written.

## Methods

| Method | Params | Result |
| --- | --- | --- |
| `ping` | – | `{"version", "image", "runpod": bool, "tailscale": bool}` (which credentials are present) |
| `check_credentials` | – | `{"runpod": {"ok", "detail"}, "tailscale": {"ok", "detail"}}` (live API calls) |
| `models` | – | curated list: `[{"tag", "name", "size_gb", "min_vram_gb", "note"}]` |
| `gpu_types` | `{"secure_cloud": true, "min_vram": 0}` | `[{"id", "displayName", "memoryInGb", "price", "stockStatus", …}]`, cheapest first |
| `plan` | `{"model": "qwen3:8b"}` | `{"model": {...}, "gpus": [up to 4 in-stock fits], "volume_gb", "container_disk_gb", "price_per_hr"}` |
| `policy_check` | – | `{"default_allow": bool}` |
| `deploy` | `{"model", "gpu_ids": [...], "volume_gb", "container_disk_gb", "tailscale": true, "tag": "tag:llm-starter"}` | `{"pod_id", "hostname", "url", "model", "gpu", "price_per_hr", "ip4", "ip6", "tagged"}`; emits progress events |
| `cancel` | `{"deploy_id": <deploy request id>}` | `{"cancelled": bool}` |
| `orphans` | – | pods a deploy created whose process died before finishing (from the deploy journal), still existing: `[{"pod_id", "hostname", "state", "cost", "created_ts"}]` |
| `list_pods` | – | non-terminated pods (no `env`), plus `"state"` and `"starter": bool` |
| `pod_action` | `{"pod_id", "action": "start"\|"stop"}` | `{"state"}` |
| `terminate` | `{"pod_id", "hostname"}` | `{"terminate": status, "device": status\|"none"}` |
| `list_devices` | `{"prefix": "llm-"}` | tailnet devices (node keys removed) plus `"ip4"`, `"ip6"` |
| `delete_device` | `{"hostname"}` | `{"status"}` |
| `shutdown` | – | (worker exits; in-flight deploys are cancelled and cleaned up; SIGTERM/SIGHUP/SIGINT and stdin EOF do the same) |

## Deploy progress

`data.step` runs through `mint_key → create_pod → wait_pod → wait_tailnet → revoke_key →
pull_model → ready`. `data.status` is `start`, `progress` (a still-working note for the running step, e.g. every minute while the image pulls), `done`, `warn` or `cancelled`. Extra fields:
`create_pod/done` carries `pod_id`, `gpu`, `price_per_hr`; `wait_tailnet/done` carries `ip4`,
`ip6`; `ready/done` carries the full result.

On error the reply's `error.kind` says what to do:
- `unknown_outcome`: a pod **may** exist and bill. Do not retry; send the user to My Pods.
- `capacity`: no GPU of the chosen types was available. Offer other GPUs.
- `cancelled`: the user cancelled; `error.cleanup` reports what was terminated or removed.
- `error`: anything else; `error.cleanup` (if present) reports the teardown.

Reach the model at `result.url` (`http://[<tailnet IPv6>]:11434`). Ollama in the pod listens on
loopback and refuses a `100.x` Host header (DNS-rebinding guard); the IPv6 tailnet address is
accepted because it is a private address.
