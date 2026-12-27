# Qwen on Ray Serve + vLLM

Needs Linux/WSL2 + NVIDIA GPU (vLLM has no native Windows build). Run inside WSL Ubuntu.

Tuned for this laptop: **RTX 4070 Laptop 8GB VRAM, 16GB RAM, i7-13700H, WSL2**.

| Model (`model_source` in `qwen.yaml`) | VRAM weights | Notes |
|---|---|---|
| `Qwen/Qwen2.5-3B-Instruct-AWQ` (default) | ~2GB | 4k ctx, 16 seqs, good headroom |
| `Qwen/Qwen2.5-1.5B-Instruct` | ~3GB | bf16, fastest |
| `Qwen/Qwen2.5-7B-Instruct-AWQ` | ~5.5GB | tight: `max_model_len: 2048`, `enforce_eager: true` |
| `Qwen/Qwen2.5-7B-Instruct` (bf16) | ~15GB | does NOT fit |

If OOM, edit `engine_kwargs` in `qwen.yaml`: `gpu_memory_utilization: 0.80`, `max_model_len: 2048`, `enforce_eager: true`; close GPU-heavy apps on Windows.

WSL2 gets ~half of RAM by default. Give it more in `%UserProfile%\.wslconfig`, then `wsl --shutdown`:
```ini
[wsl2]
memory=12GB
swap=8GB
```

```bash
pip install -r requirements.txt
python serve_qwen.py                          # OpenAI API on :8000/v1, model name "qwen"
python client.py "Explain KV cache"           # chat
python client.py "Write a haiku" --stream     # streaming
python client.py --tools                      # tool calling (hermes parser)
curl localhost:8000/v1/models
```

| File | What |
|---|---|
| `qwen.yaml` | **All settings**: model, engine (vLLM) kwargs, replicas. Edit this, not the code |
| `serve_config.yaml` | Ray Serve app config for `serve run` / `serve deploy` (points at `qwen.yaml`) |
| `serve_qwen.py` | Loads `qwen.yaml` into `LLMConfig` + `build_openai_app`: OpenAI API, prefix cache, tool calls. `--config` for another file |
| `serve_qwen_custom.py` | Hand-written `@serve.deployment` wrapping vLLM `AsyncLLMEngine` (same `qwen.yaml`), custom `/generate` with streaming |
| `client.py` | OpenAI SDK client: chat, stream, tools |

Pure YAML via Serve CLI (no Python entrypoint):
```bash
ray start --head --num-gpus=1 --num-cpus=8 --object-store-memory=1000000000
serve run serve_config.yaml     # or: serve deploy serve_config.yaml && serve status
ray stop
```

Custom variant:
```bash
python serve_qwen_custom.py
curl -N localhost:8000/generate -d '{"prompt": "Hello", "stream": true}'
```

- Qwen3: `model_source: Qwen/Qwen3-4B-AWQ` fits too (thinking on by default; add `reasoning_parser: qwen3` to `engine_kwargs`).
- Bigger box: copy `qwen.yaml`, raise `tensor_parallel_size`, `max_replicas`, `max_model_len`, run with `--config`.
- Dashboard: http://localhost:8265 (replicas, logs, autoscaling).

---

## Production: high-volume online API (`prod/`)

Laptop setup above = dev. For 100k+ requests on a GPU cluster:

| File | What |
|---|---|
| `prod/qwen-prod.yaml` | LLMConfig: Qwen2.5-7B on 24GB GPUs (L4/A10G), 2-16 autoscaled replicas, batching/prefill tuning, load shedding, metrics |
| `prod/serve_prod.yaml` | Serve config for VM Ray clusters: proxy on every node, timeouts, JSON logs |
| `prod/k8s/` | KubeRay `RayService` (zero-downtime upgrades, GPU pod autoscaling) + LoadBalancer |
| `loadtest.py` | Async load test: req/s, tok/s, TTFT/latency p50/p95/p99, 503s |

### How it handles volume
1. **Continuous batching** (vLLM): each replica serves up to `max_num_seqs` (256) requests at once on one GPU.
2. **Chunked prefill + prefix caching**: long prompts don't block decoding; shared system prompts reuse KV cache.
3. **Replica autoscaling** (Ray Serve): adds replicas when average ongoing requests per replica > `target_ongoing_requests`.
4. **Node autoscaling** (Ray autoscaler + KubeRay / cloud): adds GPU pods/nodes when new replicas can't be placed.
5. **Backpressure**: `max_ongoing_requests` per replica, `max_queued_requests` → **503** when full. Clients retry with backoff (OpenAI SDK does it by default: `max_retries`).
6. **HA**: `min_replicas: 2`, proxy on every node behind a cloud LB, graceful shutdown on scale-down.

### Capacity planning
```
needed_tok_s = peak_req_s x avg_output_tokens
replicas     = needed_tok_s / per_replica_tok_s  (x1.3 headroom)
```
Examples (avg 200 output tokens):
- 100k req/**day** ≈ 1.2 req/s average, ~5 req/s peak → ~1k tok/s → **2 replicas** (the HA minimum) is plenty.
- 100k req/**hour** ≈ 28 req/s → ~5.6k tok/s → about 4-6 L4 replicas, or 1-2 H100.

`per_replica_tok_s` depends on GPU, model, prompt length. **Measure it, don't guess:**
```bash
# against ONE replica (min=max=1), find the knee where p95 latency jumps:
python loadtest.py --url http://<lb>/v1 --n 3000 --sweep 16,32,64,128,256
```
Set `target_ongoing_requests` slightly below the knee concurrency, and `max_ongoing_requests` ≈ 2x that.

### Deploy
VM cluster:
```bash
serve deploy prod/serve_prod.yaml --address http://<head>:8265
```
Kubernetes (GKE/EKS/AKS with GPU node pool + KubeRay operator):
```bash
kubectl apply -f prod/k8s/namespace.yaml
kubectl create configmap qwen-llm-config -n llm --from-file=prod/qwen-prod.yaml --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -k prod/k8s
kubectl get rayservice qwen -n llm           # wait for Running
kubectl get svc qwen-lb -n llm               # EXTERNAL-IP -> http://<ip>/v1
```
To change config: edit `qwen-prod.yaml`, re-run the configmap command, and bump something in `rayservice.yaml` (e.g. an annotation) so KubeRay rolls out.

### Before going live
- Mirror weights to S3/GCS (`model_source.bucket_uri`): replicas start in about 1 min instead of slowly pulling from HF.
- Grafana: import Ray's Serve + vLLM dashboards; alert on p95 TTFT, KV cache usage > 90%, 503 rate.
- Put auth/rate limiting in front (API gateway, Envoy, or a Serve ingress deployment); this endpoint has no auth.
- Try `quantization: fp8` (L4/H100) and `PrefixCacheAffinityRouter` (if your Ray has it), and re-run the load test for each.
