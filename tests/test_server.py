import io
import json
import os
import sys
from pathlib import Path

os.environ["CIT_CLONE_SKIP_AUTOLOAD"] = "1"

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from app import paths, server


class FakeV3Turbo:
    """Lightweight test double for V3TurboVieNeuTTS without loading ONNX weights."""

    def __init__(self, voices_path: Path):
        self._preset_voices = {}
        self._default_voice = None
        self.voices_path = voices_path
        self.load_extra_voices(voices_path)

    def load_extra_voices(self, path: Path) -> int:
        path = Path(path)
        if not path.exists():
            return 0
        data = json.loads(path.read_text(encoding="utf-8"))
        before = len(self._preset_voices)
        for k, v in data.get("presets", {}).items():
            if k in self._preset_voices:
                continue
            self._preset_voices[k] = {
                "is_custom": True,
                "locked": bool(v.get("locked", False)),
                "speaker_emb": np.asarray(v["speaker_emb"], dtype=np.float32),
                "codes": np.asarray(v["codes"], dtype=np.int64),
                "authorization": v.get("authorization"),
            }
        return len(self._preset_voices) - before

    def add_voice(self, name: str, ref_audio, *, denoise: bool = True, save: bool = False, save_path=None, authorization=None):
        self._preset_voices[name] = {
            "is_custom": True,
            "locked": False,
            "speaker_emb": np.ones(8, dtype=np.float32),
            "codes": np.ones((2, 4), dtype=np.int64),
            "authorization": authorization,
        }
        if save and save_path is not None:
            self._persist(Path(save_path))
        return name

    def remove_voice(self, name: str, save: bool = False, save_path=None):
        self._preset_voices.pop(name, None)
        if save and save_path is not None:
            self._persist(Path(save_path))

    def _persist(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        presets = {
            k: {
                "is_custom": True,
                "speaker_emb": v["speaker_emb"].tolist(),
                "codes": v["codes"].tolist(),
                "authorization": v.get("authorization"),
            }
            for k, v in self._preset_voices.items()
            if not v.get("locked", False)
        }
        path.write_text(json.dumps({"presets": presets}, ensure_ascii=False), encoding="utf-8")

    def infer(self, text: str, voice: str = None, temperature: float = 0.8):
        assert voice in self._preset_voices
        # Return 0.4s sine wave at 48kHz
        t = np.linspace(0, 0.4, int(48_000 * 0.4), endpoint=False, dtype=np.float32)
        return 0.2 * np.sin(2 * np.pi * 220 * t)


def _wav_bytes(seconds: float, sr: int = 16_000) -> bytes:
    t = np.linspace(0, seconds, int(sr * seconds), endpoint=False, dtype=np.float32)
    audio = 0.25 * np.sin(2 * np.pi * 440 * t)
    buf = io.BytesIO()
    sf.write(buf, audio, sr, format="WAV", subtype="PCM_16")
    return buf.getvalue()


@pytest.fixture()
def isolated_client(tmp_path, monkeypatch):
    data_root = tmp_path / "data"
    data_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(paths, "data_dir", lambda: data_root)
    fake_engine = FakeV3Turbo(paths.cloned_voices_path())
    monkeypatch.setattr(server, "vieneu", fake_engine)
    monkeypatch.setattr(
        server,
        "model_status",
        {"state": "ok", "message": "Sẵn sàng"},
    )
    return TestClient(server.app), data_root


def test_zero_preset_voices_on_startup(isolated_client):
    client, _ = isolated_client
    bundled_presets = paths.app_root() / "src" / "vieneu" / "assets" / "voices_v3_turbo.json"
    assert not bundled_presets.exists()

    res = client.get("/api/voices")
    assert res.status_code == 200
    assert res.json()["voices"] == []

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["voice_count"] == 0


def test_tts_without_cloned_voices_returns_400(isolated_client):
    client, _ = isolated_client
    res = client.post(
        "/api/tts/generate-to-history",
        json={"text": "Xin chào mọi người."},
    )
    assert res.status_code == 400
    assert "Chưa có giọng nhân bản" in res.json()["detail"]


def test_clone_voice_validation_and_lifecycle(isolated_client):
    client, data_root = isolated_client

    # 1. Too short (< 3s) -> 400
    res_short = client.post(
        "/api/voices/clone",
        data={"name": "Ngắn", "denoise": "true"},
        files={"ref_audio": ("short.wav", _wav_bytes(1.0), "audio/wav")},
    )
    assert res_short.status_code == 400

    # 2. Invalid name containing slash -> 400
    res_bad_name = client.post(
        "/api/voices/clone",
        data={"name": "bad/name", "denoise": "true"},
        files={"ref_audio": ("good.wav", _wav_bytes(4.0), "audio/wav")},
    )
    assert res_bad_name.status_code == 400

    # 3. Valid 4s WAV -> 200 and persisted in cloned_voices.json
    res_ok = client.post(
        "/api/voices/clone",
        data={"name": "Giọng Test", "denoise": "true"},
        files={"ref_audio": ("good.wav", _wav_bytes(4.0), "audio/wav")},
    )
    assert res_ok.status_code == 200
    assert res_ok.json()["voice"]["id"] == "Giọng Test"
    assert (data_root / "cloned_voices.json").exists()

    # 4. Appears in GET /api/voices
    voices_res = client.get("/api/voices")
    assert len(voices_res.json()["voices"]) == 1
    assert voices_res.json()["voices"][0]["name"] == "Giọng Test"

    # 5. Duplicate name -> 409
    res_dup = client.post(
        "/api/voices/clone",
        data={"name": "Giọng Test", "denoise": "true"},
        files={"ref_audio": ("good.wav", _wav_bytes(4.0), "audio/wav")},
    )
    assert res_dup.status_code == 409

    # 6. Preview voice -> 200 audio/wav
    prev_res = client.get("/api/voices/Giọng Test/preview")
    assert prev_res.status_code == 200
    assert prev_res.headers["content-type"].startswith("audio/wav")
    assert len(prev_res.content) > 44

    # 7. Generate TTS with pause tag + speed -> saved in isolated history
    tts_res = client.post(
        "/api/tts/generate-to-history",
        json={
            "text": "Xin chào! [nghỉ 0.5s] Hôm nay trời đẹp quá.",
            "voice_id": "Giọng Test",
            "speed": 1.15,
            "temperature": 0.8,
            "seed": 1234,
        },
    )
    assert tts_res.status_code == 200
    payload = tts_res.json()
    entry = payload["entry"]
    assert entry["voice_name"] == "Giọng Test"
    assert payload["duration_seconds"] > 0.5

    hist_list = client.get("/api/history")
    assert hist_list.status_code == 200
    assert len(hist_list.json()["entries"]) == 1

    audio_res = client.get(entry["audio_url"])
    assert audio_res.status_code == 200
    assert audio_res.headers["content-type"].startswith("audio/wav")

    mp3_res = client.get(entry["mp3_url"])
    assert mp3_res.status_code == 200
    assert mp3_res.headers["content-type"].startswith(("audio/mpeg", "audio/wav"))

    del_hist = client.delete(f"/api/history/{entry['id']}")
    assert del_hist.status_code == 200
    assert client.get("/api/history").json()["entries"] == []

    # 8. Delete cloned voice -> 200 and empty voices list
    del_voice = client.delete("/api/voices/Giọng Test")
    assert del_voice.status_code == 200
    assert client.get("/api/voices").json()["voices"] == []


def test_static_ui_served_with_correct_mime(isolated_client):
    client, _ = isolated_client
    root = client.get("/")
    assert root.status_code == 200
    assert "text/html" in root.headers["content-type"]

    js = client.get("/static/app.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]


def test_paths_isolated_from_original_app(monkeypatch):
    monkeypatch.delenv("HF_HOME", raising=False)
    root = str(paths.app_root()).lower()
    voices_p = str(paths.cloned_voices_path()).lower()
    hist_p = str(paths.history_dir()).lower()
    hf_p = str(paths.setup_hf_home()).lower()

    assert "citvoicestudio" not in voices_p
    assert "citvoicestudio" not in hist_p
    assert "citvoicestudio" not in hf_p
    assert voices_p.startswith(root)
    assert hist_p.startswith(root)
    assert hf_p.startswith(root)
    assert "torch" not in sys.modules


def test_bundled_voice_is_locked_and_exportable(isolated_client):
    client, _ = isolated_client
    bundled_path = paths.bundled_voices_path()
    assert bundled_path.exists()

    server.load_saved_voices(server.vieneu)

    voices_res = client.get("/api/voices")
    assert voices_res.status_code == 200
    voices = voices_res.json()["voices"]
    assert len(voices) >= 1
    assert voices[0]["name"] == "Giọng của tôi"
    assert voices[0]["locked"] is True

    # Cannot delete a locked bundled voice
    del_res = client.delete("/api/voices/Giọng của tôi")
    assert del_res.status_code == 403

    # Cannot overwrite with duplicate clone name
    dup_res = client.post(
        "/api/voices/clone",
        data={"name": "Giọng của tôi", "denoise": "true"},
        files={"ref_audio": ("good.wav", _wav_bytes(4.0), "audio/wav")},
    )
    assert dup_res.status_code == 409

    # Can export voice JSON backup
    exp_res = client.get("/api/voices/Giọng của tôi/export")
    assert exp_res.status_code == 200
    exported = exp_res.json()
    assert exported["name"] == "Giọng của tôi"
    assert len(exported["speaker_emb"]) == 192
    assert len(exported["codes"]) > 0

    # Can synthesize TTS with bundled voice
    tts_res = client.post(
        "/api/tts/generate-to-history",
        json={"text": "Xin chào, đây là giọng đóng gói cố định.", "voice_id": "Giọng của tôi"},
    )
    assert tts_res.status_code == 200


def test_3d_office_bridge_compatibility(isolated_client):
    client, _ = isolated_client
    server.load_saved_voices(server.vieneu)

    # 1. Flat /voices list for 3D office bridge & client
    voices_res = client.get("/voices")
    assert voices_res.status_code == 200
    voices_list = voices_res.json()
    assert isinstance(voices_list, list)
    assert voices_list[0]["id"] == "Giọng của tôi"
    assert voices_list[0]["locked"] is True

    # 2. CORS + Private Network Access preflight from https://nguyenthanhazt.tech
    pre = client.options(
        "/health",
        headers={
            "Origin": "https://nguyenthanhazt.tech",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Private-Network": "true",
        },
    )
    assert pre.status_code == 200
    assert pre.headers.get("access-control-allow-origin") == "*"
    assert pre.headers.get("access-control-allow-private-network") == "true"

    # 3. Legacy preset voice_id falls back to bundled cloned voice
    gen_res = client.post(
        "/api/tts/generate",
        json={"text": "Xin chào sếp từ văn phòng 3D.", "voice_id": "Hải Đăng", "speed": 1.05},
    )
    assert gen_res.status_code == 200
    assert gen_res.headers["content-type"].startswith("audio/wav")
    assert gen_res.headers.get("x-ai-generated") == "true"

    # 4. Conversation endpoint
    convo_res = client.post(
        "/api/tts/conversation",
        json={
            "turns": [
                {"speaker": "Leader MRT", "text": "Báo cáo tiến độ hôm nay.", "voice_id": "Hải Đăng"},
                {"speaker": "Coder", "text": "Đã kết nối giọng nhân bản thành công.", "voice_id": "Minh Quân"},
            ],
            "silence_duration": 0.2,
            "speed": 1.0,
        },
    )
    assert convo_res.status_code == 200
    assert convo_res.headers["content-type"].startswith("audio/wav")
    assert float(convo_res.headers.get("x-duration-seconds", "0")) > 0

    # 5. Stream endpoint
    stream_res = client.get("/stream", params={"text": "Xin chào", "voice_id": "Hải Đăng"})
    assert stream_res.status_code == 200
    assert stream_res.headers["content-type"].startswith("audio/wav")


