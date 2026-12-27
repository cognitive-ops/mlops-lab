"""Lower-level variant: hand-written Ray Serve deployment wrapping vLLM's AsyncLLMEngine.

Shows what ray.serve.llm does for you. Use when you need custom pre/post-processing
or a non-OpenAI API. Streams plain text over HTTP. Reads model + engine settings
from the same qwen.yaml (OpenAI-frontend-only keys like tool_call_parser are skipped).

Run:   python serve_qwen_custom.py [--config qwen.yaml]
Call:  curl -N localhost:8000/generate -d '{"prompt": "Hello", "stream": true}'
"""
import argparse
import dataclasses
import pathlib
import uuid

import ray
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from ray import serve
from vllm import AsyncEngineArgs, AsyncLLMEngine, SamplingParams

HERE = pathlib.Path(__file__).parent
api = FastAPI()


def engine_args_from_yaml(cfg: dict) -> AsyncEngineArgs:
    known = {f.name for f in dataclasses.fields(AsyncEngineArgs)}
    kwargs = {k: v for k, v in cfg.get("engine_kwargs", {}).items() if k in known}
    return AsyncEngineArgs(model=cfg["model_loading_config"]["model_source"], **kwargs)


@serve.deployment(ray_actor_options={"num_gpus": 1}, num_replicas=1, max_ongoing_requests=32)
@serve.ingress(api)
class QwenServer:
    def __init__(self, cfg: dict):
        self.engine_args = engine_args_from_yaml(cfg)
        self.engine = AsyncLLMEngine.from_engine_args(self.engine_args)
        self.tokenizer = None

    async def _prompt(self, body: dict) -> str:
        if self.tokenizer is None:
            self.tokenizer = await self.engine.get_tokenizer()
        messages = body.get("messages") or [{"role": "user", "content": body["prompt"]}]
        return self.tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)

    @api.post("/generate")
    async def generate(self, request: Request):
        body = await request.json()
        params = SamplingParams(
            temperature=body.get("temperature", 0.7),
            top_p=body.get("top_p", 0.8),
            max_tokens=body.get("max_tokens", 512),
        )
        prompt = await self._prompt(body)
        stream = self.engine.generate(prompt, params, request_id=uuid.uuid4().hex)

        if body.get("stream"):
            async def deltas():
                sent = 0
                async for out in stream:
                    text = out.outputs[0].text
                    yield text[sent:]
                    sent = len(text)
            return StreamingResponse(deltas(), media_type="text/plain")

        final = None
        async for out in stream:
            final = out
        o = final.outputs[0]
        return JSONResponse({"text": o.text, "finish_reason": o.finish_reason,
                             "completion_tokens": len(o.token_ids)})

    @api.get("/health")
    async def health(self):
        return {"ok": True, "model": self.engine_args.model}


def build_app(config_path: str | pathlib.Path = HERE / "qwen.yaml"):
    return QwenServer.bind(yaml.safe_load(pathlib.Path(config_path).read_text()))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=HERE / "qwen.yaml")
    args = ap.parse_args()
    ray.init(object_store_memory=1 * 1024**3, num_cpus=8, num_gpus=1)
    serve.run(build_app(args.config), blocking=True)
