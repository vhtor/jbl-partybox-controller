"""JBL PartyBox binary frame protocol (AA <cmd> <len> <payload>)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# GATT UUIDs used by JBL PartyBox speakers (including Stage 320)
SERVICE_UUID = "65786365-6c70-6f69-6e74-2e636f6d0000"
RX_CHAR_UUID = "65786365-6c70-6f69-6e74-2e636f6d0001"  # Speaker -> Host (notify)
TX_CHAR_UUID = "65786365-6c70-6f69-6e74-2e636f6d0002"  # Host -> Speaker (write)

# Advertising service UUIDs / service data keys identifying PartyBox control endpoint
PARTYBOX_ADV_UUIDS = {
    "0000fddf-0000-1000-8000-00805f9b34fb",
    "0000dffd-0000-1000-8000-00805f9b34fb",
    "0000fc69-0000-1000-8000-00805f9b34fb",
}

VOLUME_MAX = 32

# Opcodes
CMD_ACK = 0x00
CMD_DEVICE_ACTION = 0x03
CMD_REQ_DEV_INFO = 0x11
CMD_RESP_DEV_INFO = 0x12
CMD_SET_DEV_INFO = 0x13
CMD_REQ_LIGHT_INFO = 0x31
CMD_RESP_LIGHT_INFO = 0x32
CMD_SET_LIGHT_INFO = 0x33
CMD_REQ_PLAYER_INFO = 0x41
CMD_RESP_PLAYER_INFO = 0x42
CMD_SET_PLAYER_INFO = 0x43
CMD_HEARTBEAT = 0xEA
CMD_HEARTBEAT_INTERVAL = 0xEB

AUDIO_SOURCES = {
    0: "none",
    1: "bluetooth",
    2: "aux",
    3: "usb",
    4: "optical",
    7: "usb_audio",
}

PLAYBACK_STATES = {
    0: "stopped",
    1: "paused",
    2: "playing",
}


def build_frame(cmd: int, payload: bytes | list[int] = b"") -> bytes:
    """Build a single AA <cmd> <len> <payload> frame."""
    data = bytes(payload)
    return bytes([0xAA, cmd & 0xFF, len(data) & 0xFF]) + data


def cmd_heartbeat() -> bytes:
    return build_frame(CMD_HEARTBEAT)


def cmd_req_dev_info() -> bytes:
    return build_frame(CMD_REQ_DEV_INFO)


def cmd_req_player_info() -> bytes:
    return build_frame(CMD_REQ_PLAYER_INFO)


def cmd_req_light_info() -> bytes:
    return build_frame(CMD_REQ_LIGHT_INFO)


def cmd_set_light_switch(enabled: bool, dev_idx: int = 0) -> bytes:
    return build_frame(CMD_SET_LIGHT_INFO, [dev_idx, 0x99, 0x01, 0x01 if enabled else 0x00])


def cmd_set_light_pattern(pattern: int, dev_idx: int = 0) -> bytes:
    return build_frame(CMD_SET_LIGHT_INFO, [dev_idx, 0x31, 0x01, int(pattern) & 0xFF])


def cmd_set_light_color(r: int, g: int, b: int, static: bool = True, dev_idx: int = 0) -> bytes:
    return build_frame(
        CMD_SET_LIGHT_INFO,
        [dev_idx, 0x36, 0x01, 0x01 if static else 0x00, 0x32, 0x03, r & 0xFF, g & 0xFF, b & 0xFF],
    )


def parse_hex_color(color: str) -> tuple[int, int, int]:
    """Parse '#rrggbb' or 'rrggbb' into an (r, g, b) tuple."""
    s = str(color).strip().lstrip("#")
    if len(s) != 6:
        raise ValueError(f"Invalid hex color: {color!r}")
    r = int(s[0:2], 16)
    g = int(s[2:4], 16)
    b = int(s[4:6], 16)
    return (r, g, b)


def normalize_hex_color(color: str) -> str:
    r, g, b = parse_hex_color(color)
    return f"#{r:02x}{g:02x}{b:02x}"


def cmd_power_on() -> bytes:
    return build_frame(CMD_DEVICE_ACTION, [0x05])


def cmd_power_off() -> bytes:
    return build_frame(CMD_DEVICE_ACTION, [0x04])


def cmd_set_volume(level: int, dev_idx: int = 0) -> bytes:
    clamped = max(0, min(VOLUME_MAX, int(level)))
    return build_frame(CMD_SET_PLAYER_INFO, [dev_idx, 0x42, 0x01, clamped])


def cmd_set_mute(muted: bool, dev_idx: int = 0) -> bytes:
    return build_frame(CMD_SET_PLAYER_INFO, [dev_idx, 0x43, 0x01, 0x01 if muted else 0x00])


def cmd_media_action(action: str, dev_idx: int = 0) -> bytes:
    mapping = {
        "pause": 0x01,
        "play": 0x02,
        "prev": 0x03,
        "previous": 0x03,
        "next": 0x04,
    }
    code = mapping.get(action.lower())
    if code is None:
        raise ValueError(f"Unsupported media action: {action}")
    return build_frame(CMD_SET_PLAYER_INFO, [dev_idx, 0x41, 0x01, code])


def parse_frames(raw: bytes | bytearray) -> list[tuple[int, bytes]]:
    """Split concatenated AA <cmd> <len> <payload> frames from a notification buffer."""
    frames: list[tuple[int, bytes]] = []
    buf = bytes(raw)
    i = 0
    n = len(buf)
    while i + 3 <= n:
        if buf[i] != 0xAA:
            i += 1
            continue
        cmd = buf[i + 1]
        length = buf[i + 2]
        end = i + 3 + length
        if end > n:
            break
        frames.append((cmd, buf[i + 3 : end]))
        i = end
    return frames


def _parse_tlv(payload: bytes, start_offset: int = 1) -> dict[int, bytes]:
    items: dict[int, bytes] = {}
    i = start_offset
    n = len(payload)
    while i + 2 <= n:
        token = payload[i]
        length = payload[i + 1]
        end = i + 2 + length
        if end > n:
            break
        items[token] = payload[i + 2 : end]
        i = end
    return items


@dataclass
class SpeakerState:
    connected: bool = False
    transport: str = "none"
    speaker_name: str = "JBL PartyBox Stage 320"
    mac: str | None = None
    ble_address: str | None = None
    product_id: str | None = None
    firmware: str | None = None
    serial: str | None = None
    battery: int | None = None
    charging: bool | None = None
    audio_source: str = "none"
    volume: int | None = None
    volume_max: int = VOLUME_MAX
    mute: bool = False
    playback_status: str = "stopped"
    song: str = ""
    artist: str = ""
    light_enabled: bool = True
    light_color: str = "#ff5500"
    light_pattern: int | None = None
    last_error: str | None = None
    last_error_code: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def apply_frame(self, cmd: int, payload: bytes) -> dict[str, Any]:
        """Update state from an incoming protocol frame and return parsed summary."""
        if cmd == CMD_ACK and len(payload) >= 2:
            return {"type": "ack", "cmd": payload[0], "status": payload[1]}

        if cmd == CMD_RESP_DEV_INFO and len(payload) >= 1:
            tlv = _parse_tlv(payload, start_offset=1)
            parsed: dict[str, Any] = {"type": "dev_info"}
            if 0x31 in tlv:
                self.product_id = tlv[0x31].hex().upper()
                parsed["product_id"] = self.product_id
            if 0x33 in tlv and len(tlv[0x33]) >= 1:
                raw_bat = tlv[0x33][0]
                if raw_bat == 0xF0:
                    self.battery = None
                    self.charging = True
                else:
                    self.charging = bool(raw_bat & 0x80)
                    self.battery = min(100, raw_bat & 0x7F)
                parsed["battery"] = self.battery
                parsed["charging"] = self.charging
            if 0x36 in tlv and len(tlv[0x36]) >= 1:
                self.audio_source = AUDIO_SOURCES.get(tlv[0x36][0], f"unknown({tlv[0x36][0]})")
                parsed["audio_source"] = self.audio_source
            if 0x37 in tlv and len(tlv[0x37]) == 6:
                self.mac = ":".join(f"{b:02X}" for b in tlv[0x37])
                parsed["mac"] = self.mac
            if 0x40 in tlv:
                self.serial = tlv[0x40].decode("utf-8", errors="replace").strip("\x00")
                parsed["serial"] = self.serial
            if 0x41 in tlv and len(tlv[0x41]) >= 3:
                self.firmware = ".".join(str(b) for b in tlv[0x41][:3])
                parsed["firmware"] = self.firmware
            if 0xC1 in tlv:
                name = tlv[0xC1].decode("utf-8", errors="replace").strip("\x00")
                if name:
                    self.speaker_name = name
                    parsed["speaker_name"] = name
            return parsed

        if cmd == CMD_RESP_LIGHT_INFO and len(payload) >= 1:
            tlv = _parse_tlv(payload, start_offset=1)
            parsed = {"type": "light_info"}
            if 0x31 in tlv and len(tlv[0x31]) >= 1:
                self.light_pattern = tlv[0x31][0]
                parsed["light_pattern"] = self.light_pattern
            if 0x99 in tlv and len(tlv[0x99]) >= 1:
                self.light_enabled = bool(tlv[0x99][0])
                parsed["light_enabled"] = self.light_enabled
            elif self.light_pattern is not None:
                self.light_enabled = self.light_pattern != 0
                parsed["light_enabled"] = self.light_enabled
            if 0x32 in tlv and len(tlv[0x32]) >= 3:
                r, g, b = tlv[0x32][:3]
                self.light_color = f"#{r:02x}{g:02x}{b:02x}"
                parsed["light_color"] = self.light_color
            return parsed

        if cmd == CMD_RESP_PLAYER_INFO and len(payload) >= 1:
            tlv = _parse_tlv(payload, start_offset=1)
            parsed = {"type": "player_info"}
            if 0x41 in tlv and len(tlv[0x41]) >= 1:
                self.playback_status = PLAYBACK_STATES.get(tlv[0x41][0], "stopped")
                parsed["playback_status"] = self.playback_status
            if 0x42 in tlv and len(tlv[0x42]) >= 1:
                self.volume = tlv[0x42][0]
                parsed["volume"] = self.volume
            if 0x43 in tlv and len(tlv[0x43]) >= 1:
                self.mute = bool(tlv[0x43][0])
                parsed["mute"] = self.mute
            if 0x44 in tlv:
                song = tlv[0x44].decode("utf-8", errors="replace").strip("\x00")
                self.song = "" if song.lower() == "not playing" else song
                parsed["song"] = self.song
            if 0x45 in tlv:
                artist = tlv[0x45].decode("utf-8", errors="replace").strip("\x00")
                self.artist = "" if artist.lower() == "not playing" else artist
                parsed["artist"] = self.artist
            return parsed

        return {"type": f"cmd_{cmd:02x}", "raw": payload.hex(" ")}

    def to_dict(self) -> dict[str, Any]:
        vol_pct = None
        if self.volume is not None and self.volume_max > 0:
            vol_pct = round((self.volume / self.volume_max) * 100)
        return {
            "connected": self.connected,
            "transport": self.transport,
            "speaker_name": self.speaker_name,
            "mac": self.mac,
            "ble_address": self.ble_address,
            "product_id": self.product_id,
            "firmware": self.firmware,
            "serial": self.serial,
            "battery": self.battery,
            "charging": self.charging,
            "audio_source": self.audio_source,
            "volume": self.volume,
            "volume_max": self.volume_max,
            "volume_percent": vol_pct,
            "mute": self.mute,
            "playback_status": self.playback_status,
            "song": self.song,
            "artist": self.artist,
            "light_enabled": self.light_enabled,
            "light_color": self.light_color,
            "light_pattern": self.light_pattern,
            "last_error": self.last_error,
            "last_error_code": self.last_error_code,
        }
