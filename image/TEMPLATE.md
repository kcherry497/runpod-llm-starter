# Private Ollama with Tailscale

Run Ollama on an NVIDIA GPU and connect from devices on your own tailnet. The Pod starts with no public ports. Models and Tailscale state live on the volume at `/workspace`.

1. Choose a GPU with enough memory for your model and review the hourly price.
2. In the **Pod's environment**, supply your own short-lived, single-use, ephemeral Tailscale key as `TS_AUTHKEY`. Limit access with your tailnet policy. Keep the image entrypoint and port settings as supplied.
3. Set `OLLAMA_MODEL` to the model you want, for example `qwen2.5:0.5b`. Deploy and wait for the `LLMSTARTER READY` line in the Pod logs.
4. From an allowed tailnet device, use the IPv6 URL printed in that line to call Ollama. Without a key or saved Tailscale state, Ollama is reachable only inside the Pod.

GPU usage is billable. When finished, save anything you need from the Pod volume before terminating the Pod. Manage any separately attached network volume in your RunPod account.

The [LLM Starter desktop app](https://github.com/kcherry497/runpod-llm-starter) automates key creation, model selection and connection.
