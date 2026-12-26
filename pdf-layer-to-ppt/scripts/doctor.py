"""Diagnose Python runtime, PDF/PPT dependencies, optional SAM 2.1 stack, and preview renderers."""

import argparse
import importlib.util
import json
import shutil
import sys
from pathlib import Path


def check_module(name: str) -> dict:
    spec = importlib.util.find_spec(name)
    if spec is None:
        return {"installed": False}
    try:
        mod = __import__(name)
        ver = getattr(mod, "__version__", "installed")
    except Exception as exc:
        return {"installed": True, "error": str(exc)}
    return {"installed": True, "version": str(ver)}


def run_doctor(mode: str, checkpoint: Path | None) -> dict:
    basic_mods = {
        "pymupdf": check_module("pymupdf"),
        "python-pptx": check_module("pptx"),
        "pillow": check_module("PIL"),
        "numpy": check_module("numpy"),
        "scipy": check_module("scipy"),
        "opencv": check_module("cv2"),
    }
    basic_ok = all(v.get("installed") and "error" not in v for v in basic_mods.values())

    renderers = {
        "soffice": shutil.which("soffice") or shutil.which("libreoffice"),
        "powerpointMacApp": Path("/Applications/Microsoft PowerPoint.app").exists() if sys.platform == "darwin" else False,
        "qlmanage": shutil.which("qlmanage") if sys.platform == "darwin" else None,
        "composite": True,
    }

    report: dict = {
        "mode": mode,
        "python": {
            "executable": sys.executable,
            "version": sys.version.split()[0],
            "supported": sys.version_info >= (3, 11),
        },
        "basicReady": basic_ok and sys.version_info >= (3, 11),
        "dependencies": basic_mods,
        "previewRenderers": renderers,
    }

    if mode == "sam2":
        sam_mods = {
            "torch": check_module("torch"),
            "torchvision": check_module("torchvision"),
            "pymatting": check_module("pymatting"),
            "sam2": check_module("sam2"),
        }
        backends = {"cpu": True, "mps": False, "cuda": False}
        if sam_mods["torch"].get("installed") and "error" not in sam_mods["torch"]:
            import torch
            backends["mps"] = bool(getattr(torch.backends, "mps", None) and torch.backends.mps.is_available())
            backends["cuda"] = bool(torch.cuda.is_available())

        ckpt_info = None
        if checkpoint is not None:
            ckpt_info = {"path": str(checkpoint), "exists": checkpoint.is_file()}

        sam_ok = all(v.get("installed") and "error" not in v for v in sam_mods.values())
        if ckpt_info is not None:
            sam_ok = sam_ok and ckpt_info["exists"]

        report["sam2Ready"] = sam_ok
        report["sam2Dependencies"] = sam_mods
        report["torchBackends"] = backends
        if ckpt_info is not None:
            report["checkpoint"] = ckpt_info

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("basic", "sam2"), default="basic")
    parser.add_argument("--checkpoint", type=Path, default=None, help="Optional SAM 2.1 checkpoint path")
    args = parser.parse_args()
    result = run_doctor(args.mode, args.checkpoint.resolve() if args.checkpoint else None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    ok = result["basicReady"] if args.mode == "basic" else (result["basicReady"] and result["sam2Ready"])
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
