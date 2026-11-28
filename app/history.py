"""Lưu trữ lịch sử audio cục bộ trong ``data/history/`` (độc lập hoàn toàn)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from app import paths

MAX_TEXT_CHARS = 200_000
_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_AUDIO_EXT = {"wav": ".wav", "mp3": ".mp3"}
_BAD_NAME_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_TEMP_PREFIX = ".tmp-"
_lock = threading.Lock()

router = APIRouter(tags=["History"])


def _index_path() -> Path:
    return paths.history_dir() / "index.json"


def _load() -> list:
    try:
        data = json.loads(_index_path().read_text(encoding="utf-8"))
        return [
            e
            for e in data.get("entries", [])
            if isinstance(e, dict) and _ID_RE.match(str(e.get("id", "")))
        ]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, AttributeError):
        return []


def _save(entries: list) -> None:
    d = paths.history_dir()
    d.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=d, delete=False, suffix=".tmp"
        ) as f:
            tmp = Path(f.name)
            json.dump({"version": 1, "entries": entries}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, _index_path())
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _stem(entry: dict) -> str:
    name = entry.get("file")
    if not name or _BAD_NAME_CHARS.search(name) or name.startswith("."):
        return entry["id"]
    return name


def _friendly_stem(entry: dict) -> str:
    stamp = time.strftime("%Y-%m-%d_%H-%M-%S", time.localtime(entry["timestamp"] / 1000))
    voice = _BAD_NAME_CHARS.sub("", entry.get("voice_name") or "").strip()[:40] or "voice"
    return f"{stamp}_{voice}_{entry['id'][:8]}"


def _audio_file_of(entry: dict) -> Path:
    ext = _AUDIO_EXT.get(entry.get("format"), ".wav")
    return paths.history_dir() / f"{_stem(entry)}{ext}"


def _remove_files(entry: dict) -> None:
    try:
        _audio_file_of(entry).unlink(missing_ok=True)
    except OSError:
        pass


def _public(entry: dict) -> dict:
    e = dict(entry)
    e["audio_url"] = f"/api/history/{entry['id']}/audio"
    e["mp3_url"] = f"/api/history/{entry['id']}/mp3"
    return e


def _get(entry_id: str) -> dict:
    if not _ID_RE.match(entry_id):
        raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi âm này.")
    for e in _load():
        if e["id"] == entry_id:
            return e
    raise HTTPException(status_code=404, detail="Không tìm thấy bản ghi âm này.")


def new_temp_path(suffix: str = ".wav") -> Path:
    """Tạo file tạm ngay trong thư mục history để move sang không cần copy."""
    d = paths.history_dir()
    cutoff = time.time() - 86400
    for old in d.glob(f"{_TEMP_PREFIX}*"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    return d / f"{_TEMP_PREFIX}{uuid.uuid4().hex}{suffix}"


def wav_file_to_mp3(src, dst) -> bool:
    """Chuyển WAV -> MP3 theo khối 30s (trả False nếu libsndfile không hỗ trợ MP3)."""
    import soundfile as sf

    try:
        with sf.SoundFile(str(src)) as fin, sf.SoundFile(
            str(dst), "w", samplerate=fin.samplerate, channels=fin.channels, format="MP3"
        ) as fout:
            for block in fin.blocks(blocksize=fin.samplerate * 30, dtype="float32"):
                fout.write(block)
        return True
    except Exception:
        Path(dst).unlink(missing_ok=True)
        return False


def add_file(
    src: Path,
    *,
    text: str,
    voice_id: str = "",
    voice_name: str = "",
    duration_seconds: float = 0.0,
    fmt: str = "wav",
) -> dict:
    """Chuyển file audio vừa tạo vào kho lịch sử và cập nhật index.json."""
    src = Path(src)
    fmt_clean = fmt.lower() if fmt.lower() in _AUDIO_EXT else "wav"
    entry = {
        "id": uuid.uuid4().hex,
        "text": text[:MAX_TEXT_CHARS],
        "voice_id": voice_id[:200],
        "voice_name": voice_name[:200],
        "duration_seconds": max(0.0, float(duration_seconds)),
        "format": fmt_clean,
        "timestamp": int(time.time() * 1000),
        "size": int(src.stat().st_size),
    }
    entry["file"] = _friendly_stem(entry)

    with _lock:
        d = paths.history_dir()
        target = d / f"{entry['file']}{_AUDIO_EXT[fmt_clean]}"
        try:
            os.replace(src, target)
            _save([entry] + _load())
        except OSError as e:
            _remove_files(entry)
            raise HTTPException(
                status_code=500, detail="Không lưu được vào lịch sử. Kiểm tra ổ đĩa."
            ) from e
    return _public(entry)


def _audio_path(entry_id: str) -> tuple[dict, Path]:
    with _lock:
        entry = _get(entry_id)
    path = _audio_file_of(entry)
    if not path.exists():
        raise HTTPException(status_code=404, detail="File audio đã bị xoá khỏi ổ đĩa.")
    return entry, path


def _download_headers(entry: dict, fmt: str) -> dict[str, str]:
    from urllib.parse import quote

    name = f"{_stem(entry)}.{fmt}"
    return {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"}


def _reveal(path: Path) -> None:
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


@router.get("/api/history")
def list_history():
    with _lock:
        return {"entries": [_public(e) for e in _load()]}


@router.get("/api/history/info")
def history_info():
    with _lock:
        entries = _load()
    d = paths.history_dir()
    total = sum(int(e.get("size", 0)) for e in entries)
    try:
        free = shutil.disk_usage(d).free
    except OSError:
        free = None
    return {
        "count": len(entries),
        "bytes": total,
        "folder": str(d),
        "disk_free": free,
    }


@router.post("/api/history/open-folder")
def open_history_folder():
    d = paths.history_dir()
    try:
        if sys.platform == "win32":
            os.startfile(d)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(d)])
        else:
            subprocess.Popen(["xdg-open", str(d)])
    except OSError as e:
        raise HTTPException(status_code=500, detail="Không mở được thư mục lịch sử.") from e
    return {"status": "ok", "path": str(d)}


@router.get("/api/history/{entry_id}/audio")
def history_audio(entry_id: str, download: bool = False):
    entry, path = _audio_path(entry_id)
    fmt = "mp3" if entry.get("format") == "mp3" else "wav"
    media = "audio/mpeg" if fmt == "mp3" else "audio/wav"
    headers = _download_headers(entry, fmt) if download else None
    return FileResponse(path, media_type=media, headers=headers)


@router.get("/api/history/{entry_id}/mp3")
def history_mp3(entry_id: str):
    entry, path = _audio_path(entry_id)
    if entry.get("format") == "mp3":
        return FileResponse(
            path, media_type="audio/mpeg", headers=_download_headers(entry, "mp3")
        )
    tmp = new_temp_path(".mp3")
    if wav_file_to_mp3(path, tmp):
        return FileResponse(
            tmp,
            media_type="audio/mpeg",
            headers=_download_headers(entry, "mp3"),
            background=BackgroundTask(lambda: tmp.unlink(missing_ok=True)),
        )
    tmp.unlink(missing_ok=True)
    return FileResponse(
        path, media_type="audio/wav", headers=_download_headers(entry, "wav")
    )


@router.post("/api/history/{entry_id}/reveal")
def reveal_history(entry_id: str):
    with _lock:
        entry = _get(entry_id)
    path = _audio_file_of(entry)
    if not path.exists():
        raise HTTPException(status_code=404, detail="File audio đã bị xoá khỏi ổ đĩa.")
    try:
        _reveal(path)
    except OSError as e:
        raise HTTPException(status_code=500, detail="Không mở được thư mục chứa file.") from e
    return {"status": "ok", "path": str(path)}


@router.delete("/api/history/{entry_id}")
def delete_history(entry_id: str):
    with _lock:
        entry = _get(entry_id)
        _save([e for e in _load() if e["id"] != entry_id])
        _remove_files(entry)
    return {"status": "ok"}


@router.delete("/api/history")
def clear_history():
    with _lock:
        entries = _load()
        _save([])
        for e in entries:
            _remove_files(e)
    return {"status": "ok", "deleted": len(entries)}
