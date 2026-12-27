#!/usr/bin/env python3
"""Measure and plot the empirical Roofline of a local NVIDIA GPU with PyTorch.

    python roofline_bench.py                  # full run, about a minute
    python roofline_bench.py --min-time 0.5   # longer timing windows, less noise
    python roofline_bench.py --plot-only results/roofline.json

Needs Linux/WSL2, torch >= 2.4 (CUDA), matplotlib. FP8 needs Ada or newer.

What is measured
  1. Memory bandwidth: device copy (read+write), fill (write), sum (read), over
     several buffer sizes. Buffers must be far larger than L2 to reach DRAM.
     Host<->device copies are reported as well.
  2. Peak GEMM: square N x N matmul in FP16, BF16 and FP8 (E4M3, BF16 output).
  3. Roofline points:
       - FP32 elementwise kernel with k chained FMAs (needs torch.compile):
         2k FLOP per 8 bytes, so intensity = k/4 FLOP/byte.
       - Rectangular GEMM (N x N) @ (N x k): intensity is set through k.

Conventions
  - 1 FMA = 2 FLOP. GB = 1e9 bytes. A copy of S bytes moves 2S bytes.
  - GEMM intensity uses compulsory traffic (each input read once, output written
    once). Real traffic is higher, so GEMM points are an upper bound on the x axis.
  - Each number is the best of several trials; the median is kept in the JSON.
"""
import argparse
import ctypes
import json
import math
import statistics
import threading
import time
from pathlib import Path

GEMM_TYPES = ("fp16", "bf16", "fp8")
# Dense FLOP per clock per SM on GeForce Ada (compute capability 8.9). Tensor rates
# are the "FP32 accumulate" ones, which GeForce runs at half the headline
# "FP16 accumulate" rate; RTX PRO / datacenter Ada cards run both at full rate.
ADA_FLOP_PER_CLK_SM = {"fp32": 256, "fp16": 512, "bf16": 512, "fp8": 1024}


class Nvml:
    """Minimal NVML reader: laptop clocks move with power, so log them per test."""

    def __init__(self, uuid):
        self.lib = None
        try:
            lib = ctypes.CDLL("libnvidia-ml.so.1")
            self.dev = ctypes.c_void_p()
            if lib.nvmlInit_v2() == 0 and lib.nvmlDeviceGetHandleByUUID(
                f"GPU-{uuid}".encode(), ctypes.byref(self.dev)
            ) == 0:
                self.lib = lib
        except OSError:
            pass

    def _get(self, fn, *args):
        if self.lib is None:
            return None
        out = ctypes.c_uint()
        try:
            rc = getattr(self.lib, fn)(self.dev, *args, ctypes.byref(out))
        except AttributeError:
            return None
        return out.value if rc == 0 else None

    def sm_clock(self):
        return self._get("nvmlDeviceGetClockInfo", 1)

    def temperature(self):
        return self._get("nvmlDeviceGetTemperature", 0)

    def power_w(self):
        mw = self._get("nvmlDeviceGetPowerUsage")
        return None if mw is None else mw / 1000

    def theoretical_bw(self):
        """GDDR6: two transfers per reported memory clock."""
        mhz = self._get("nvmlDeviceGetMaxClockInfo", 2)
        bits = self._get("nvmlDeviceGetMemoryBusWidth")
        return mhz * 1e6 * 2 * bits / 8 if mhz and bits else None


class Sampler:
    """Poll clock/power/temperature in the background while a test runs."""

    def __init__(self, nvml):
        self.nvml, self.rows, self.stop = nvml, [], threading.Event()

    def _run(self):
        while not self.stop.is_set():
            self.rows.append(
                (self.nvml.sm_clock(), self.nvml.power_w(), self.nvml.temperature())
            )
            self.stop.wait(0.05)

    def __enter__(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()

    def summary(self):
        cols = [[v for v in c if v is not None] for c in zip(*self.rows)]
        med = [statistics.median(c) if c else None for c in cols] or [None] * 3
        return dict(zip(("sm_mhz", "power_w", "temp_c"), med))


class Bench:
    def __init__(self, args):
        import torch

        self.torch, self.args = torch, args
        self.dev = torch.device("cuda", args.device)
        torch.cuda.set_device(self.dev)
        self.prop = torch.cuda.get_device_properties(self.dev)
        self.nvml = Nvml(self.prop.uuid)

    def rate(self, fn, work):
        """Return work/second. fn is repeated so that one timing window lasts
        at least min_time, which makes WSL2 submission latency negligible."""
        sync = self.torch.cuda.synchronize

        def window(n):
            sync()
            t0 = time.perf_counter()
            for _ in range(n):
                fn()
            sync()
            return time.perf_counter() - t0

        with self.torch.inference_mode():
            window(2)  # warm-up: allocator, cuBLAS kernel load, clock ramp
            n = 1
            while (t := window(n)) < self.args.min_time:
                n = max(n + 1, math.ceil(n * min(10, 1.2 * self.args.min_time / t)))
            with Sampler(self.nvml) as s:
                times = [window(n) for _ in range(self.args.trials)]
        rates = [work * n / t for t in times]
        return {"best": max(rates), "median": statistics.median(rates), **s.summary()}

    def fits(self, nbytes):
        self.torch.cuda.empty_cache()
        return nbytes < 0.85 * self.torch.cuda.mem_get_info(self.dev)[0]

    # ---- 1. memory -------------------------------------------------------
    def memory(self):
        torch, rows = self.torch, []
        for mib in (4, 16, 64, 256, 1024):
            size = mib * 2**20
            if not self.fits(2 * size):
                print(f"  skip {mib} MiB: not enough free VRAM")
                continue
            src = torch.rand(size // 4, device=self.dev)
            dst = torch.empty_like(src)
            for op, fn, moved in (
                ("copy", lambda: dst.copy_(src), 2 * size),
                ("fill", lambda: dst.fill_(1.5), size),
                ("sum", lambda: src.sum(), size),
            ):
                r = {"op": op, "mib": mib, **self.rate(fn, moved)}
                rows.append(r)
                print(f"  {op:5s}{mib:6d} MiB {r['best'] / 1e9:8.1f} GB/s")
            del src, dst
        return rows

    def pcie(self):
        torch, size = self.torch, 128 * 2**20
        try:
            host = torch.empty(size, dtype=torch.uint8).pin_memory()
        except RuntimeError as e:
            print(f"  skip PCIe: {e}")
            return {}
        gpu = torch.empty(size, dtype=torch.uint8, device=self.dev)
        out = {
            "h2d": self.rate(lambda: gpu.copy_(host, non_blocking=True), size),
            "d2h": self.rate(lambda: host.copy_(gpu, non_blocking=True), size),
        }
        for k, r in out.items():
            print(f"  {k}  pinned   {r['best'] / 1e9:8.1f} GB/s")
        return out

    # ---- 2/3. GEMM -------------------------------------------------------
    def gemm(self, kind, n, k):
        """Time (n x n) @ (n x k); return a result row, or None if it can't run."""
        torch = self.torch
        elem = 1 if kind == "fp8" else 2
        if not self.fits(8 * (n * n + n * k)):  # headroom for FP32 random init
            print(f"  skip {kind} N={n} k={k}: not enough free VRAM")
            return None
        dtype = {
            "fp16": torch.float16,
            "bf16": torch.bfloat16,
            "fp8": torch.float8_e4m3fn,
        }[kind]
        a = torch.randn(n, n, device=self.dev).to(dtype)
        if kind == "fp8":
            # _scaled_mm wants a row-major left and a column-major right operand.
            b = torch.randn(k, n, device=self.dev).to(dtype).t()
            one = torch.ones((), device=self.dev)

            def fn():
                torch._scaled_mm(a, b, one, one, out_dtype=torch.bfloat16)
        else:
            b = torch.randn(n, k, device=self.dev).to(dtype)
            out = torch.empty(n, k, device=self.dev, dtype=dtype)

            def fn():
                torch.mm(a, b, out=out)

        flop = 2 * n * n * k
        traffic = elem * (n * n + n * k) + 2 * n * k  # output is always 2 bytes
        try:
            r = self.rate(fn, flop)
        except RuntimeError as e:
            print(f"  skip {kind} N={n} k={k}: {str(e).splitlines()[0]}")
            return None
        return {"kind": kind, "n": n, "k": k, "oi": flop / traffic, **r}

    def gemm_peak(self):
        rows = []
        for kind in GEMM_TYPES:
            for n in (1024, 2048, 4096, 8192):
                if r := self.gemm(kind, n, n):
                    rows.append(r)
                    print(f"  {kind:5s}N={n:<6d}{r['best'] / 1e12:7.2f} TFLOPS"
                          f"   {r['sm_mhz']} MHz  {r['power_w']} W  {r['temp_c']} C")
        return rows

    def gemm_sweep(self):
        rows = []
        for kind in ("bf16", "fp8"):  # FP16 shares BF16's data path and rate
            for k in (16, 32, 64, 128, 256, 512, 1024):
                if r := self.gemm(kind, 8192, k):
                    rows.append(r)
                    print(f"  {kind:5s}k={k:<5d} OI={r['oi']:7.1f}"
                          f"{r['best'] / 1e12:8.2f} TFLOPS")
        return rows

    def fma_sweep(self):
        torch, rows = self.torch, []
        x = torch.rand(64 * 2**20, device=self.dev)
        out = torch.empty_like(x)
        for k in (1, 4, 16, 32, 64, 128, 256, 512):
            # All chains share one code object; reset so that dynamo's recompile
            # limit does not silently drop later ones to eager mode.
            torch.compiler.reset()

            def chain(x, out, k=k):
                y = x
                for _ in range(k):
                    y = y * 0.999 + 0.001
                out.copy_(y)

            try:
                kernel = torch.compile(chain)
                r = self.rate(lambda: kernel(x, out), 2 * k * x.numel())
            except Exception as e:  # compile stack missing or broken
                print(f"  skip FMA sweep: {type(e).__name__}: {str(e)[:200]}")
                break
            rows.append({"kind": "fp32", "k": k, "oi": k / 4, **r})
            print(f"  fp32 k={k:<5d} OI={k / 4:7.2f}{r['best'] / 1e12:8.2f} TFLOPS")
        return rows

    def run(self):
        torch, p = self.torch, self.prop
        res = {
            "gpu": p.name,
            "sm_count": p.multi_processor_count,
            "capability": f"{p.major}.{p.minor}",
            "torch": torch.__version__,
            "cuda": torch.version.cuda,
            "theoretical_bw": self.nvml.theoretical_bw(),
            "min_time": self.args.min_time,
            "trials": self.args.trials,
        }
        print(f"{p.name}, {p.multi_processor_count} SM, torch {torch.__version__}")
        for key, title in (
            ("memory", "Memory bandwidth"),
            ("pcie", "Host <-> device"),
            ("gemm_peak", "GEMM peak (square)"),
            ("fma_sweep", "Roofline points: FP32 FMA chain"),
            ("gemm_sweep", "Roofline points: rectangular GEMM"),
        ):
            print(f"\n[{title}]")
            res[key] = getattr(self, key)()
        return res


def summarize(res):
    """Derive the roofline: DRAM bandwidth and one compute ceiling per type."""
    # Same read+write mix as the kernels; 256 MiB+ is well past any L2.
    copies = [r["best"] for r in res["memory"] if r["op"] == "copy" and r["mib"] >= 256]
    if not copies:
        raise SystemExit("No copy result at 256 MiB or more: free some VRAM and rerun.")
    bw = max(copies)
    rows = {}
    for r in res["gemm_peak"] + res["gemm_sweep"] + res["fma_sweep"]:
        if r["kind"] not in rows or r["best"] > rows[r["kind"]]["best"]:
            rows[r["kind"]] = r
    return bw, rows


def report(res):
    bw, peaks = summarize(res)
    print(f"\n=== Roofline: {res['gpu']} ===")
    line = f"DRAM bandwidth (copy) {bw / 1e9:7.1f} GB/s"
    if res["theoretical_bw"]:
        line += (f"   {100 * bw / res['theoretical_bw']:.0f}% of "
                 f"{res['theoretical_bw'] / 1e9:.0f} GB/s theoretical")
    print(line)
    for kind in ("fp32", *GEMM_TYPES):
        if kind not in peaks:
            continue
        r = peaks[kind]
        line = f"{kind.upper():5s}{r['best'] / 1e12:7.2f} TFLOPS   knee {r['best'] / bw:6.1f} FLOP/byte"
        if res["capability"] == "8.9" and "GeForce" in res["gpu"] and r["sm_mhz"]:
            ideal = ADA_FLOP_PER_CLK_SM[kind] * res["sm_count"] * r["sm_mhz"] * 1e6
            line += (f"   {100 * r['best'] / ideal:.0f}% of {ideal / 1e12:.1f} "
                     f"at {r['sm_mhz']:.0f} MHz")
        print(line)


def plot(res, path):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    ink, muted, grid = "#191919", "#666666", "#e7e7e7"
    color = {"fp32": "#257de0", "bf16": "#f47230", "fp8": "#00b894"}
    marker = {"fp32": "o", "bf16": "s", "fp8": "^"}
    name = {
        "fp32": "FP32 FMA chain (shader cores)",
        "bf16": "BF16 GEMM (tensor cores)",
        "fp8": "FP8 GEMM (tensor cores)",
    }
    bw, peaks = summarize(res)
    xmin, xmax = 0.125, 8192
    fig, ax = plt.subplots(figsize=(10, 6.2), dpi=160)

    top = max(r["best"] for r in peaks.values())
    ax.plot([xmin, top / bw], [xmin * bw / 1e12, top / 1e12],
            color=muted, lw=1.5, zorder=2)

    # FP16 and BF16 normally coincide; merge their labels when within 5%.
    ceilings = {k: r["best"] for k, r in peaks.items()}
    labels = {k: f"{k.upper()} {v / 1e12:.1f} TFLOPS" for k, v in ceilings.items()}
    if {"fp16", "bf16"} <= ceilings.keys() and (
        abs(ceilings["fp16"] / ceilings["bf16"] - 1) < 0.05
    ):
        labels["bf16"] = (f"FP16 {ceilings['fp16'] / 1e12:.1f} / "
                          f"BF16 {ceilings['bf16'] / 1e12:.1f} TFLOPS")
        del ceilings["fp16"]
    for kind, peak in ceilings.items():
        ax.plot([peak / bw, xmax], [peak / 1e12] * 2, color=muted, lw=1.5, zorder=2)
        ax.text(xmax * 0.93, peak / 1e12 * 1.06, labels[kind], color=ink,
                ha="right", va="bottom", fontsize=9,
                bbox={"fc": "white", "ec": "none", "pad": 1})

    for kind in ("fp32", "bf16", "fp8"):
        pts = [r for r in res["fma_sweep"] + res["gemm_sweep"] + res["gemm_peak"]
               if r["kind"] == kind and (kind == "fp32" or r["n"] == 8192)]
        pts.sort(key=lambda r: r["oi"])
        if pts:
            ax.plot([r["oi"] for r in pts], [r["best"] / 1e12 for r in pts],
                    color=color[kind], marker=marker[kind], ms=7, lw=2, mec="white",
                    mew=1, label=name[kind], zorder=3)

    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(xmin * bw / 1e12 * 0.6, top / 1e12 * 2)
    ticks = [2.0**i for i in range(-3, 14, 2)]
    ax.set_xticks(ticks, [f"{t:g}" for t in ticks])
    ax.yaxis.set_major_formatter(lambda v, _: f"{v:g}")

    # Rotate the bandwidth label to match the slope as drawn on screen.
    fig.tight_layout(rect=(0.01, 0, 1, 0.9))
    x0 = 0.5
    p0, p1 = ax.transData.transform([(x0, x0 * bw / 1e12), (2 * x0, 2 * x0 * bw / 1e12)])
    angle = math.degrees(math.atan2(p1[1] - p0[1], p1[0] - p0[0]))
    ax.annotate(f"DRAM {bw / 1e9:.0f} GB/s", (x0, x0 * bw / 1e12), xytext=(-6, 9),
                textcoords="offset points", rotation=angle, rotation_mode="anchor",
                color=ink, fontsize=9)

    ax.set_xlabel("Operational intensity (FLOP/byte)", color=muted)
    ax.set_ylabel("Throughput (TFLOPS)", color=muted)
    ax.grid(True, which="major", color=grid, lw=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(which="both", colors=muted, length=0)
    for side, spine in ax.spines.items():
        spine.set_visible(side in ("left", "bottom"))
        spine.set_color("#c2c2c2")
    ax.legend(loc="lower right", frameon=False, labelcolor=ink, fontsize=9)
    fig.text(0.02, 0.955, f"Measured roofline: {res['gpu']}", color=ink,
             fontsize=14, weight="bold")
    fig.text(0.02, 0.92, f"torch {res['torch']}, best of {res['trials']} trials. "
             "GEMM intensity assumes each operand crosses DRAM once.",
             color=muted, fontsize=9)
    fig.savefig(path, facecolor="white")
    print(f"Plot: {path}")


def main():
    ap = argparse.ArgumentParser(description="Empirical GPU roofline with PyTorch")
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--min-time", type=float, default=0.15, help="seconds per timing window")
    ap.add_argument("--trials", type=int, default=3)
    ap.add_argument("--out", type=Path, default=Path(__file__).parent / "results")
    ap.add_argument("--plot-only", type=Path, metavar="JSON", help="replot saved results")
    args = ap.parse_args()

    if args.plot_only:
        res = json.loads(args.plot_only.read_text())
    else:
        res = Bench(args).run()
    args.out.mkdir(parents=True, exist_ok=True)
    if not args.plot_only:
        (args.out / "roofline.json").write_text(json.dumps(res, indent=2))
    report(res)
    plot(res, args.out / "roofline.png")


if __name__ == "__main__":
    main()
