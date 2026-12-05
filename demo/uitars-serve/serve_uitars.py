"""Serve UI-TARS (Qwen2-VL based) via Ray Serve LLM + vLLM -> OpenAI-compatible API.

Run:   python serve_uitars.py            (blocks; API at http://localhost:8000/v1)
Or:    serve run serve_uitars:app
Env:   UITARS_MODEL   HF id or local merged dir (default bytedance-research/UI-TARS-7B-SFT)
       UITARS_TP      tensor parallel size (default 1)
       UITARS_MAX_LEN max model len (default 8192)
       UITARS_MIN_REPLICAS / UITARS_MAX_REPLICAS (default 1 / 1)
"""
import os

from ray import serve
from ray.serve.llm import LLMConfig, build_openai_app

MODEL = os.getenv("UITARS_MODEL", "bytedance-research/UI-TARS-7B-SFT")
TP = int(os.getenv("UITARS_TP", "1"))

llm_config = LLMConfig(
    model_loading_config=dict(
        model_id="ui-tars",          # name clients pass as `model`
        model_source=MODEL,
    ),
    deployment_config=dict(
        autoscaling_config=dict(
            min_replicas=int(os.getenv("UITARS_MIN_REPLICAS", "1")),
            max_replicas=int(os.getenv("UITARS_MAX_REPLICAS", "1")),
        ),
    ),
    accelerator_type=os.getenv("UITARS_ACCEL") or None,  # e.g. "A10G", "L4"
    engine_kwargs=dict(
        tensor_parallel_size=TP,
        max_model_len=int(os.getenv("UITARS_MAX_LEN", "8192")),
        gpu_memory_utilization=0.90,
        dtype="bfloat16",
        trust_remote_code=True,
        limit_mm_per_prompt={"image": 5},          # history screenshots per request
        # keep image tokens bounded; match MAX_PIXELS used in demo_infer.py
        mm_processor_kwargs={"max_pixels": 1280 * 28 * 28},
    ),
)

app = build_openai_app({"llm_configs": [llm_config]})

if __name__ == "__main__":
    serve.run(app, blocking=True)
