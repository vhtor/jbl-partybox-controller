"""Bluetooth transports for JBL PartyBox: BLE (Windows/Linux) + Classic ATT/L2CAP fallback (Linux)."""

from __future__ import annotations

import asyncio
import logging
import socket
import struct
import subprocess
import sys
import uuid
from typing import Callable

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice

from .protocol import PARTYBOX_ADV_UUIDS, RX_CHAR_UUID, SERVICE_UUID, TX_CHAR_UUID

log = logging.getLogger(__name__)

# ATT opcodes for Classic Bluetooth L2CAP PSM 31 fallback (Linux)
ATT_PSM = 31
ATT_ERROR_RSP = 0x01
ATT_MTU_REQ = 0x02
ATT_MTU_RSP = 0x03
ATT_READ_BY_TYPE_REQ = 0x08
ATT_READ_BY_TYPE_RSP = 0x09
ATT_WRITE_REQ = 0x12
ATT_WRITE_RSP = 0x13
ATT_WRITE_CMD = 0x52
ATT_NOTIFY = 0x1B
ATT_INDICATE = 0x1D
ATT_CONFIRM = 0x1E
ATT_UUID_CHAR_DECL = 0x2803
ATT_RESPONSE_OPCODES = {0x01, 0x03, 0x05, 0x07, 0x09, 0x0B, 0x0D, 0x0F, 0x11, 0x13, 0x17, 0x19, 0x21}


def _uuid_from_le(raw: bytes) -> str:
    if len(raw) == 2:
        return f"0000{struct.unpack('<H', raw)[0]:04x}-0000-1000-8000-00805f9b34fb"
    return str(uuid.UUID(bytes=bytes(reversed(raw))))


def find_paired_partybox_mac_linux() -> str | None:
    """Ask bluetoothctl for a paired PartyBox Classic MAC on Linux."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        out = subprocess.check_output(
            ["bluetoothctl", "devices"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        return None
    for line in out.splitlines():
        if "partybox" in line.lower():
            parts = line.split()
            if len(parts) >= 2 and ":" in parts[1]:
                return parts[1].upper()
    return None


async def discover_partybox_ble_candidates(
    target_address: str | None = None,
    name_filter: str = "partybox",
    timeout: float = 6.0,
) -> list[BLEDevice]:
    """Scan BLE and stop immediately once the primary PartyBox (fddf) advertisement is seen."""
    target_upper = target_address.upper() if target_address else None
    name_lower = name_filter.lower()
    seen: dict[str, tuple[int, int, BLEDevice]] = {}
    found_primary = asyncio.Event()

    def _on_detect(dev: BLEDevice, adv) -> None:
        adv_uuids = {u.lower() for u in (adv.service_uuids or [])} | {
            u.lower() for u in (adv.service_data or {}).keys()
        }
        dev_name = (dev.name or adv.local_name or "").lower()
        has_pb_uuid = bool(adv_uuids & PARTYBOX_ADV_UUIDS)
        has_name = name_lower in dev_name
        exact_addr = bool(target_upper and dev.address.upper() == target_upper)

        if not (has_pb_uuid or has_name or exact_addr):
            return

        score = 0
        if has_pb_uuid:
            score += 100
        if has_name:
            score += 20
        if exact_addr:
            score += 10
        rssi = adv.rssi if adv.rssi is not None else -127
        key = dev.address.upper()
        prev = seen.get(key)
        if prev is None or (score, rssi) > (prev[0], prev[1]):
            seen[key] = (score, rssi, dev)
        if has_pb_uuid:
            found_primary.set()

    async with BleakScanner(detection_callback=_on_detect):
        try:
            await asyncio.wait_for(found_primary.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    if not seen:
        return []

    candidates = sorted(seen.values(), key=lambda item: (item[0], item[1]), reverse=True)
    log.info(
        "Found %d BLE candidate(s) (early_hit=%s); top=%s (%s) score=%d",
        len(candidates),
        found_primary.is_set(),
        candidates[0][2].address,
        candidates[0][2].name,
        candidates[0][0],
    )
    return [item[2] for item in candidates]


async def discover_partybox_ble(
    target_address: str | None = None,
    name_filter: str = "partybox",
    timeout: float = 6.0,
) -> BLEDevice | None:
    """Scan BLE and pick the best PartyBox GATT endpoint (preferring fddf service data)."""
    candidates = await discover_partybox_ble_candidates(
        target_address=target_address,
        name_filter=name_filter,
        timeout=timeout,
    )
    return candidates[0] if candidates else None


class BleTransport:
    """Cross-platform BLE GATT transport using bleak (Windows & Linux)."""

    name = "ble"

    def __init__(
        self,
        on_data: Callable[[bytes], None],
        on_disconnect: Callable[[], None],
    ) -> None:
        self._on_data = on_data
        self._on_disconnect = on_disconnect
        self._client: BleakClient | None = None
        self._tx_char = None
        self._write_response = True
        self.address: str | None = None

    @property
    def is_connected(self) -> bool:
        return bool(self._client and self._client.is_connected)

    async def connect(self, device: BLEDevice | str, timeout: float = 15.0) -> None:
        kwargs = {"timeout": timeout, "disconnected_callback": self._handle_disconnect}
        if sys.platform == "win32":
            kwargs["services"] = [SERVICE_UUID]
        client = BleakClient(device, **kwargs)
        await client.connect()
        try:
            svc = client.services.get_service(SERVICE_UUID)
            if svc is None:
                raise RuntimeError("PartyBox GATT service not found on BLE device")
            rx = svc.get_characteristic(RX_CHAR_UUID)
            tx = svc.get_characteristic(TX_CHAR_UUID)
            if tx is None:
                raise RuntimeError("PartyBox TX characteristic not found")
            notify_char = rx if rx and ({"notify", "indicate"} & set(rx.properties)) else tx
            await client.start_notify(notify_char, self._handle_notify)
            self._client = client
            self._tx_char = tx
            self._write_response = "write" in tx.properties
            self.address = device.address if isinstance(device, BLEDevice) else str(device)
        except Exception:
            try:
                await client.disconnect()
            except Exception:
                pass
            raise

    def _handle_notify(self, _sender, data: bytearray) -> None:
        self._on_data(bytes(data))

    def _handle_disconnect(self, _client) -> None:
        self._client = None
        self._tx_char = None
        self._on_disconnect()

    async def write(self, data: bytes) -> None:
        if not self._client or not self._tx_char:
            raise RuntimeError("BLE transport not connected")
        await self._client.write_gatt_char(self._tx_char, data, response=self._write_response)

    async def close(self) -> None:
        client = self._client
        self._client = None
        self._tx_char = None
        if client and client.is_connected:
            try:
                await client.disconnect()
            except Exception:
                pass


class ClassicAttTransport:
    """Linux fallback: GATT/ATT over Classic Bluetooth L2CAP PSM 31 (works while A2DP audio is active)."""

    name = "classic_att"

    def __init__(
        self,
        on_data: Callable[[bytes], None],
        on_disconnect: Callable[[], None],
    ) -> None:
        self._on_data = on_data
        self._on_disconnect = on_disconnect
        self._sock: socket.socket | None = None
        self._reader: asyncio.Task | None = None
        self._pending: asyncio.Future | None = None
        self._req_lock = asyncio.Lock()
        self._tx_handle: int | None = None
        self._tx_write_cmd = False
        self.address: str | None = None

    @property
    def is_connected(self) -> bool:
        return self._sock is not None and self._tx_handle is not None

    async def connect(self, mac_address: str, timeout: float = 12.0) -> None:
        if not sys.platform.startswith("linux"):
            raise RuntimeError("Classic ATT/L2CAP fallback is only supported on Linux")
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        sock.setblocking(False)
        try:
            await asyncio.wait_for(loop.sock_connect(sock, (mac_address, ATT_PSM)), timeout=timeout)
        except Exception:
            sock.close()
            raise

        self._sock = sock
        self.address = mac_address
        self._reader = asyncio.create_task(self._read_loop())
        try:
            chars = await self._discover_chars()
            tx = chars.get(TX_CHAR_UUID)
            if tx is None:
                raise RuntimeError("PartyBox TX characteristic not found over Classic ATT")
            props, value_handle = tx
            self._tx_handle = value_handle
            self._tx_write_cmd = bool(props & 0x04) and not bool(props & 0x08)
        except Exception:
            await self.close()
            raise

    async def _discover_chars(self) -> dict[str, tuple[int, int]]:
        found: dict[str, tuple[int, int]] = {}
        start = 1
        while start <= 0xFFFF:
            pdu = struct.pack("<BHHH", ATT_READ_BY_TYPE_REQ, start, 0xFFFF, ATT_UUID_CHAR_DECL)
            rsp = await self._request(pdu, ATT_READ_BY_TYPE_RSP)
            if rsp is None:
                break
            item_len = rsp[1]
            data = rsp[2:]
            last = start
            for i in range(0, len(data) - item_len + 1, item_len):
                item = data[i : i + item_len]
                decl, props, val_handle = struct.unpack("<HBH", item[:5])
                found[_uuid_from_le(item[5:])] = (props, val_handle)
                last = decl
            if last == 0xFFFF or last < start:
                break
            start = last + 1
        return found

    async def _request(self, pdu: bytes, expect_opcode: int, timeout: float = 5.0) -> bytes | None:
        loop = asyncio.get_running_loop()
        async with self._req_lock:
            if not self._sock:
                raise RuntimeError("ATT socket closed")
            self._pending = loop.create_future()
            await loop.sock_sendall(self._sock, pdu)
            rsp = await asyncio.wait_for(self._pending, timeout=timeout)
            self._pending = None
        if not rsp or rsp[0] == ATT_ERROR_RSP:
            return None
        if rsp[0] != expect_opcode:
            return None
        return rsp

    async def _read_loop(self) -> None:
        loop = asyncio.get_running_loop()
        try:
            while self._sock is not None:
                data = await loop.sock_recv(self._sock, 1024)
                if not data:
                    break
                opcode = data[0]
                if opcode in (ATT_NOTIFY, ATT_INDICATE) and len(data) >= 3:
                    if opcode == ATT_INDICATE and self._sock:
                        await loop.sock_sendall(self._sock, bytes([ATT_CONFIRM]))
                    self._on_data(data[3:])
                elif opcode in ATT_RESPONSE_OPCODES:
                    if self._pending and not self._pending.done():
                        self._pending.set_result(data)
                elif opcode == ATT_MTU_REQ and self._sock:
                    await loop.sock_sendall(self._sock, struct.pack("<BH", ATT_MTU_RSP, 512))
                elif opcode not in (ATT_CONFIRM, ATT_WRITE_CMD, 0xD2) and self._sock:
                    await loop.sock_sendall(self._sock, struct.pack("<BBHB", ATT_ERROR_RSP, opcode, 0, 0x06))
        except asyncio.CancelledError:
            return
        except Exception as exc:
            log.debug("Classic ATT read loop ended: %s", exc)
        finally:
            if self._pending and not self._pending.done():
                self._pending.set_exception(RuntimeError("ATT link closed"))
            sock = self._sock
            self._sock = None
            self._tx_handle = None
            if sock:
                try:
                    sock.close()
                except Exception:
                    pass
            self._on_disconnect()

    async def write(self, data: bytes) -> None:
        if not self._sock or self._tx_handle is None:
            raise RuntimeError("Classic ATT transport not connected")
        loop = asyncio.get_running_loop()
        if self._tx_write_cmd:
            pdu = struct.pack("<BH", ATT_WRITE_CMD, self._tx_handle) + data
            await loop.sock_sendall(self._sock, pdu)
        else:
            pdu = struct.pack("<BH", ATT_WRITE_REQ, self._tx_handle) + data
            await self._request(pdu, ATT_WRITE_RSP)

    async def close(self) -> None:
        reader = self._reader
        self._reader = None
        if reader and not reader.done():
            reader.cancel()
        sock = self._sock
        self._sock = None
        self._tx_handle = None
        if sock:
            try:
                sock.close()
            except Exception:
                pass
