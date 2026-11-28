"""FastAPI server chỉ phục vụ Nhân bản giọng nói & Đọc văn bản bằng giọng nhân bản."""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

# Đặt HF_HOME vào ./models/hf_cache và sửa MIME registry TRƯỚC khi import huggingface_hub/vieneu.
from app import paths

paths.setup_hf_home()
paths.fix_web_mime_types()

import numpy as np
import soundfile as sf
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app import history
from vieneu import Vieneu
from vieneu_utils.core_utils import (
    V3_GAP_SILENCE,
    pause_pad_samples,
    split_into_sentences,
)
from vieneu_utils.pause_tags import split_pauses
from vieneu_utils.time_stretch import time_stretch

SAMPLE_RATE = 48_000
MAX_REF_SECONDS = 15.5
REF_AUDIO_MAX_READ_SECONDS = 30.0
LONG_TEXT_BLOCK_CHARS = 3000
VOICE_PREVIEW_TEXT = "Xin chào, đây là giọng nhân bản của bạn."
_PARAGRAPH_SPLIT = re.compile(r"\n+")
_BAD_VOICE_CHARS = re.compile(r"[\\/\x00-\x1f]")

model_lock = threading.RLock()
vieneu: Any = None
model_status: Dict[str, str] = {"state": "loading", "message": "Đang khởi động..."}
current_model_info: Dict[str, Any] = {
    "name": "VieNeu-TTS v3 Turbo",
    "backend": "onnx",
    "precision": os.getenv("CIT_CLONE_PRECISION", "int8"),
    "device": "cpu",
    "sample_rate": SAMPLE_RATE,
}


def _cuda_available() -> bool:
    try:
        import torch

        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _friendly_load_error(err: Exception) -> str:
    msg = str(err) or type(err).__name__
    if "DLL load failed" in msg or "onnxruntime_pybind11_state" in msg:
        missing = paths.missing_vcredist()
        if missing:
            return paths.vcredist_error_message(missing)
    return f"Không nạp được mô hình: {msg}"


def load_saved_voices(engine: Any) -> None:
    """Nạp giọng đóng gói cố định trước, rồi nạp thêm giọng nhân bản riêng của người dùng."""
    if not hasattr(engine, "load_extra_voices"):
        return

    bundled_path = paths.bundled_voices_path()
    if bundled_path.exists():
        bundled_count = engine.load_extra_voices(bundled_path)
        presets = getattr(engine, "_preset_voices", {}) or {}
        try:
            bundled_names = set(json.loads(bundled_path.read_text(encoding="utf-8")).get("presets", {}).keys())
        except Exception:
            bundled_names = set()
        for vname in bundled_names:
            if vname in presets and isinstance(presets[vname], dict):
                presets[vname]["is_custom"] = True
                presets[vname]["locked"] = True
        if bundled_count:
            print(f"Loaded {bundled_count} bundled permanent voice(s) from {bundled_path}")

    extra_path = paths.cloned_voices_path()
    if extra_path.exists():
        count = engine.load_extra_voices(extra_path)
        if count:
            print(f"Loaded {count} cloned voice(s) from {extra_path}")


def load_model_instance() -> None:
    """Nạp mô hình VieNeu-TTS v3 Turbo và các giọng nhân bản đã lưu."""
    global vieneu, current_model_info
    precision = os.getenv("CIT_CLONE_PRECISION", "int8").lower()
    if precision not in ("int8", "fp32"):
        precision = "int8"
    use_cuda = os.getenv("CIT_CLONE_DEVICE", "auto").lower() == "cuda" and _cuda_available()

    with model_lock:
        t0 = time.time()
        if use_cuda:
            vieneu = Vieneu(mode="v3turbo", backend="pytorch", device="cuda")
            current_model_info = {
                "name": "VieNeu-TTS v3 Turbo (GPU)",
                "backend": "pytorch",
                "precision": "fp32",
                "device": "cuda",
                "sample_rate": SAMPLE_RATE,
            }
        else:
            vieneu = Vieneu(mode="v3turbo", backend="onnx", precision=precision)
            current_model_info = {
                "name": f"VieNeu-TTS v3 Turbo ({precision.upper()} CPU)",
                "backend": "onnx",
                "precision": precision,
                "device": "cpu",
                "sample_rate": SAMPLE_RATE,
            }

        load_saved_voices(vieneu)
        print(f"Model ready in {time.time() - t0:.2f}s ({current_model_info['name']})")


def _startup_load() -> None:
    global model_status
    model_status = {
        "state": "loading",
        "message": "Đang nạp mô hình VieNeu-TTS v3 Turbo (lần đầu sẽ tự tải ~312 MB)...",
    }
    try:
        load_model_instance()
        model_status = {"state": "ok", "message": "Sẵn sàng"}
    except Exception as exc:
        model_status = {"state": "error", "message": _friendly_load_error(exc)}


if os.getenv("CIT_CLONE_SKIP_AUTOLOAD") != "1":
    threading.Thread(target=_startup_load, name="model-loader", daemon=True).start()


app = FastAPI(
    title="CIT Voice Clone",
    description="Ứng dụng nhân bản giọng nói tiếng Việt offline (chỉ dùng giọng nhân bản).",
    version="1.0.0",
)

class PrivateNetworkAccessMiddleware:
    """Cho phép trang HTTPS (như https://nguyenthanhazt.tech) gọi tới 127.0.0.1."""

    def __init__(self, app_asgi):
        self.app = app_asgi

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_pna(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                if not any(k.lower() == b"access-control-allow-private-network" for k, _ in headers):
                    headers.append((b"access-control-allow-private-network", b"true"))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_pna)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    allow_private_network=True,
    expose_headers=[
        "X-Duration-Seconds",
        "X-Elapsed-Seconds",
        "X-Sample-Rate",
        "X-AI-Generated",
    ],
)
app.add_middleware(PrivateNetworkAccessMiddleware)
app.include_router(history.router)

WEB_DIR = paths.app_root() / "web"
if WEB_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


def _require_model() -> None:
    if vieneu is None:
        raise HTTPException(
            status_code=503,
            detail=model_status.get("message", "Mô hình đang nạp, vui lòng chờ."),
        )


def _cloned_presets() -> Dict[str, dict]:
    presets = getattr(vieneu, "_preset_voices", {}) or {}
    return {k: v for k, v in presets.items() if isinstance(v, dict) and v.get("is_custom", False)}


def _validate_voice_name(raw_name: str) -> str:
    name = (raw_name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Tên giọng không được để trống.")
    if len(name) > 80:
        raise HTTPException(status_code=400, detail="Tên giọng tối đa 80 ký tự.")
    if _BAD_VOICE_CHARS.search(name):
        raise HTTPException(status_code=400, detail="Tên giọng không được chứa ký tự / hoặc \\.")
    return name


def _remove_quietly(*file_paths: Optional[Path | str]) -> None:
    for p in file_paths:
        if not p:
            continue
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def _normalize_ref_audio(file_bytes: bytes, original_filename: str = "sample.wav") -> str:
    """Chuẩn hóa âm thanh mẫu bất kỳ thành WAV PCM 16-bit mono (tối đa 30s đầu)."""
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".wav")
    tmp_path = tmp.name
    tmp.close()

    try:
        with sf.SoundFile(io.BytesIO(file_bytes)) as f:
            data = f.read(frames=int(f.samplerate * REF_AUDIO_MAX_READ_SECONDS), dtype="float32", always_2d=True)
            sr = f.samplerate
        sf.write(tmp_path, data.mean(axis=1), sr, format="WAV", subtype="PCM_16")
        return tmp_path
    except Exception:
        pass

    try:
        import librosa

        data, _ = librosa.load(
            io.BytesIO(file_bytes),
            sr=SAMPLE_RATE,
            mono=True,
            duration=REF_AUDIO_MAX_READ_SECONDS,
        )
        sf.write(tmp_path, data, SAMPLE_RATE, format="WAV", subtype="PCM_16")
        return tmp_path
    except Exception:
        pass

    _remove_quietly(tmp_path)
    suffix = Path(original_filename).suffix.lower() or "không rõ"
    raise HTTPException(
        status_code=400,
        detail=(
            f"Không đọc được file âm thanh mẫu ({suffix}). "
            "Hãy dùng WAV, MP3, FLAC, OGG hoặc chọn file qua giao diện web."
        ),
    )


def _duration_seconds(wav_path: str) -> float:
    try:
        return float(sf.info(wav_path).duration)
    except Exception:
        return 0.0


def _voice_fingerprint(voice_name: str, preset: dict) -> str:
    h = hashlib.blake2b(digest_size=12)
    h.update(voice_name.encode("utf-8"))
    emb = preset.get("speaker_emb")
    if emb is not None:
        h.update(np.asarray(emb, dtype=np.float32).tobytes())
    codes = preset.get("codes")
    if codes is not None:
        h.update(np.asarray(codes, dtype=np.int64).tobytes())
    return h.hexdigest()


def _cleanup_voice_previews(voice_name: str) -> None:
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]+", "_", voice_name)[:40] or "voice"
    for f in paths.previews_dir().glob(f"{safe_prefix}_*.wav"):
        _remove_quietly(f)


def _apply_speed(audio_f32: np.ndarray, speed: float, sr: int) -> np.ndarray:
    if abs(speed - 1.0) < 0.02 or len(audio_f32) == 0:
        return audio_f32
    return time_stretch(audio_f32, float(speed), sr)


def _text_blocks(text: str, limit: int = LONG_TEXT_BLOCK_CHARS) -> List[tuple[str, float]]:
    if len(text) <= limit:
        return [(text, 0.0)]
    units: List[tuple[int, str]] = []
    for pi, para in enumerate(p for p in _PARAGRAPH_SPLIT.split(text) if p.strip()):
        for sent in split_into_sentences(para) or [para.strip()]:
            units.append((pi, sent))

    blocks: List[tuple[str, float]] = []
    cur: List[tuple[int, str]] = []
    cur_len = 0
    for pi, sent in units:
        if cur and cur_len + len(sent) + 1 > limit:
            gap = V3_GAP_SILENCE["para"] if pi != cur[-1][0] else V3_GAP_SILENCE["sentence"]
            grouped: Dict[int, List[str]] = {}
            for p_idx, s in cur:
                grouped.setdefault(p_idx, []).append(s)
            blocks.append(("\n".join(" ".join(ss) for ss in grouped.values()), gap))
            cur, cur_len = [], 0
        cur.append((pi, sent))
        cur_len += len(sent) + 1
    if cur:
        grouped = {}
        for p_idx, s in cur:
            grouped.setdefault(p_idx, []).append(s)
        blocks.append(("\n".join(" ".join(ss) for ss in grouped.values()), 0.0))
    return blocks


def _synthesize_to_file(
    text: str,
    sr: int,
    infer_one,
    target_path: Path,
    *,
    speed: float = 1.0,
) -> int:
    segments = split_pauses(text)
    if not any(seg for seg, _ in segments):
        raise HTTPException(status_code=400, detail="Văn bản không có chữ để đọc.")

    written = 0
    with sf.SoundFile(str(target_path), "w", samplerate=sr, channels=1, format="WAV", subtype="PCM_16") as out:
        for seg, pause in segments:
            if seg:
                prev_tail: Optional[np.ndarray] = None
                gap_before = 0.0
                for block, gap in _text_blocks(seg):
                    wav = infer_one(block)
                    if wav is not None and len(wav) > 0:
                        wav_f32 = _apply_speed(np.asarray(wav, dtype=np.float32), speed, sr)
                        if prev_tail is not None and gap_before > 0:
                            pad = pause_pad_samples(prev_tail, wav_f32, sr, gap_before)
                            if pad > 0:
                                out.write(np.zeros(pad, dtype=np.float32))
                                written += pad
                        out.write(wav_f32)
                        written += len(wav_f32)
                        prev_tail = wav_f32[-sr * 10 :]
                    gap_before = gap
            if pause > 0:
                silence = np.zeros(int(round(sr * pause)), dtype=np.float32)
                out.write(silence)
                written += len(silence)
    return written


class _ClientGone(Exception):
    pass


async def _run_while_connected(request: Request, work):
    cancelled = threading.Event()

    async def watch():
        while not await request.is_disconnected():
            await asyncio.sleep(0.4)
        cancelled.set()

    watcher = asyncio.create_task(watch())
    try:
        return await run_in_threadpool(work, cancelled)
    except _ClientGone:
        raise HTTPException(status_code=499, detail="Đã dừng theo yêu cầu người dùng.")
    finally:
        watcher.cancel()


def _default_cloned_voice(cloned: Dict[str, dict]) -> str:
    for name, preset in cloned.items():
        if preset.get("locked", False):
            return name
    return next(iter(cloned))


def _resolve_cloned_voice(voice_id: Optional[str], *, fallback_to_default: bool = False) -> str:
    cloned = _cloned_presets()
    if not cloned:
        raise HTTPException(
            status_code=400,
            detail="Chưa có giọng nhân bản nào. Hãy sang tab Nhân bản giọng để tạo giọng trước.",
        )
    if not voice_id:
        return _default_cloned_voice(cloned)
    if voice_id not in cloned:
        if fallback_to_default:
            return _default_cloned_voice(cloned)
        raise HTTPException(
            status_code=400,
            detail=f"Không tìm thấy giọng nhân bản '{voice_id}'. Hãy chọn giọng đã nhân bản hợp lệ.",
        )
    return voice_id


def _make_infer_fn(voice_name: str, temperature: float, seed: Optional[int], cancelled: Optional[threading.Event] = None):
    def infer_seg(seg: str) -> np.ndarray:
        if cancelled is not None and cancelled.is_set():
            raise _ClientGone()
        with model_lock:
            if seed is not None:
                s = int(seed) % (2**32)
                np.random.seed(s)
                torch = sys.modules.get("torch")
                if torch is not None:
                    try:
                        torch.manual_seed(s)
                    except Exception:
                        pass
            return vieneu.infer(seg, voice=voice_name, temperature=float(temperature))

    return infer_seg


class TtsGenerateReq(BaseModel):
    text: str = Field(..., min_length=1)
    voice_id: Optional[str] = None
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    temperature: float = Field(default=0.8, ge=0.1, le=1.5)
    seed: Optional[int] = None
    format: str = Field(default="wav")


class ConversationTurn(BaseModel):
    speaker: str = Field(default="AI")
    text: str = Field(...)
    voice_id: Optional[str] = None


class ConversationReq(BaseModel):
    turns: List[ConversationTurn]
    silence_duration: float = Field(default=0.35, ge=0.0, le=5.0)
    speed: float = Field(default=1.0, ge=0.5, le=2.0)
    temperature: float = Field(default=0.8, ge=0.1, le=1.5)
    format: str = Field(default="wav")


@app.get("/", include_in_schema=False)
async def ui():
    index = WEB_DIR / "index.html"
    if index.exists():
        return FileResponse(index, media_type="text/html")
    return Response("UI not found in web/index.html", status_code=404, media_type="text/plain")


@app.get("/health")
async def health():
    cloned_count = len(_cloned_presets()) if vieneu is not None else 0
    return {
        "status": model_status.get("state", "loading" if vieneu is None else "ok"),
        "message": model_status.get("message", ""),
        "sample_rate": current_model_info.get("sample_rate", SAMPLE_RATE),
        "engine": current_model_info.get("name", "VieNeu-TTS v3 Turbo"),
        "precision": current_model_info.get("precision", "int8"),
        "device": current_model_info.get("device", "cpu"),
        "supports_cloning": True,
        "voice_count": cloned_count,
    }


@app.get("/voices")
async def list_voices_compat():
    """Endpoint tương thích CIT Voice Studio cho Văn phòng 3D (trả mảng phẳng)."""
    _require_model()
    sr = current_model_info.get("sample_rate", SAMPLE_RATE)
    out = []
    for name, preset in _cloned_presets().items():
        locked = bool(preset.get("locked", False))
        out.append(
            {
                "id": name,
                "name": name,
                "gender": "neutral",
                "description": "Giọng nhân bản cố định" if locked else "Giọng nhân bản",
                "is_custom": True,
                "locked": locked,
                "sample_rate": sr,
            }
        )
    out.sort(key=lambda item: not item["locked"])
    return out


@app.get("/api/voices")
async def list_cloned_voices():
    _require_model()
    sr = current_model_info.get("sample_rate", SAMPLE_RATE)
    voices_out = []
    for name, preset in _cloned_presets().items():
        auth = preset.get("authorization") if isinstance(preset.get("authorization"), dict) else {}
        voices_out.append(
            {
                "id": name,
                "name": name,
                "locked": bool(preset.get("locked", False)),
                "created_at": auth.get("created_at") or auth.get("accepted_at"),
                "sample_rate": sr,
            }
        )
    voices_out.sort(key=lambda item: not item["locked"])
    return {"voices": voices_out}


@app.post("/api/voices/clone")
async def clone_voice(
    name: str = Form(...),
    ref_audio: UploadFile = File(...),
    denoise: bool = Form(True),
):
    _require_model()
    clean_name = _validate_voice_name(name)
    if clean_name in _cloned_presets():
        raise HTTPException(status_code=409, detail="Tên giọng này đã tồn tại. Vui lòng chọn tên khác.")

    file_bytes = await ref_audio.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail="File âm thanh mẫu trống.")

    tmp_wav = _normalize_ref_audio(file_bytes, ref_audio.filename or "sample.wav")
    try:
        dur = _duration_seconds(tmp_wav)
        if not (3.0 <= dur <= MAX_REF_SECONDS):
            raise HTTPException(
                status_code=400,
                detail="Đoạn giọng mẫu cần dài từ 3 đến 15 giây (khuyến nghị 3–8 giây nói rõ, không nhạc nền).",
            )
        auth = {"created_at": datetime.now(timezone.utc).isoformat()}
        with model_lock:
            if clean_name in _cloned_presets():
                raise HTTPException(status_code=409, detail="Tên giọng này đã tồn tại. Vui lòng chọn tên khác.")
            voice_id = vieneu.add_voice(
                clean_name,
                tmp_wav,
                denoise=denoise,
                save=True,
                save_path=paths.cloned_voices_path(),
                authorization=auth,
            )
        _cleanup_voice_previews(clean_name)
        return {"status": "ok", "voice": {"id": voice_id, "name": clean_name}}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi khi nhân bản giọng: {exc}") from exc
    finally:
        _remove_quietly(tmp_wav)


@app.delete("/api/voices/{name}")
async def delete_cloned_voice(name: str):
    _require_model()
    cloned = _cloned_presets()
    preset = cloned.get(name)
    if preset is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy giọng nhân bản này.")
    if preset.get("locked", False):
        raise HTTPException(status_code=403, detail="Giọng này đã được đóng gói cố định và không thể xoá.")
    try:
        with model_lock:
            vieneu.remove_voice(name, save=True, save_path=paths.cloned_voices_path())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi khi xoá giọng: {exc}") from exc
    _cleanup_voice_previews(name)
    return {"status": "ok"}


@app.get("/api/voices/{name}/export")
async def export_cloned_voice(name: str):
    _require_model()
    preset = _cloned_presets().get(name)
    if preset is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy giọng nhân bản này.")
    emb = preset.get("speaker_emb")
    codes = preset.get("codes")
    payload = {
        "name": name,
        "is_custom": True,
        "speaker_emb": [round(float(x), 6) for x in np.asarray(emb).reshape(-1)] if emb is not None else None,
        "codes": np.asarray(codes, dtype=int).tolist() if codes is not None else None,
        "authorization": preset.get("authorization"),
    }
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return Response(
        content=raw,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'{name}.json')}"},
    )


@app.get("/api/voices/{name}/preview")
async def preview_cloned_voice(name: str):
    _require_model()
    cloned = _cloned_presets()
    preset = cloned.get(name)
    if preset is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy giọng nhân bản này.")

    fp = _voice_fingerprint(name, preset)
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]+", "_", name)[:40] or "voice"
    preview_file = paths.previews_dir() / f"{safe_prefix}_{fp}.wav"
    if not preview_file.exists():
        _cleanup_voice_previews(name)
        sr = current_model_info.get("sample_rate", SAMPLE_RATE)

        def build_preview():
            infer_fn = _make_infer_fn(name, temperature=0.75, seed=20251021)
            wav = infer_fn(VOICE_PREVIEW_TEXT)
            tmp_p = paths.previews_dir() / f".tmp-{fp}.wav"
            try:
                sf.write(str(tmp_p), np.asarray(wav, dtype=np.float32), sr, format="WAV", subtype="PCM_16")
                os.replace(tmp_p, preview_file)
            finally:
                _remove_quietly(tmp_p)

        await run_in_threadpool(build_preview)

    return FileResponse(preview_file, media_type="audio/wav")


@app.post("/api/tts/generate-to-history")
async def generate_to_history(req: TtsGenerateReq, request: Request):
    return await _run_while_connected(request, lambda cancelled: _generate_to_history_sync(req, cancelled))


def _generate_to_history_sync(req: TtsGenerateReq, cancelled: Optional[threading.Event] = None) -> dict:
    _require_model()
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Văn bản không được để trống.")
    voice_name = _resolve_cloned_voice(req.voice_id)
    sr = current_model_info.get("sample_rate", SAMPLE_RATE)

    t0 = time.time()
    tmp_wav = history.new_temp_path(".wav")
    try:
        infer_fn = _make_infer_fn(voice_name, req.temperature, req.seed, cancelled)
        samples = _synthesize_to_file(text, sr, infer_fn, tmp_wav, speed=req.speed)
        if samples == 0:
            raise HTTPException(status_code=500, detail="Không tạo được dữ liệu âm thanh.")
        if cancelled is not None and cancelled.is_set():
            raise _ClientGone()
        duration_sec = samples / sr
        entry = history.add_file(
            tmp_wav,
            text=text,
            voice_id=voice_name,
            voice_name=voice_name,
            duration_seconds=duration_sec,
            fmt="wav",
        )
    except (HTTPException, _ClientGone):
        _remove_quietly(tmp_wav)
        raise
    except Exception as exc:
        _remove_quietly(tmp_wav)
        raise HTTPException(status_code=500, detail=f"Lỗi tạo giọng nói: {exc}") from exc

    elapsed = time.time() - t0
    return {
        "entry": entry,
        "sample_rate": sr,
        "duration_seconds": round(duration_sec, 3),
        "elapsed_seconds": round(elapsed, 3),
        "rtf": round(elapsed / duration_sec, 3) if duration_sec else 0.0,
    }


@app.post("/api/tts/generate")
async def generate_tts(req: TtsGenerateReq):
    _require_model()
    text = (req.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="Văn bản không được để trống.")
    voice_name = _resolve_cloned_voice(req.voice_id, fallback_to_default=True)
    sr = current_model_info.get("sample_rate", SAMPLE_RATE)

    t0 = time.time()
    wav_path = history.new_temp_path(".wav")
    try:
        infer_fn = _make_infer_fn(voice_name, req.temperature, req.seed)
        samples = await run_in_threadpool(_synthesize_to_file, text, sr, infer_fn, wav_path, speed=req.speed)
        if samples == 0:
            raise HTTPException(status_code=500, detail="Không tạo được dữ liệu âm thanh.")
    except HTTPException:
        _remove_quietly(wav_path)
        raise
    except Exception as exc:
        _remove_quietly(wav_path)
        raise HTTPException(status_code=500, detail=f"Lỗi tạo giọng nói: {exc}") from exc

    duration_sec = samples / sr
    elapsed = time.time() - t0
    out_path, media_type, ext = wav_path, "audio/wav", "wav"
    if req.format.lower() == "mp3":
        mp3_path = wav_path.with_suffix(".mp3")
        if history.wav_file_to_mp3(wav_path, mp3_path):
            _remove_quietly(wav_path)
            out_path, media_type, ext = mp3_path, "audio/mpeg", "mp3"

    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'{voice_name}.{ext}')}",
        "X-Duration-Seconds": f"{duration_sec:.2f}",
        "X-Elapsed-Seconds": f"{elapsed:.2f}",
        "X-Sample-Rate": str(sr),
        "X-AI-Generated": "true",
    }
    return FileResponse(
        out_path,
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(_remove_quietly, out_path),
    )


def _synthesize_conversation_to_file(
    turns: List[ConversationTurn],
    sr: int,
    target_path: Path,
    *,
    silence_duration: float,
    speed: float,
    temperature: float,
) -> int:
    silence_samples = int(round(sr * max(0.0, float(silence_duration))))
    written = 0
    with sf.SoundFile(str(target_path), "w", samplerate=sr, channels=1, format="WAV", subtype="PCM_16") as out:
        for idx, turn in enumerate(turns):
            voice_name = _resolve_cloned_voice(turn.voice_id, fallback_to_default=True)
            infer_fn = _make_infer_fn(voice_name, temperature, seed=None)
            for seg, pause in split_pauses(turn.text.strip()):
                if seg:
                    for block, gap in _text_blocks(seg):
                        wav = infer_fn(block)
                        if wav is not None and len(wav) > 0:
                            wav_f32 = _apply_speed(np.asarray(wav, dtype=np.float32), speed, sr)
                            out.write(wav_f32)
                            written += len(wav_f32)
                        if gap > 0:
                            g_sil = np.zeros(int(round(sr * gap)), dtype=np.float32)
                            out.write(g_sil)
                            written += len(g_sil)
                if pause > 0:
                    p_sil = np.zeros(int(round(sr * pause)), dtype=np.float32)
                    out.write(p_sil)
                    written += len(p_sil)
            if idx < len(turns) - 1 and silence_samples > 0:
                out.write(np.zeros(silence_samples, dtype=np.float32))
                written += silence_samples
    return written


@app.post("/api/tts/conversation")
async def generate_conversation(req: ConversationReq):
    _require_model()
    valid_turns = [t for t in req.turns if (t.text or "").strip()]
    if not valid_turns:
        raise HTTPException(status_code=400, detail="Không có câu thoại hợp lệ để tổng hợp.")

    sr = current_model_info.get("sample_rate", SAMPLE_RATE)
    wav_path = history.new_temp_path(".wav")
    try:
        samples = await run_in_threadpool(
            _synthesize_conversation_to_file,
            valid_turns,
            sr,
            wav_path,
            silence_duration=req.silence_duration,
            speed=req.speed,
            temperature=req.temperature,
        )
        if samples == 0:
            raise HTTPException(status_code=500, detail="Không tạo được dữ liệu âm thanh.")
    except HTTPException:
        _remove_quietly(wav_path)
        raise
    except Exception as exc:
        _remove_quietly(wav_path)
        raise HTTPException(status_code=500, detail=f"Lỗi tạo hội thoại: {exc}") from exc

    duration_sec = samples / sr
    out_path, media_type, ext = wav_path, "audio/wav", "wav"
    if req.format.lower() == "mp3":
        mp3_path = wav_path.with_suffix(".mp3")
        if history.wav_file_to_mp3(wav_path, mp3_path):
            _remove_quietly(wav_path)
            out_path, media_type, ext = mp3_path, "audio/mpeg", "mp3"

    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(f'conversation.{ext}')}",
        "X-Duration-Seconds": f"{duration_sec:.2f}",
        "X-Sample-Rate": str(sr),
        "X-AI-Generated": "true",
    }
    return FileResponse(
        out_path,
        media_type=media_type,
        headers=headers,
        background=BackgroundTask(_remove_quietly, out_path),
    )


@app.get("/stream")
async def stream_tts(text: str, voice_id: Optional[str] = None, speed: float = 1.0):
    _require_model()
    clean = (text or "").strip()
    if not clean:
        raise HTTPException(status_code=400, detail="Thiếu tham số text.")
    voice_name = _resolve_cloned_voice(voice_id, fallback_to_default=True)
    sr = current_model_info.get("sample_rate", SAMPLE_RATE)
    wav_path = history.new_temp_path(".wav")
    try:
        infer_fn = _make_infer_fn(voice_name, temperature=0.8, seed=None)
        samples = await run_in_threadpool(_synthesize_to_file, clean, sr, infer_fn, wav_path, speed=speed)
        if samples == 0:
            raise HTTPException(status_code=500, detail="Không tạo được dữ liệu âm thanh.")
    except HTTPException:
        _remove_quietly(wav_path)
        raise
    except Exception as exc:
        _remove_quietly(wav_path)
        raise HTTPException(status_code=500, detail=f"Lỗi stream giọng nói: {exc}") from exc

    return FileResponse(
        wav_path,
        media_type="audio/wav",
        headers={"X-AI-Generated": "true", "X-Sample-Rate": str(sr)},
        background=BackgroundTask(_remove_quietly, wav_path),
    )


@app.post("/api/audio/mp3")
async def convert_to_mp3(file: UploadFile = File(...)):
    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="File audio trống.")
    try:
        data, sr = sf.read(io.BytesIO(content), dtype="float32")
        buf = io.BytesIO()
        try:
            with sf.SoundFile(buf, "w", samplerate=sr, channels=1 if data.ndim == 1 else data.shape[1], format="MP3") as out:
                out.write(data)
            return Response(content=buf.getvalue(), media_type="audio/mpeg")
        except Exception:
            wav_buf = io.BytesIO()
            with sf.SoundFile(wav_buf, "w", samplerate=sr, channels=1 if data.ndim == 1 else data.shape[1], format="WAV", subtype="PCM_16") as out:
                out.write(data)
            return Response(content=wav_buf.getvalue(), media_type="audio/wav")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Lỗi chuyển đổi MP3: {exc}") from exc


def main() -> None:
    import uvicorn

    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8002"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
