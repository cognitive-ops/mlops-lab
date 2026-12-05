# UI-TARS on Ray Serve + vLLM

Needs Linux/WSL2 + NVIDIA GPU (vLLM has no native Windows build). 7B bf16 ~ 16GB VRAM.

```bash
pip install -r requirements.txt
python serve_uitars.py                    # OpenAI API on :8000/v1
python client.py --image shots/x.png --task "open settings"
curl localhost:8000/v1/models
```

- Fine-tuned model: `hf_merge_lora.py` first, then `UITARS_MODEL=/path/merged python serve_uitars.py`.
- Multi-GPU: `UITARS_TP=2`. Scale out: `UITARS_MAX_REPLICAS=N`.
- Deploy to cluster: `serve run serve_uitars:app` or `serve build` -> config YAML.
- Agent loop: `python ../uitars-finetune/agent_loop.py --task "..." --endpoint http://localhost:8000/v1`
