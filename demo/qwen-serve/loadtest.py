"""Async load test for the OpenAI-compatible endpoint. Measures what one replica / the cluster can sustain.

python loadtest.py --n 2000 --concurrency 128
python loadtest.py --url http://<lb>/v1 --n 20000 --concurrency 512 --max-tokens 200
python loadtest.py --sweep 16,32,64,128,256      # find the knee -> set target_ongoing_requests

Reports: req/s, output tok/s, TTFT and end-to-end latency p50/p95/p99, errors (503 = load shed).
"""
import argparse
import asyncio
import random
import statistics
import time

from openai import APIStatusError, AsyncOpenAI

TOPICS = ["KV cache", "Ray Serve", "continuous batching", "tensor parallelism", "quantization",
          "prefix caching", "speculative decoding", "autoscaling", "LoRA", "attention"]
SYSTEM = "You are a concise technical assistant."  # shared prefix -> exercises prefix caching


def pct(xs, p):
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(p / 100 * len(xs)))]


async def one(client, sem, args, stats):
    async with sem:
        prompt = f"Explain {random.choice(TOPICS)} in about {random.randint(50, 150)} words."
        t0 = time.perf_counter()
        ttft, out_tokens = None, 0
        try:
            stream = await client.chat.completions.create(
                model=args.model, max_tokens=args.max_tokens, temperature=0.7, stream=True,
                stream_options={"include_usage": True},
                messages=[{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            )
            async for chunk in stream:
                if ttft is None and chunk.choices and chunk.choices[0].delta.content:
                    ttft = time.perf_counter() - t0
                if chunk.usage:
                    out_tokens = chunk.usage.completion_tokens
            stats["ttft"].append(ttft or 0.0)
            stats["e2e"].append(time.perf_counter() - t0)
            stats["tokens"] += out_tokens
        except APIStatusError as e:
            stats["errors"][e.status_code] = stats["errors"].get(e.status_code, 0) + 1
        except Exception as e:  # timeouts, connection resets
            k = type(e).__name__
            stats["errors"][k] = stats["errors"].get(k, 0) + 1


async def run(args, concurrency):
    # max_retries=0: measure raw behaviour. Real clients should keep the SDK default (retries 429/5xx w/ backoff).
    client = AsyncOpenAI(base_url=args.url, api_key="none", max_retries=0, timeout=args.timeout)
    sem = asyncio.Semaphore(concurrency)
    stats = {"ttft": [], "e2e": [], "tokens": 0, "errors": {}}
    t0 = time.perf_counter()
    await asyncio.gather(*(one(client, sem, args, stats) for _ in range(args.n)))
    wall = time.perf_counter() - t0
    ok = len(stats["e2e"])
    print(f"concurrency={concurrency:<4} ok={ok}/{args.n}  {ok / wall:7.1f} req/s  "
          f"{stats['tokens'] / wall:8.0f} out tok/s  "
          f"TTFT p50/p95/p99={pct(stats['ttft'], 50):.2f}/{pct(stats['ttft'], 95):.2f}/{pct(stats['ttft'], 99):.2f}s  "
          f"e2e p50/p95/p99={pct(stats['e2e'], 50):.1f}/{pct(stats['e2e'], 95):.1f}/{pct(stats['e2e'], 99):.1f}s  "
          f"errors={stats['errors'] or 0}")
    if ok:
        print(f"{'':16}mean out tokens/req={stats['tokens'] / ok:.0f}  mean e2e={statistics.mean(stats['e2e']):.1f}s")


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8000/v1")
    ap.add_argument("--model", default="qwen")
    ap.add_argument("--n", type=int, default=500, help="requests per run")
    ap.add_argument("--concurrency", type=int, default=64)
    ap.add_argument("--max-tokens", type=int, default=200)
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--sweep", help="comma list of concurrencies, e.g. 16,32,64,128")
    args = ap.parse_args()
    for c in ([int(x) for x in args.sweep.split(",")] if args.sweep else [args.concurrency]):
        await run(args, c)


if __name__ == "__main__":
    asyncio.run(main())
