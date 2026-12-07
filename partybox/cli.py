"""CLI client for JBL PartyBox controller (talks to local daemon or directly via BLE)."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.error
import urllib.request

from .client import PartyBoxClient
from .daemon import DEFAULT_HOST, DEFAULT_PORT


def _http_call(method: str, path: str, payload: dict | None = None, port: int = DEFAULT_PORT) -> dict | None:
    url = f"http://{DEFAULT_HOST}:{port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data is not None else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "error": str(exc)}
    except Exception:
        return None


async def _direct_run(args: argparse.Namespace) -> dict:
    client = PartyBoxClient(mac_address=args.mac)
    try:
        if args.command == "status":
            await client.connect()
            return {"ok": True, "state": client.state.to_dict()}
        if args.command == "on":
            return {"ok": True, "state": await client.power_on()}
        if args.command == "off":
            return {"ok": True, "state": await client.power_off()}
        if args.command == "volume":
            return {"ok": True, "state": await client.set_volume(level=args.level)}
        if args.command == "mute":
            val = None if args.state == "toggle" else (args.state == "on")
            return {"ok": True, "state": await client.set_mute(val)}
        if args.command == "media":
            return {"ok": True, "state": await client.media(args.action)}
        raise ValueError(f"Unknown command: {args.command}")
    finally:
        await client.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description="Control your JBL PartyBox Stage 320 from the terminal")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--mac", default=None)
    parser.add_argument("--direct", action="store_true", help="Skip daemon and connect directly via BLE")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="Show speaker status, battery, and volume")
    sub.add_parser("on", help="Wake / power on speaker from standby")
    sub.add_parser("off", help="Power off speaker")
    vol_p = sub.add_parser("volume", help="Set volume (0-32)")
    vol_p.add_argument("level", type=int)
    mute_p = sub.add_parser("mute", help="Set or toggle mute")
    mute_p.add_argument("state", choices=["on", "off", "toggle"], nargs="?", default="toggle")
    media_p = sub.add_parser("media", help="Media control")
    media_p.add_argument("action", choices=["play", "pause", "toggle", "prev", "next"])
    sv_p = sub.add_parser("startup-volume", help="Configure startup volume applied on connect")
    sv_p.add_argument("enabled", choices=["on", "off"])
    sv_p.add_argument("percent", type=int, nargs="?", default=None)
    ka_p = sub.add_parser("keep-awake", help="Prevent speaker 20-minute auto-standby")
    ka_p.add_argument("enabled", choices=["on", "off"])

    args = parser.parse_args()

    result = None
    if not args.direct:
        if args.command == "status":
            result = _http_call("GET", "/status", port=args.port)
        elif args.command == "on":
            result = _http_call("POST", "/power/on", port=args.port)
        elif args.command == "off":
            result = _http_call("POST", "/power/off", port=args.port)
        elif args.command == "volume":
            result = _http_call("POST", "/volume", {"level": args.level}, port=args.port)
        elif args.command == "mute":
            payload = {} if args.state == "toggle" else {"muted": args.state == "on"}
            result = _http_call("POST", "/mute", payload, port=args.port)
        elif args.command == "media":
            result = _http_call("POST", "/media", {"action": args.action}, port=args.port)
        elif args.command == "startup-volume":
            payload = {"startup_volume_enabled": args.enabled == "on"}
            if args.percent is not None:
                payload["startup_volume_percent"] = args.percent
            result = _http_call("POST", "/settings", payload, port=args.port)
        elif args.command == "keep-awake":
            result = _http_call("POST", "/settings", {"keep_awake": args.enabled == "on"}, port=args.port)

    if result is None:
        result = asyncio.run(_direct_run(args))

    print(json.dumps(result, indent=2, ensure_ascii=False))
    if not result.get("ok"):
        sys.exit(1)


if __name__ == "__main__":
    main()
