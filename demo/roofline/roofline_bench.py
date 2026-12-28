import torch

device = "cuda"
assert torch.cuda.is_available()
print("GPU:", torch.cuda.get_device_name(0))

# Buffer 128 MB để xóa sạch L2 Cache (~32 MB trên RTX 4060) trước mỗi lượt đo
l2_flush = torch.empty(128 * 1024 * 1024 // 4,
                       dtype=torch.float32, device=device)


def bench_cuda(fn, warmup=5, iters=20):
    for _ in range(warmup):
        fn()
    torch.cuda.synchronize()

    times_ms = []
    start = torch.cuda.Event(enable_timing=True)
    end = torch.cuda.Event(enable_timing=True)
    for _ in range(iters):
        l2_flush.zero_()  # Đẩy dữ liệu cũ khỏi L2 ngoài khoảng bấm giờ
        start.record()
        fn()
        end.record()
        torch.cuda.synchronize()
        times_ms.append(start.elapsed_time(end))
    times_ms.sort()
    return times_ms[len(times_ms) // 2]  # Median


# 1) Đo băng thông DRAM thực tế bằng copy tensor 512 MB (đọc + ghi = 1,024 MB)
n_bytes = 512 * 1024 * 1024
x = torch.randn(n_bytes // 2, dtype=torch.bfloat16, device=device)
y = torch.empty_like(x)
copy_ms = bench_cuda(lambda: y.copy_(x))
achieved_bw_gbs = (2 * n_bytes) / (copy_ms * 1e-3) / 1e9
print(
    f"\n[Bandwidth] Achieved DRAM copy: {achieved_bw_gbs:.1f} GB/s ({copy_ms:.3f} ms)")

# 2) Quét GEMM Y = X @ W (mô phỏng down_proj / up_proj của Qwen-class, K=5120, N=13824)
K, N = 5120, 13824
W = torch.randn(K, N, dtype=torch.bfloat16, device=device)

print(f"\n{'M (tokens)':>10} | {'AI (F/B)':>9} | {'Time (ms)':>9} | {'TFLOPS':>8} | {'Eff BW (GB/s)':>13}")
print("-" * 62)
for M in [1, 4, 8, 16, 32, 64, 128, 256, 512, 1024, 2048]:
    X = torch.randn(M, K, dtype=torch.bfloat16, device=device)
    ms = bench_cuda(lambda: torch.matmul(X, W))
    flops = 2.0 * M * K * N
    bytes_moved = 2.0 * (M * K + K * N + M * N)  # BF16 = 2 bytes
    ai = flops / bytes_moved
    tflops = flops / (ms * 1e-3) / 1e12
    eff_bw = bytes_moved / (ms * 1e-3) / 1e9
    print(f"{M:>10} | {ai:>9.2f} | {ms:>9.3f} | {tflops:>8.2f} | {eff_bw:>13.1f}")
