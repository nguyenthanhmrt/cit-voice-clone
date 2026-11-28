

def Vieneu(mode="v3turbo", **kwargs):
    """Factory function for VieNeu-TTS (v3 Turbo voice cloning)."""
    if mode != "v3turbo":
        raise ValueError(f"Chế độ không hỗ trợ: {mode!r}. Chỉ hỗ trợ 'v3turbo'.")
    from .v3turbo import V3TurboVieNeuTTS
    return V3TurboVieNeuTTS(**kwargs)
