import time
import torch

assert torch.cuda.is_available(), "Chưa nhận GPU CUDA trong WSL2!"
p = torch.cuda.get_device_properties(0)

print("=== 1. CẤU TẠO PHẦN CỨNG GPU CỦA BẠN ===")
print(f"Tên GPU                : {p.name} (sm_{p.major}{p.minor})")
print(f"Số SM (Streaming MP)   : {p.multi_processor_count}")
print(f"Dung lượng VRAM        : {p.total_memory / 1e9:.2f} GB")
l2_bytes = getattr(p, "L2_cache_size", getattr(p, "l2_cache_size", 0))
print(f"L2 Cache               : {l2_bytes / (1024**2):.1f} MB")
print(
    f"Max Threads / SM       : {p.max_threads_per_multi_processor} ({p.max_threads_per_multi_processor // p.warp_size} warps)")
smem = getattr(p, "shared_memory_per_multiprocessor", 0)
print(f"Shared Mem / SM        : {smem / 1024:.0f} KB")


def time_gpu(fn, iters=10):
    fn()  # warm-up (nạp cuBLAS/context trước khi bấm giờ)
    torch.cuda.synchronize()
    t0 = time.perf_counter()
    for _ in range(iters):
        fn()
    torch.cuda.synchronize()  # BẮT BUỘC vì GPU chạy bất đồng bộ!
    return (time.perf_counter() - t0) * 1000 / iters


print("\n=== 2. CPU vs GPU (CUDA Cores vs Tensor Cores) ===")
for N in [64, 4096]:
    a_cpu = torch.randn(N, N, dtype=torch.float32)
    b_cpu = torch.randn(N, N, dtype=torch.float32)
    a_fp32, b_fp32 = a_cpu.cuda(), b_cpu.cuda()
    a_bf16, b_bf16 = a_fp32.bfloat16(), b_fp32.bfloat16()

    t0 = time.perf_counter()
    _ = a_cpu @ b_cpu
    cpu_ms = (time.perf_counter() - t0) * 1000

    gpu_fp32_ms = time_gpu(lambda: a_fp32 @ b_fp32, iters=20)
    gpu_bf16_ms = time_gpu(lambda: a_bf16 @ b_bf16, iters=20)
    print(f"Matmul {N}x{N}: CPU FP32 = {cpu_ms:.3f} ms | GPU FP32 (CUDA Core) = {gpu_fp32_ms:.3f} ms | GPU BF16 (Tensor Core) = {gpu_bf16_ms:.3f} ms")

print("\n=== 3. CHI PHÍ CHÉP DỮ LIỆU PCIe (HOST -> DEVICE) ===")
size_mb = 256
src_cpu = torch.randn((size_mb * 1024 * 1024) // 4, dtype=torch.float32)
t0 = time.perf_counter()
dst_gpu = src_cpu.cuda()
torch.cuda.synchronize()
copy_ms = (time.perf_counter() - t0) * 1000
print(f"Copy {size_mb} MB từ RAM -> VRAM (qua PCIe): {copy_ms:.2f} ms (~{size_mb / (copy_ms/1000) / 1024:.1f} GB/s)")

print("\n=== 4. MINH HỌA GPU CHẠY BẤT ĐỒNG BỘ (ASYNC) ===")
big_a = torch.randn(4096, 4096, dtype=torch.bfloat16, device="cuda")
big_b = torch.randn(4096, 4096, dtype=torch.bfloat16, device="cuda")
torch.cuda.synchronize()

t0 = time.perf_counter()
_ = big_a @ big_b
no_sync_ms = (time.perf_counter() - t0) * 1000
torch.cuda.synchronize()
with_sync_ms = (time.perf_counter() - t0) * 1000
print(
    f"Đo KHÔNG synchronize (chỉ là thời gian CPU bắn lệnh): {no_sync_ms:.3f} ms")
print(
    f"Đo CÓ synchronize    (thời gian GPU tính thực sự)   : {with_sync_ms:.3f} ms")
