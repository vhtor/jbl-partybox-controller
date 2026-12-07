"""Cross-platform near-inaudible audio pulse to prevent PartyBox 20-minute auto-standby."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import shutil
import struct
import sys
import wave
from pathlib import Path

log = logging.getLogger(__name__)

SAMPLE_RATE = 44100
DURATION_SEC = 1.0
FREQ_HZ = 28.0
AMPLITUDE = 260  # ~ -42 dBFS (16-bit signed max is 32767): imperceptible, non-zero signal


def _cache_wav_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "jbl-partybox-controller" / "keepalive-pulse.wav"


def ensure_pulse_wav() -> Path:
    """Create (once) a 1-second smooth 28 Hz low-level WAV file with fade-in/out (zero click)."""
    path = _cache_wav_path()
    if path.exists() and path.stat().st_size > 44:
        return path

    path.parent.mkdir(parents=True, exist_ok=True)
    n_samples = int(SAMPLE_RATE * DURATION_SEC)
    fade_samples = int(SAMPLE_RATE * 0.12)
    frames = bytearray(n_samples * 2)

    for i in range(n_samples):
        env = 1.0
        if i < fade_samples:
            env = i / fade_samples
        elif i > n_samples - fade_samples:
            env = max(0.0, (n_samples - i) / fade_samples)
        val = int(round(AMPLITUDE * env * math.sin(2.0 * math.pi * FREQ_HZ * i / SAMPLE_RATE)))
        struct.pack_into("<h", frames, i * 2, val)

    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(bytes(frames))

    return path


async def play_keepalive_pulse() -> bool:
    """Play the near-inaudible keep-alive audio pulse once without blocking the event loop."""
    wav_path = ensure_pulse_wav()

    if sys.platform == "win32":
        import winsound

        def _play_win() -> None:
            winsound.PlaySound(str(wav_path), winsound.SND_FILENAME | winsound.SND_NODEFAULT)

        try:
            await asyncio.to_thread(_play_win)
            return True
        except Exception as exc:
            log.warning("Windows keep-alive audio pulse failed: %s", exc)
            return False

    player = shutil.which("pw-play") or shutil.which("paplay") or shutil.which("aplay")
    if not player:
        log.warning("No audio player found (pw-play/paplay/aplay) for keep-alive pulse")
        return False

    cmd = [player, "-q", str(wav_path)] if Path(player).name == "aplay" else [player, str(wav_path)]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=5.0)
        return proc.returncode == 0
    except Exception as exc:
        log.warning("Linux keep-alive audio pulse failed (%s): %s", player, exc)
        return False
