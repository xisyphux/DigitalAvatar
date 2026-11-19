"""P0 GPU smoke test: CUDA/cuDNN/ONNX Runtime availability and a quick fp16 matmul per GPU.

Run inside the OpenAvatarChat venv (it has torch + onnxruntime-gpu):
    third_party/OpenAvatarChat/.venv/bin/python scripts/gpu_smoke.py
Takes a few seconds per GPU; do not run while other jobs need the GPUs.
"""

import json
import time

import onnxruntime as ort
import torch

N = 8192
ITERS = 20

result = {
    "torch": torch.__version__,
    "cuda": torch.version.cuda,
    "cudnn": torch.backends.cudnn.version(),
    "arch_list": torch.cuda.get_arch_list(),
    "ort": ort.__version__,
    "ort_providers": ort.get_available_providers(),
    "gpus": [],
}
for i in range(torch.cuda.device_count()):
    dev = torch.device(f"cuda:{i}")
    props = torch.cuda.get_device_properties(i)
    a = torch.randn(N, N, device=dev, dtype=torch.float16)
    b = torch.randn_like(a)
    torch.cuda.synchronize(dev)
    _ = a @ b
    torch.cuda.synchronize(dev)
    start = time.perf_counter()
    for _ in range(ITERS):
        _ = a @ b
    torch.cuda.synchronize(dev)
    elapsed = time.perf_counter() - start
    conv = torch.nn.Conv2d(3, 64, 3).to(dev).half()(torch.randn(1, 3, 512, 512, device=dev).half())
    result["gpus"].append({
        "index": i,
        "name": props.name,
        "compute_capability": f"{props.major}.{props.minor}",
        "mem_gib": round(props.total_memory / 2**30, 1),
        "fp16_matmul_tflops": round(2 * N**3 * ITERS / elapsed / 1e12, 1),
        "conv_ok": bool(torch.isfinite(conv).all()),
    })
    del a, b, conv
    torch.cuda.empty_cache()

print(json.dumps(result, indent=1))
