"""GPU dependencies and real CUDA kernel smoke check (no model download)."""
import importlib
import sys

from pipeline.gpu import require_cuda


def main():
    print("Python:", sys.executable)
    torch = require_cuda()
    print("PyTorch:", torch.__version__, "CUDA:", torch.version.cuda)
    print("GPU:", torch.cuda.get_device_name(0))
    print("Compute capability:", torch.cuda.get_device_capability(0))
    for name in ("torchaudio", "torchvision", "faster_whisper", "ctranslate2",
                 "transformers", "demucs", "bitsandbytes", "qwen_vl_utils",
                 "scipy", "cv2", "scenedetect"):
        module = importlib.import_module(name)
        print(name, getattr(module, "__version__", "OK"))
    import ctranslate2
    compute_types = ctranslate2.get_supported_compute_types("cuda")
    print("CTranslate2 GPU compute types:", compute_types)
    if "float16" not in compute_types:
        raise RuntimeError("CTranslate2 不支持 GPU float16")
    print("GPU kernel and dependency checks passed")


if __name__ == "__main__":
    main()
