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
