"""Cross-platform active media & headset detection (PipeWire on Linux, WASAPI on Windows)."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

HEADSET_KEYWORDS = (
    "headset",
    "headphone",
    "earphone",
    "airpods",
    "buds",
    "wh3024",
    "fone",
    "auricular",
    "hands-free",
    "handsfree",
)

IGNORED_APP_KEYWORDS = (
    "partybox",
    "pw-play",
    "paplay",
    "aplay",
    "speech-dispatcher",
    "gsd-media-keys",
    "python.exe",
    "pythonw.exe",
)

IGNORED_MEDIA_ROLES = {"event", "notification", "phone"}


@dataclass
class MediaStatus:
    playing: bool = False
    using_headset: bool = False
    active_apps: list[str] = field(default_factory=list)


def _is_headset_text(text: str) -> bool:
    low = (text or "").lower()
    return any(kw in low for kw in HEADSET_KEYWORDS)


def _is_ignored_app(text: str) -> bool:
    low = (text or "").lower()
    return any(kw in low for kw in IGNORED_APP_KEYWORDS)


async def _detect_linux_pipewire() -> MediaStatus:
    try:
        proc = await asyncio.create_subprocess_exec(
            "pw-dump",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=3.0)
        if proc.returncode != 0 or not stdout:
            return MediaStatus()
        data = json.loads(stdout.decode("utf-8", errors="replace"))
    except Exception as exc:
        log.debug("PipeWire media check failed: %s", exc)
        return MediaStatus()

    default_sink_name: str | None = None
    for obj in data:
        if obj.get("type") == "PipeWire:Interface:Metadata":
            for item in obj.get("metadata", []):
                if item.get("key") == "default.audio.sink":
                    val = item.get("value")
                    if isinstance(val, dict) and val.get("name"):
                        default_sink_name = str(val["name"])

    using_headset = False
    active_apps: list[str] = []

    for obj in data:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        info = obj.get("info") or {}
        props = info.get("props") or {}
        media_class = props.get("media.class", "")
        state = str(info.get("state", "")).lower()

        if media_class == "Audio/Sink":
            node_name = str(props.get("node.name", ""))
            desc = str(props.get("node.description", ""))
            form = str(props.get("device.form-factor", "")).lower()
            icon = str(props.get("device.icon-name", ""))
            is_headset = (
                form in {"headset", "headphone"}
                or _is_headset_text(f"{node_name} {desc} {icon}")
            )
            if is_headset and (node_name == default_sink_name or state == "running"):
                using_headset = True

        elif media_class == "Stream/Output/Audio" and state == "running":
            role = str(props.get("media.role", "")).lower()
            if role in IGNORED_MEDIA_ROLES:
                continue
            app_name = str(props.get("application.name") or props.get("node.name") or "media")
            if _is_ignored_app(app_name) or _is_ignored_app(str(props.get("node.name", ""))):
                continue
            active_apps.append(app_name)

    return MediaStatus(
        playing=bool(active_apps),
        using_headset=using_headset,
        active_apps=active_apps,
    )


def _detect_windows_wasapi_sync() -> MediaStatus:
    try:
        import comtypes
        from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    except Exception as exc:
        log.debug("Windows WASAPI (pycaw) unavailable: %s", exc)
        return MediaStatus()

    coinit_ok = False
    try:
        comtypes.CoInitialize()
        coinit_ok = True

        using_headset = False
        try:
            device = AudioUtilities.GetSpeakers()
            if device is not None:
                # Current pycaw returns an AudioDevice here already; older
                # versions may return the raw IMMDevice instead.
                friendly = getattr(device, "FriendlyName", "") or ""
                if not friendly and hasattr(device, "GetId"):
                    wrapped = AudioUtilities.CreateDevice(device)
                    friendly = getattr(wrapped, "FriendlyName", "") or ""
                if _is_headset_text(friendly):
                    using_headset = True
        except Exception:
            pass

        active_apps: list[str] = []
        for session in AudioUtilities.GetAllSessions():
            try:
                if session.State != 1:  # AudioSessionStateActive
                    continue
                proc = session.Process
                if proc is None:
                    continue
                proc_name = proc.name() or ""
                if _is_ignored_app(proc_name):
                    continue

                is_audible = True
                try:
                    meter = session._ctl.QueryInterface(IAudioMeterInformation)
                    peak = meter.GetPeakValue()
                    is_audible = peak > 0.001
                except Exception:
                    pass

                if is_audible:
                    active_apps.append(proc_name)
            except Exception:
                continue

        return MediaStatus(
            playing=bool(active_apps),
            using_headset=using_headset,
            active_apps=active_apps,
        )
    except Exception as exc:
        log.debug("Windows WASAPI media check failed: %s", exc)
        return MediaStatus()
    finally:
        if coinit_ok:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass


async def detect_media_status() -> MediaStatus:
    """Detect whether media audio is currently playing and whether a headset is in use."""
    if sys.platform.startswith("linux"):
        return await _detect_linux_pipewire()
    if sys.platform == "win32":
        return await asyncio.to_thread(_detect_windows_wasapi_sync)
    return MediaStatus()
