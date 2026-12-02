# Architecture

![Architecture](architecture.svg)

How the starter kit gets a model from "click Deploy" to "chatting privately", and where every
credential lives along the way.

```mermaid
flowchart LR
    subgraph laptop["Your computer"]
        direction TB
        console["Console (PySide6)<br/><i>never holds a key</i>"]
        worker["Worker process<br/>runpodkit + tailscalekit"]
        vault[("cred-broker (pass/GPG)<br/>or OS keyring")]
        ts_local["Tailscale client"]
        console -- "JSON lines" --> worker
        vault -. "keys injected as env<br/>(cred exec / keyring shim)" .-> worker
    end

    subgraph runpod["RunPod"]
        direction TB
        api_rp["RunPod API<br/>(REST v2 + GraphQL GPU list)"]
        subgraph pod["GPU pod: llm-starter-ollama image"]
            direction TB
            entry["entrypoint"]
            tsd["tailscaled<br/>(userspace)"]
            ollama["Ollama<br/>127.0.0.1:11434"]
            vol[("/workspace volume<br/>models + tailscale state")]
            entry --> tsd
            entry --> ollama
            ollama --- vol
            tsd --- vol
        end
    end

    api_ts["Tailscale API"]
    registry["Ollama registry"]

    worker -- "① mint single-use auth key" --> api_ts
    worker -- "② create pod (GPU fallback)<br/>env: TS_AUTHKEY, OLLAMA_MODEL" --> api_rp
    api_rp --> pod
    tsd -- "③ join tailnet<br/>(key via 0600 file, then discarded)" --> api_ts
    worker -- "④ revoke key once joined" --> api_ts
    ollama -- "⑤ ollama pull" --> registry
    ts_local <-- "⑥ WireGuard tunnel (tailnet only)" --> tsd
    console -- "⑦ chat: http://[fd7a:…]:11434" --> ts_local
```

## Where credentials live

| Credential | Lives | Reaches | Lifetime |
| --- | --- | --- | --- |
| RunPod API key | cred-broker or OS keyring on your computer | the worker process's environment only | until you rotate it |
| Tailscale API key / OAuth client | same | same | until you rotate it (OAuth clients don't expire) |
| Tailscale **auth key** | minted per deploy | the pod's environment, then a 0600 file `tailscale up` reads, then nowhere | single-use, ≤15 minutes, revoked as soon as the pod joins |
| Docker Hub token (optional) | same as the API keys | only used for private images | until you rotate it |

The console process never receives a key: it asks the worker to do things. Every line the worker
writes is passed through secret redaction first.

## Network exposure

- Ollama listens on the pod's **loopback** only. The pod declares **no public ports** in Tailscale
  mode, so nothing about the model is reachable from the internet.
- Tailscale's userspace networking delivers tailnet traffic to that loopback listener. Clients use
  the pod's **IPv6 tailnet address**: Ollama's DNS-rebinding guard refuses `100.x` Host headers but
  accepts private addresses, and `fd7a:115c:a1e0::/48` is one.
- Your tailnet policy decides who can reach the pod. The default Tailscale policy allows every device
  to reach every other device; the console warns about that and shows a policy that lets your own
  devices reach `tag:llm-starter:11434` and gives the pod no access to anything.
- "RunPod public proxy" mode is the exception: it publishes port 11434 through RunPod's HTTPS proxy
  with **no authentication**, for quick tests only.

## Money safety

- GPU fallback only moves to the next GPU type on a definite refusal; a timeout or 5xx on create is
  never retried (runpodkit's rules), and the console sends you to My Pods instead.
- A failed or cancelled deploy terminates the pod it created and removes its tailnet device.
- Stopped pods still bill for their volume; My Pods says so next to each one.
- Optional auto-stop stops starter pods after N hours while the console is open.
