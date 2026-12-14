"""Optional GPU environment checks and CUDA DLL discovery for ASR."""
import os
import sys
import gc

_DLL_HANDLES = []


def release_torch_cache(label="阶段结束"):
    """Release finished VLM allocations before CTranslate2 / Demucs need VRAM."""
    torch = sys.modules.get("torch")
    if torch is not None and torch.cuda.is_available():
        gc.collect()
        torch.cuda.empty_cache()
        print(f"[gpu] {label}：已释放 PyTorch 空闲显存缓存", flush=True)


def register_cuda_dlls():
    if os.name != "nt":
        return
    bins = []
    for sp in sys.path:
        if "site-packages" not in sp:
            continue
        candidates = [os.path.join(sp, "torch", "lib")]
        nv = os.path.join(sp, "nvidia")
        if os.path.isdir(nv):
            candidates.extend(os.path.join(nv, name, "bin") for name in os.listdir(nv))
        for directory in candidates:
            if os.path.isdir(directory) and directory not in bins:
                bins.append(directory)
                _DLL_HANDLES.append(os.add_dll_directory(directory))
    if bins:
        os.environ["PATH"] = os.pathsep.join(bins) + os.pathsep + os.environ.get("PATH", "")


def require_cuda(device="cuda"):
    if device != "cuda" and not str(device).startswith("cuda:"):
        raise ValueError(f"GPU 环境检查需要 cuda 设备，收到 {device!r}")
    register_cuda_dlls()
    import torch
    if not torch.cuda.is_available():
        raise RuntimeError(
            f"CUDA 不可用（Python={sys.executable}, torch={torch.__version__}, "
            f"torch CUDA={torch.version.cuda}）。请从 Launch-Video-Workbench.cmd 选择环境安装，配置 GPU 环境。")
    # 实际执行 kernel，而不只检查驱动可见性（例如 RTX 50 系列需要支持对应架构的 wheel）。
    torch.ones(1, device=device).add_(1)
    torch.cuda.synchronize(device)
    return torch
