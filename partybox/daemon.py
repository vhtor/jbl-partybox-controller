"""Local HTTP daemon for JBL PartyBox controller (used by GNOME Extension, Windows Tray, and CLI)."""

from __future__ import annotations

import argparse
import asyncio
import logging

from aiohttp import web

from .client import PartyBoxClient

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 47320

log = logging.getLogger(__name__)


def create_app(client: PartyBoxClient) -> web.Application:
    app = web.Application()

    def _ok(data: dict) -> web.Response:
        return web.json_response({"ok": True, "state": data})

    def _err(exc: Exception, status: int = 500) -> web.Response:
        client.state.last_error = str(exc)
        return web.json_response(
            {"ok": False, "error": str(exc), "state": client.snapshot()},
            status=status,
        )

    async def handle_status(_request: web.Request) -> web.Response:
        return _ok(client.snapshot())

    async def handle_settings(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            return _ok(
                client.update_settings(
                    startup_volume_enabled=body.get("startup_volume_enabled"),
                    startup_volume_percent=body.get("startup_volume_percent"),
                    keep_awake=body.get("keep_awake"),
                    wake_on_media=body.get("wake_on_media"),
                )
            )
        except (ValueError, TypeError) as exc:
            return _err(exc, status=400)

    async def handle_connect(_request: web.Request) -> web.Response:
        try:
            return _ok(await client.connect())
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_disconnect(_request: web.Request) -> web.Response:
        try:
            return _ok(await client.disconnect())
        except Exception as exc:
            return _err(exc)

    async def handle_refresh(_request: web.Request) -> web.Response:
        try:
            return _ok(await client.refresh())
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_power_on(_request: web.Request) -> web.Response:
        try:
            return _ok(await client.power_on())
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_power_off(_request: web.Request) -> web.Response:
        try:
            return _ok(await client.power_off())
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_volume(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            level = body.get("level")
            percent = body.get("percent")
            return _ok(await client.set_volume(level=level, percent=percent))
        except ValueError as exc:
            return _err(exc, status=400)
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_mute(request: web.Request) -> web.Response:
        try:
            muted = None
            if request.can_read_body:
                text = await request.text()
                if text.strip():
                    body = await request.json()
                    muted = body.get("muted")
            return _ok(await client.set_mute(muted=muted))
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_media(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            action = body.get("action", "toggle")
            return _ok(await client.media(action))
        except ValueError as exc:
            return _err(exc, status=400)
        except Exception as exc:
            return _err(exc, status=503)

    async def handle_light(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            enabled = body.get("enabled")
            color = body.get("color")
            return _ok(await client.set_light(enabled=enabled, color=color))
        except (ValueError, TypeError) as exc:
            return _err(exc, status=400)
        except Exception as exc:
            return _err(exc, status=503)

    app.add_routes(
        [
            web.get("/status", handle_status),
            web.post("/settings", handle_settings),
            web.post("/connect", handle_connect),
            web.post("/disconnect", handle_disconnect),
            web.post("/refresh", handle_refresh),
            web.post("/power/on", handle_power_on),
            web.post("/power/off", handle_power_off),
            web.post("/volume", handle_volume),
            web.post("/mute", handle_mute),
            web.post("/media", handle_media),
            web.post("/light", handle_light),
        ]
    )

    async def on_startup(_app: web.Application) -> None:
        if client.keep_awake:
            client.start_keep_awake()
        if client.wake_on_media:
            client.start_wake_on_media()

        async def initial_connect() -> None:
            try:
                await client.connect(scan_timeout=5.0)
                log.info("Connected to %s on startup", client.state.speaker_name)
            except Exception as exc:
                log.info("Startup connect skipped/failed (speaker may be off): %s", exc)

        asyncio.create_task(initial_connect())

    async def on_cleanup(_app: web.Application) -> None:
        client.stop_keep_awake()
        client.stop_wake_on_media()
        await client.disconnect()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="JBL PartyBox local controller daemon")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--mac", default=None, help="Classic Bluetooth MAC address (optional)")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    client = PartyBoxClient(mac_address=args.mac)
    app = create_app(client)
    web.run_app(app, host=args.host, port=args.port, print=lambda msg: log.info(msg))


if __name__ == "__main__":
    main()
