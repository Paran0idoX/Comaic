"""在独立子进程中探测 PyTorch CUDA 与 ONNX Runtime GPU 可用性，避免 Web 进程导入 torch。"""

from __future__ import annotations

import ctypes
import json
import os
from typing import Any


def _probe_onnx_cuda() -> bool:
    try:
        import onnxruntime

        if "CUDAExecutionProvider" not in onnxruntime.get_available_providers():
            return False
        libraries = (
            ("cublasLt64_12.dll", "cudnn64_9.dll")
            if os.name == "nt"
            else ("libcublasLt.so.12", "libcudnn.so.9")
        )
        loader = ctypes.WinDLL if os.name == "nt" else ctypes.CDLL
        for library in libraries:
            loader(library)
        return True
    except (ImportError, OSError):
        return False


def probe_gpu_environment() -> dict[str, Any]:
    """探测并返回纯 JSON 结果，不触发权重下载或异常崩溃。"""

    result: dict[str, Any] = {
        "onnx_cuda_available": _probe_onnx_cuda(),
        "torch_version": None,
        "cuda_available": False,
        "cuda_device": None,
        "detail": None,
    }
    try:
        import torch

        result["torch_version"] = str(torch.__version__)
        cuda_available = bool(torch.cuda.is_available())
        result["cuda_available"] = cuda_available
        if cuda_available:
            result["cuda_device"] = str(torch.cuda.get_device_name(0))
    except Exception as exc:  # noqa: BLE001 - readiness 诊断必须返回文本而不是退出失败
        result["detail"] = str(exc)
    return result


def main() -> None:
    print(json.dumps(probe_gpu_environment(), ensure_ascii=False))


if __name__ == "__main__":
    main()
