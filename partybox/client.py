"""High-level PartyBox client with persistent connection, keep-alive, and state tracking."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any

from .keepawake import play_keepalive_pulse
from .protocol import (
    VOLUME_MAX,
    SpeakerState,
    cmd_heartbeat,
    cmd_media_action,
    cmd_power_off,
    cmd_power_on,
    cmd_req_dev_info,
    cmd_req_light_info,
    cmd_req_player_info,
    cmd_set_light_color,
    cmd_set_light_pattern,
    cmd_set_light_switch,
    cmd_set_mute,
    cmd_set_volume,
    normalize_hex_color,
    parse_frames,
    parse_hex_color,
)
from .transport import (
    BleTransport,
    ClassicAttTransport,
    discover_partybox_ble_candidates,
    find_paired_partybox_mac_linux,
)

log = logging.getLogger(__name__)


def _classify_connect_error(exc: Exception) -> tuple[str, str]:
    """Translate raw BLE / OS exceptions into an error code and a friendly user message."""
    text = f"{type(exc).__name__} {exc}".lower()
    if any(
        token in text
        for token in (
            "no_bluetooth",
            "no bluetooth adapters",
            "powered_off",
            "powered off",
            "adapter not found",
            "bluetooth is turned off",
            "bluetoothnotavailable",
            "radio is off",
        )
    ):
        return ("bluetooth_off", "Bluetooth desligado ou indisponível neste computador.")
    if any(
        token in text
        for token in (
            "not found",
            "timeout",
            "timed out",
            "no route to host",
            "host is down",
            "connection refused",
        )
    ):
        return ("speaker_off", "A caixa está totalmente desligada, ligue-a fisicamente.")
    return (
        "connect_failed",
        "Não foi possível conectar à caixa. Verifique se ela está ligada e desconectada do app JBL.",
    )


def _default_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home()))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "jbl-partybox-controller" / "config.json"


def _snap_percent_to_hardware(pct: int) -> int:
    """Snap a 0-100 percentage to the nearest achievable PartyBox hardware step (0-32)."""
    clamped = max(0, min(100, int(pct)))
    level = round((clamped / 100.0) * VOLUME_MAX)
    return round((level / VOLUME_MAX) * 100)


class PartyBoxClient:
    """Manages connection, heartbeat, state synchronization, and commands for a JBL PartyBox."""

    def __init__(self, mac_address: str | None = None, config_path: Path | None = None) -> None:
        self._config_path = config_path or _default_config_path()
        self.state = SpeakerState()
        self._transport: BleTransport | ClassicAttTransport | None = None
        self._cmd_lock = asyncio.Lock()
        self._connect_lock = asyncio.Lock()
        self._heartbeat_task: asyncio.Task | None = None
        self._keep_awake_task: asyncio.Task | None = None
        self._user_powered_off = False

        saved = self._load_config()
        self.state.mac = (
            (mac_address or saved.get("mac") or find_paired_partybox_mac_linux() or "").upper() or None
        )
        if saved.get("speaker_name"):
            self.state.speaker_name = saved["speaker_name"]
        if saved.get("ble_address"):
            self.state.ble_address = str(saved["ble_address"]).upper()
        self.startup_volume_enabled: bool = bool(saved.get("startup_volume_enabled", False))
        self.startup_volume_percent: int = _snap_percent_to_hardware(int(saved.get("startup_volume_percent", 69)))
        self.keep_awake: bool = bool(saved.get("keep_awake", False))
        self.keep_awake_interval_sec: int = max(60, int(saved.get("keep_awake_interval_sec", 900)))
        self.light_pref_set: bool = bool(saved.get("light_pref_set", False))
        self.light_enabled: bool = bool(saved.get("light_enabled", True))
        try:
            self.light_color: str = normalize_hex_color(saved.get("light_color", "#ff5500"))
        except ValueError:
            self.light_color = "#ff5500"
        self.state.light_enabled = self.light_enabled
        self.state.light_color = self.light_color

    def snapshot(self) -> dict[str, Any]:
        data = self.state.to_dict()
        data["startup_volume_enabled"] = self.startup_volume_enabled
        data["startup_volume_percent"] = self.startup_volume_percent
        data["keep_awake"] = self.keep_awake
        if self.light_pref_set:
            data["light_enabled"] = self.light_enabled
            data["light_color"] = self.light_color
        return data

    def update_settings(
        self,
        startup_volume_enabled: bool | None = None,
        startup_volume_percent: int | None = None,
        keep_awake: bool | None = None,
    ) -> dict[str, Any]:
        if startup_volume_enabled is not None:
            self.startup_volume_enabled = bool(startup_volume_enabled)
        if startup_volume_percent is not None:
            self.startup_volume_percent = _snap_percent_to_hardware(int(startup_volume_percent))
        if keep_awake is not None:
            self.keep_awake = bool(keep_awake)
            if self.keep_awake:
                self._user_powered_off = False
                self.start_keep_awake()
            else:
                self.stop_keep_awake()
        self._save_config()
        return self.snapshot()

    def start_keep_awake(self) -> None:
        if not self.keep_awake:
            return
        if self._keep_awake_task and not self._keep_awake_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._keep_awake_task = loop.create_task(self._keep_awake_loop())
        except RuntimeError:
            pass

    def stop_keep_awake(self) -> None:
        task = self._keep_awake_task
        self._keep_awake_task = None
        if task and not task.done():
            task.cancel()

    async def _keep_awake_loop(self) -> None:
        elapsed = 0
        try:
            while self.keep_awake:
                await asyncio.sleep(15)
                if not self.keep_awake or self._user_powered_off or not self.is_connected:
                    # Never auto-power-on a disconnected speaker (respects physical power-off)
                    elapsed = 0
                    continue

                elapsed += 15
                if elapsed >= self.keep_awake_interval_sec:
                    elapsed = 0
                    ok = await play_keepalive_pulse()
                    log.info("Keep-awake audio pulse sent (ok=%s)", ok)
        except asyncio.CancelledError:
            return

    def _load_config(self) -> dict[str, Any]:
        try:
            if self._config_path.exists():
                return json.loads(self._config_path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.debug("Failed to read config: %s", exc)
        return {}

    def _save_config(self) -> None:
        try:
            self._config_path.parent.mkdir(parents=True, exist_ok=True)
            data = {
                "mac": self.state.mac,
                "ble_address": self.state.ble_address,
                "speaker_name": self.state.speaker_name,
                "startup_volume_enabled": self.startup_volume_enabled,
                "startup_volume_percent": self.startup_volume_percent,
                "keep_awake": self.keep_awake,
                "keep_awake_interval_sec": self.keep_awake_interval_sec,
                "light_pref_set": self.light_pref_set,
                "light_enabled": self.light_enabled,
                "light_color": self.light_color,
            }
            self._config_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as exc:
            log.debug("Failed to save config: %s", exc)

    def _on_data(self, raw: bytes) -> None:
        for cmd, payload in parse_frames(raw):
            parsed = self.state.apply_frame(cmd, payload)
            log.debug("RX frame cmd=0x%02x parsed=%s", cmd, parsed)
            if parsed.get("type") == "dev_info" and self.state.mac:
                self._save_config()

    def _clear_runtime_state(self) -> None:
        self.state.connected = False
        self.state.transport = "none"
        self.state.volume = None
        self.state.battery = None
        self.state.charging = None
        self.state.product_id = None
        self.state.firmware = None
        self.state.serial = None
        self.state.playback_status = "stopped"
        self.state.song = ""
        self.state.artist = ""

    def _is_speaker_awake(self) -> bool:
        return any(
            val is not None
            for val in (
                self.state.volume,
                self.state.battery,
                self.state.charging,
                self.state.firmware,
                self.state.product_id,
            )
        )

    def _on_disconnect(self) -> None:
        log.info("Speaker disconnected")
        self._clear_runtime_state()
        self._transport = None
        self._stop_heartbeat()

    def _start_heartbeat(self) -> None:
        self._stop_heartbeat()
        self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    def _stop_heartbeat(self) -> None:
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task and not task.done():
            task.cancel()

    async def _heartbeat_loop(self) -> None:
        try:
            while self.is_connected:
                await asyncio.sleep(5.0)
                if not self.is_connected:
                    break
                try:
                    await self._send_raw(cmd_heartbeat())
                except Exception as exc:
                    log.debug("Heartbeat failed: %s", exc)
                    break
        except asyncio.CancelledError:
            return

    @property
    def is_connected(self) -> bool:
        return bool(self._transport and self._transport.is_connected)

    async def _finalize_connected(self, transport_name: str, allow_standby: bool) -> dict[str, Any]:
        """Verify the speaker is actually awake (not in BLE standby) before marking connected."""
        if allow_standby:
            self.state.connected = True
            self.state.transport = transport_name
            self._start_heartbeat()
            return self.snapshot()

        await self.refresh()
        if not self._is_speaker_awake():
            log.info("Speaker BLE responded in standby (no dev/player info); treating as standby/disconnected")
            await self.disconnect()
            return self.snapshot()

        self.state.connected = True
        self.state.transport = transport_name
        self._start_heartbeat()
        self.start_keep_awake()
        await self._apply_startup_volume()
        await self._apply_saved_light()
        return self.snapshot()

    async def connect(self, scan_timeout: float = 6.0, allow_standby: bool = False) -> dict[str, Any]:
        """Connect via BLE first (works in standby & Windows/Linux), falling back to Classic ATT on Linux."""
        async with self._connect_lock:
            if self.is_connected:
                return self.snapshot()

            self.state.last_error = None
            self.state.last_error_code = None
            ble_code: str | None = None
            ble_error: str | None = None

            # 1. Try BLE discovery + connection (testing all ranked candidates)
            try:
                candidates = await discover_partybox_ble_candidates(
                    target_address=self.state.mac,
                    timeout=scan_timeout,
                )
                if candidates:
                    last_exc: Exception | None = None
                    for dev in candidates:
                        try:
                            transport = BleTransport(self._on_data, self._on_disconnect)
                            await transport.connect(dev)
                            self._transport = transport
                            self.state.ble_address = transport.address
                            if dev.name:
                                self.state.speaker_name = dev.name
                            self._user_powered_off = False
                            self._save_config()
                            return await self._finalize_connected("ble", allow_standby=allow_standby)
                        except Exception as exc:
                            last_exc = exc
                            log.warning("BLE candidate %s failed: %s", dev.address, exc)
                    if last_exc is not None:
                        ble_code, ble_error = _classify_connect_error(last_exc)
                else:
                    ble_code = "speaker_off"
                    ble_error = "A caixa está totalmente desligada, ligue-a fisicamente."
            except Exception as exc:
                ble_code, ble_error = _classify_connect_error(exc)
                log.warning("BLE connect failed (%s): %s", ble_code, exc)

            # 1b. Windows direct BLE fallback: when already playing A2DP audio, the speaker may
            # stop advertising BLE, so try connecting directly to known cached/paired addresses.
            if sys.platform == "win32" and ble_code != "bluetooth_off":
                direct_addrs = [
                    addr for addr in dict.fromkeys([self.state.ble_address, self.state.mac]) if addr
                ]
                for addr in direct_addrs:
                    try:
                        log.info("Trying direct Windows BLE connect to %s", addr)
                        transport = BleTransport(self._on_data, self._on_disconnect)
                        await transport.connect(addr, timeout=10.0)
                        self._transport = transport
                        self.state.ble_address = transport.address
                        self._user_powered_off = False
                        self._save_config()
                        return await self._finalize_connected("ble", allow_standby=allow_standby)
                    except Exception as exc:
                        log.warning("Direct Windows BLE connect to %s failed: %s", addr, exc)

            # 2. Linux fallback: Classic Bluetooth ATT over L2CAP PSM 31 (when A2DP audio is connected)
            if sys.platform.startswith("linux") and ble_code != "bluetooth_off":
                mac = self.state.mac or find_paired_partybox_mac_linux()
                if mac:
                    try:
                        att = ClassicAttTransport(self._on_data, self._on_disconnect)
                        await att.connect(mac)
                        self._transport = att
                        self.state.mac = mac
                        self._user_powered_off = False
                        return await self._finalize_connected("classic_att", allow_standby=allow_standby)
                    except Exception as exc:
                        log.warning("Classic ATT fallback failed: %s", exc)

            self.state.last_error_code = ble_code
            self.state.last_error = ble_error

            raise RuntimeError(self.state.last_error or "Não foi possível conectar à PartyBox")

    async def _apply_startup_volume(self) -> None:
        if not self.startup_volume_enabled or not self.is_connected:
            return
        try:
            level = round((self.startup_volume_percent / 100.0) * VOLUME_MAX)
            log.info("Applying startup volume: %d%% (level %d/%d)", self.startup_volume_percent, level, VOLUME_MAX)
            await self._send_raw(cmd_set_volume(level))
            await asyncio.sleep(0.3)
            await self._send_raw(cmd_req_player_info())
            await asyncio.sleep(0.35)
            # If speaker was still finishing physical boot and ignored the first volume write, retry once
            if self.is_connected and self.state.volume != level:
                await asyncio.sleep(0.5)
                await self._send_raw(cmd_set_volume(level))
                await asyncio.sleep(0.3)
                await self._send_raw(cmd_req_player_info())
                await asyncio.sleep(0.35)
        except Exception as exc:
            log.warning("Failed to apply startup volume: %s", exc)

    async def _send_light_state(self, enabled: bool, color: str) -> None:
        if not enabled:
            await self._send_raw(cmd_set_light_switch(False))
            await asyncio.sleep(0.08)
            await self._send_raw(cmd_set_light_pattern(0))
        else:
            r, g, b = parse_hex_color(color)
            await self._send_raw(cmd_set_light_switch(True))
            await asyncio.sleep(0.08)
            await self._send_raw(cmd_set_light_pattern(13))  # Freeze (static light mode)
            await asyncio.sleep(0.08)
            await self._send_raw(cmd_set_light_color(r, g, b, static=True))
        await asyncio.sleep(0.12)

    async def _apply_saved_light(self) -> None:
        if not self.light_pref_set or not self.is_connected:
            return
        try:
            log.info("Applying saved light state: enabled=%s color=%s", self.light_enabled, self.light_color)
            await self._send_light_state(self.light_enabled, self.light_color)
            self.state.light_enabled = self.light_enabled
            self.state.light_color = self.light_color
        except Exception as exc:
            log.warning("Failed to apply saved light state: %s", exc)

    async def disconnect(self) -> dict[str, Any]:
        self._stop_heartbeat()
        transport = self._transport
        self._transport = None
        if transport:
            await transport.close()
        self._clear_runtime_state()
        return self.snapshot()

    async def _send_raw(self, frame: bytes) -> None:
        async with self._cmd_lock:
            if not self._transport or not self._transport.is_connected:
                raise RuntimeError("PartyBox não conectada")
            await self._transport.write(frame)

    async def _ensure_connected(self) -> None:
        if not self.is_connected:
            await self.connect()

    async def refresh(self) -> dict[str, Any]:
        """Request fresh device info, player info, and light info."""
        await self._ensure_connected()
        await self._send_raw(cmd_req_dev_info())
        await asyncio.sleep(0.25)
        await self._send_raw(cmd_req_player_info())
        await asyncio.sleep(0.35)
        await self._send_raw(cmd_req_light_info())
        await asyncio.sleep(0.25)
        # Freshly powered-on speakers may still be booting audio DSP; re-query player info if volume is missing
        if self.is_connected and self.state.volume is None:
            await asyncio.sleep(0.5)
            await self._send_raw(cmd_req_player_info())
            await asyncio.sleep(0.4)
        return self.snapshot()

    async def power_on(self) -> dict[str, Any]:
        """Wake speaker from standby via BLE connection + power-on command (AA 03 01 05)."""
        self._user_powered_off = False
        await self.connect(scan_timeout=7.0, allow_standby=True)
        await self._send_raw(cmd_power_on())
        await asyncio.sleep(1.0)
        await self.refresh()
        self.start_keep_awake()
        await self._apply_startup_volume()
        await self._apply_saved_light()
        return self.snapshot()

    async def power_off(self) -> dict[str, Any]:
        """Put speaker to sleep / power off (AA 03 01 04) and close connection cleanly."""
        await self._ensure_connected()
        self._user_powered_off = True
        await self._send_raw(cmd_power_off())
        await asyncio.sleep(0.3)
        await self.disconnect()
        return self.snapshot()

    async def set_volume(self, level: int | None = None, percent: int | None = None) -> dict[str, Any]:
        await self._ensure_connected()
        if level is None:
            if percent is None:
                raise ValueError("Provide level (0-32) or percent (0-100)")
            level = round((max(0, min(100, percent)) / 100.0) * VOLUME_MAX)
        level = max(0, min(VOLUME_MAX, int(level)))
        await self._send_raw(cmd_set_volume(level))
        self.state.volume = level
        await asyncio.sleep(0.15)
        return self.snapshot()

    async def set_mute(self, muted: bool | None = None) -> dict[str, Any]:
        await self._ensure_connected()
        target = (not self.state.mute) if muted is None else bool(muted)
        await self._send_raw(cmd_set_mute(target))
        self.state.mute = target
        await asyncio.sleep(0.15)
        return self.snapshot()

    async def media(self, action: str) -> dict[str, Any]:
        await self._ensure_connected()
        act = action.lower()
        if act == "toggle":
            act = "pause" if self.state.playback_status == "playing" else "play"
        await self._send_raw(cmd_media_action(act))
        if act == "play":
            self.state.playback_status = "playing"
        elif act == "pause":
            self.state.playback_status = "paused"
        await asyncio.sleep(0.2)
        return self.snapshot()

    async def set_light(self, enabled: bool | None = None, color: str | None = None) -> dict[str, Any]:
        """Turn PartyBox lights off or set a static RGB color, persisted across reconnects."""
        if color is not None:
            self.light_color = normalize_hex_color(color)
            self.state.light_color = self.light_color
            if enabled is None:
                enabled = True
        if enabled is not None:
            self.light_enabled = bool(enabled)
            self.state.light_enabled = self.light_enabled
        self.light_pref_set = True
        self._save_config()

        if self.is_connected:
            await self._send_light_state(self.light_enabled, self.light_color)
        return self.snapshot()
