"""Serve Qwen (text LLM) via Ray Serve LLM + vLLM -> OpenAI-compatible API.

Model/engine/deployment settings live in qwen.yaml (tuned for an 8GB laptop GPU).

Run:   python serve_qwen.py                     (blocks; API at http://localhost:8000/v1)
       python serve_qwen.py --config other.yaml
Or:    serve run serve_config.yaml              (pure YAML, no Python entrypoint)
"""
import argparse
import pathlib

import ray
import yaml
from ray import serve
from ray.serve.llm import LLMConfig, build_openai_app

HERE = pathlib.Path(__file__).parent


def build_app(config_path: str | pathlib.Path = HERE / "qwen.yaml"):
    cfg = yaml.safe_load(pathlib.Path(config_path).read_text())
    return build_openai_app({"llm_configs": [LLMConfig(**cfg)]})


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=HERE / "qwen.yaml")
    args = ap.parse_args()

    # cap Ray's shared-memory object store (default = 30% RAM) - WSL2 gets ~8GB by default
    ray.init(object_store_memory=1 * 1024**3, num_cpus=8, num_gpus=1)
    serve.run(build_app(args.config), blocking=True)
