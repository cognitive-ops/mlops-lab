#!/usr/bin/env python3
r"""Small workload with known behaviour, to practise nsys and ncu on.

Timeline: where does the time go?
    nsys profile --trace=cuda,nvtx -f true -o timeline python profile_demo.py
    nsys stats --force-export=true --report nvtx_sum --report cuda_gpu_kern_sum \
        timeline.nsys-rep
    (nsys 2022.4 from Ubuntu's apt hangs on recent drivers; 2026.5.2 works)

Kernel counters: is this kernel limited by memory or by compute?
    ncu --nvtx --nvtx-include "memory_bound/" --nvtx-include "compute_bound/" \
        --metrics gpu__time_duration.sum,dram__bytes_read.sum,dram__bytes_write.sum \
        python profile_demo.py --steps 1

Each phase is an NVTX range, so it shows up by name in both tools:
    data_loading    CPU only: the GPU sits idle (a gap in the nsys timeline)
    h2d_copy        host -> device copy
    memory_bound    GEMM (N x N) @ (N x 16): low FLOP/byte, DRAM is the limit
    compute_bound   GEMM (N x N) @ (N x N): high FLOP/byte, tensor cores are the limit
"""
import argparse
import time

import torch
from torch.cuda import nvtx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=8192)
    ap.add_argument("--steps", type=int, default=3)
    args = ap.parse_args()
    n = args.n

    def rand(cols):
        return torch.randn(n, cols, device="cuda").to(torch.bfloat16)

    a, thin, square = rand(n), rand(16), rand(n)
    host = torch.ones(64 * 2**20, dtype=torch.uint8).pin_memory()
    gemms = {"memory_bound": thin, "compute_bound": square}

    with nvtx.range("warmup"):  # keeps one-off kernel loading out of the results
        for b in gemms.values():
            torch.mm(a, b)
        torch.cuda.synchronize()

    for step in range(args.steps):
        # Phases are not nested in a step range: ncu's "name/" filter only
        # matches ranges at the top level.
        with nvtx.range("data_loading"):
            time.sleep(0.03)
        with nvtx.range("h2d_copy"):
            host.to("cuda", non_blocking=True)
            torch.cuda.synchronize()
        for name, b in gemms.items():
            with nvtx.range(name):
                torch.mm(a, b)
                torch.cuda.synchronize()

    print("Expected per GEMM if every matrix crosses DRAM once (compare with ncu):")
    for name, b in gemms.items():
        k = b.shape[1]
        read, write = 2 * (n * n + n * k), 2 * n * k
        flop = 2 * n * n * k
        print(f"  {name:14s} read {read / 1e6:6.1f} MB  write {write / 1e6:6.1f} MB"
              f"  {flop / 1e9:7.1f} GFLOP  {flop / (read + write):7.1f} FLOP/byte")


if __name__ == "__main__":
    main()
