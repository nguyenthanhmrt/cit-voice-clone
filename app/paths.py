"""Đường dẫn lưu trữ cục bộ hoàn toàn độc lập cho CIT Voice Clone.

Mọi dữ liệu (cache model HF, giọng nhân bản, lịch sử audio, file preview)
đều nằm ngay trong thư mục gốc của ứng dụng (``models/`` và ``data/``),
tuyệt đối không dùng chung hay ghi đè dữ liệu của CIT Voice Studio gốc.
"""
from __future__ import annotations

import mimetypes
import os
import sys
from pathlib import Path

VCREDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"
_VCREDIST_DLLS = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll")

_WEB_MIME_TYPES = {
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".css": "text/css",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".wasm": "application/wasm",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


def app_root() -> Path:
    """Thư mục gốc của ứng dụng."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def models_dir() -> Path:
    d = app_root() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def data_dir() -> Path:
    custom = os.environ.get("CIT_CLONE_DATA_DIR")
    d = Path(custom) if custom else (app_root() / "data")
    d.mkdir(parents=True, exist_ok=True)
    return d


def bundled_voices_path() -> Path:
    return app_root() / "app" / "bundled_voices.json"


def cloned_voices_path() -> Path:
    p = data_dir() / "cloned_voices.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def history_dir() -> Path:
    d = data_dir() / "history"
    d.mkdir(parents=True, exist_ok=True)
    return d


def previews_dir() -> Path:
    d = data_dir() / "previews"
    d.mkdir(parents=True, exist_ok=True)
    return d


def setup_hf_home() -> Path:
    """Đặt HF_HOME vào ``models/hf_cache`` nếu người dùng chưa tự đặt biến môi trường."""
    existing = os.environ.get("HF_HOME")
    if existing:
        cache = Path(existing)
        cache.mkdir(parents=True, exist_ok=True)
        return cache

    cache = models_dir() / "hf_cache"
    cache.mkdir(parents=True, exist_ok=True)
    os.environ["HF_HOME"] = str(cache)
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    return cache


def fix_web_mime_types() -> dict[str, str]:
    """Ép kiểu MIME chuẩn cho static files trên Windows (tránh lỗi registry text/plain)."""
    fixed: dict[str, str] = {}
    for ext, correct in _WEB_MIME_TYPES.items():
        before = mimetypes.guess_type("x" + ext)[0]
        if before != correct:
            fixed[ext] = before or "(none)"
        mimetypes.add_type(correct, ext)
    return fixed


def missing_vcredist() -> list[str]:
    """Kiểm tra DLL của Microsoft VC++ Redistributable trên Windows."""
    if sys.platform != "win32" or getattr(sys, "frozen", False):
        return []
    import ctypes

    missing: list[str] = []
    for name in _VCREDIST_DLLS:
        try:
            ctypes.WinDLL(name)
        except Exception:
            missing.append(name)
    return missing


def vcredist_error_message(missing: list[str]) -> str:
    return (
        "Máy thiếu Microsoft Visual C++ Redistributable nên không nạp được onnxruntime.\n\n"
        f"Thiếu: {', '.join(missing)}\n\n"
        f"Tải và cài bản x64 tại: {VCREDIST_URL}"
    )
