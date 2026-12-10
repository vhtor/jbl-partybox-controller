"""Windows System Tray controller for JBL PartyBox Stage 320.

Borderless Windows 11-style dark flyout anchored cleanly above the taskbar.
Auto-dismisses when clicking outside or pressing Escape.
"""

from __future__ import annotations

import asyncio
import colorsys
import ctypes
import math
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import font as tkfont, messagebox
from typing import Any, Callable

# Ensure repo root and windows-tray folder are on sys.path when launched directly
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import customtkinter as ctk
import pystray
from PIL import Image, ImageDraw, ImageFont, ImageTk

from partybox.client import PartyBoxClient
from partybox.protocol import VOLUME_MAX
from updater import UpdateInfo, apply_update, check_for_update, relaunch_tray

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "JBLPartyBoxController"

# Color palette (Windows 11 Dark + JBL Orange accent)
BG_WINDOW = "#18181c"
BG_CARD = "#232329"
BG_BUTTON = "#2e2e36"
BG_BUTTON_HOVER = "#3a3a45"
BORDER_SUBTLE = "#32323c"
TEXT_PRIMARY = "#f4f4f6"
TEXT_SECONDARY = "#9ca3af"
ACCENT_JBL = "#ff5500"
ACCENT_JBL_HOVER = "#e04800"
GREEN_BTN = "#16a34a"
GREEN_HOVER = "#15803d"
GREEN_TEXT = "#34d399"
RED_BG = "#3a1d22"
RED_BORDER = "#7f1d1d"
RED_HOVER = "#7f1d1d"
RED_TEXT = "#fca5a5"
BG_DISABLED = "#222228"
TEXT_DISABLED = "#6b7280"


def _autostart_command() -> str:
    py = Path(sys.executable)
    pythonw = py.with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else py
    script = Path(__file__).resolve()
    return f'"{exe}" "{script}"'


def is_windows_autostart_enabled() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return bool(val)
    except OSError:
        return False


def set_windows_autostart(enabled: bool) -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, _autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def _get_windows_work_area() -> tuple[int, int, int, int] | None:
    """Return Windows desktop work area (left, top, right, bottom) excluding the taskbar."""
    if sys.platform != "win32":
        return None
    try:
        rect = wintypes.RECT()
        SPI_GETWORKAREA = 0x0030
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
            return (rect.left, rect.top, rect.right, rect.bottom)
    except Exception:
        pass
    return None


def _apply_win11_rounded_corners(widget: ctk.CTk) -> None:
    """Ask Windows 11 DWM for native rounded corners and drop shadow on the borderless flyout."""
    if sys.platform != "win32":
        return
    try:
        widget.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(widget.winfo_id()) or widget.winfo_id()
        DWMWA_WINDOW_CORNER_PREFERENCE = 33
        DWMWCP_ROUND = ctypes.c_int(2)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd,
            DWMWA_WINDOW_CORNER_PREFERENCE,
            ctypes.byref(DWMWCP_ROUND),
            ctypes.sizeof(DWMWCP_ROUND),
        )
    except Exception:
        pass


def _resolve_native_fonts(root: tk.Misc) -> tuple[str, str, str]:
    """Return (display_font, body_font, small_font) using the native Windows 11/10 system font."""
    try:
        available = set(tkfont.families(root))
    except Exception:
        available = set()

    try:
        tk_default = tkfont.nametofont("TkDefaultFont").actual().get("family") or "Segoe UI"
    except Exception:
        tk_default = "Segoe UI"

    def _pick(*candidates: str) -> str:
        for name in candidates:
            if name and name in available:
                return name
        return tk_default

    body = _pick("Segoe UI Variable Text", "Segoe UI Variable", tk_default, "Segoe UI")
    display = _pick("Segoe UI Variable Display", body)
    small = _pick("Segoe UI Variable Small", body)
    return display, body, small


def _make_tray_icon(connected: bool = False) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    bg = (255, 85, 0, 255) if connected else (105, 105, 115, 255)
    draw.rounded_rectangle((2, 6, size - 2, size - 6), radius=14, fill=bg)
    font = None
    for font_name in ("segoeuib.ttf", "arialbd.ttf"):
        try:
            font = ImageFont.truetype(font_name, 26)
            break
        except Exception:
            continue
    if font is None:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), "JBL", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), "JBL", fill=(255, 255, 255, 255), font=font)
    return img


def _make_media_icon(kind: str, display_size: int = 14) -> ctk.CTkImage:
    """Draw a crisp anti-aliased media control icon (supersampled for Windows HiDPI)."""
    canvas = 128
    img = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    fill = (244, 244, 246, 255)

    if kind == "prev":
        draw.rounded_rectangle((22, 24, 36, 104), radius=5, fill=fill)
        draw.polygon([(40, 64), (104, 24), (104, 104)], fill=fill)
    elif kind == "next":
        draw.polygon([(24, 24), (88, 64), (24, 104)], fill=fill)
        draw.rounded_rectangle((92, 24, 106, 104), radius=5, fill=fill)
    elif kind == "play":
        draw.polygon([(34, 22), (104, 64), (34, 106)], fill=fill)
    elif kind == "pause":
        draw.rounded_rectangle((30, 24, 52, 104), radius=6, fill=fill)
        draw.rounded_rectangle((76, 24, 98, 104), radius=6, fill=fill)

    resampling = getattr(Image, "Resampling", Image).LANCZOS
    hi_dpi_img = img.resize((48, 48), resampling)
    return ctk.CTkImage(light_image=hi_dpi_img, dark_image=hi_dpi_img, size=(display_size, display_size))


class ColorRingWidget(tk.Canvas):
    """Interactive 360-degree hue color ring for static RGB light selection."""

    def __init__(
        self,
        master: tk.Misc,
        size: int = 112,
        ring_width: int = 15,
        bg_color: str = BG_CARD,
        initial_color: str = "#ff5500",
        on_change: Callable[[str], None] | None = None,
    ) -> None:
        super().__init__(
            master,
            width=size,
            height=size,
            bg=bg_color,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._size = size
        self._ring_width = ring_width
        self._outer_r = (size / 2.0) - 6.0
        self._inner_r = self._outer_r - ring_width
        self._mid_r = (self._outer_r + self._inner_r) / 2.0
        self._on_change = on_change
        self._disabled = False
        self._hue = 0.0
        self._saturation = 1.0
        self._color = "#ff5500"

        self._ring_photo = self._render_ring_image(size, self._outer_r, self._inner_r)
        self.create_image(size / 2.0, size / 2.0, image=self._ring_photo)

        cx = cy = size / 2.0
        preview_r = max(14.0, self._inner_r - 9.0)
        self._preview_id = self.create_oval(
            cx - preview_r,
            cy - preview_r,
            cx + preview_r,
            cy + preview_r,
            fill=self._color,
            outline="#383844",
            width=2,
        )
        self._knob_id = self.create_oval(0, 0, 0, 0, fill="#ffffff", outline="#18181c", width=2)

        self.set_color(initial_color)
        self.bind("<Button-1>", self._handle_pointer)
        self.bind("<B1-Motion>", self._handle_pointer)

    @staticmethod
    def _render_ring_image(size: int, outer_r: float, inner_r: float) -> ImageTk.PhotoImage:
        scale = 2
        s = size * scale
        cx = cy = s / 2.0
        ro = outer_r * scale
        ri = inner_r * scale
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        px = img.load()
        for y in range(s):
            dy = y + 0.5 - cy
            for x in range(s):
                dx = x + 0.5 - cx
                dist = math.hypot(dx, dy)
                if dist < ri - 1.5 or dist > ro + 1.5:
                    continue
                alpha_outer = max(0.0, min(1.0, ro + 0.75 - dist))
                alpha_inner = max(0.0, min(1.0, dist - (ri - 0.75)))
                alpha = int(round(min(alpha_outer, alpha_inner) * 255))
                if alpha <= 0:
                    continue
                hue = (math.atan2(dy, dx) / (2.0 * math.pi)) % 1.0
                r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
                px[x, y] = (int(r * 255), int(g * 255), int(b * 255), alpha)
        resampling = getattr(Image, "Resampling", Image).LANCZOS
        downscaled = img.resize((size, size), resampling)
        return ImageTk.PhotoImage(downscaled)

    def _update_visuals(self) -> None:
        cx = cy = self._size / 2.0
        angle = self._hue * 2.0 * math.pi
        kx = cx + math.cos(angle) * self._mid_r
        ky = cy + math.sin(angle) * self._mid_r
        kr = 7.0
        self.coords(self._knob_id, kx - kr, ky - kr, kx + kr, ky + kr)
        self.itemconfigure(self._preview_id, fill=self._color if not self._disabled else "#3a3a45")
        self.itemconfigure(self._knob_id, fill="#ffffff" if not self._disabled else "#6b7280")

    def _compute_hex(self) -> str:
        r, g, b = colorsys.hsv_to_rgb(self._hue, self._saturation, 1.0)
        return f"#{int(round(r * 255)):02x}{int(round(g * 255)):02x}{int(round(b * 255)):02x}"

    @property
    def saturation(self) -> float:
        return self._saturation

    def set_saturation(self, sat: float, emit: bool = False) -> str:
        self._saturation = max(0.0, min(1.0, float(sat)))
        self._color = self._compute_hex()
        self._update_visuals()
        if emit and self._on_change:
            self._on_change(self._color)
        return self._color

    def set_color(self, hex_color: str) -> None:
        s = str(hex_color or "#ff5500").strip().lstrip("#")
        if len(s) != 6:
            return
        try:
            r = int(s[0:2], 16) / 255.0
            g = int(s[2:4], 16) / 255.0
            b = int(s[4:6], 16) / 255.0
        except ValueError:
            return
        h, sat, _val = colorsys.rgb_to_hsv(r, g, b)
        if sat > 0.01:
            self._hue = h
        self._saturation = sat
        self._color = f"#{s.lower()}"
        self._update_visuals()

    def set_disabled(self, disabled: bool) -> None:
        self._disabled = bool(disabled)
        self.configure(cursor="" if self._disabled else "hand2")
        self._update_visuals()

    def _handle_pointer(self, event: tk.Event) -> None:
        if self._disabled:
            return
        cx = cy = self._size / 2.0
        dx = event.x - cx
        dy = event.y - cy
        if math.hypot(dx, dy) < 6.0:
            return
        self._hue = (math.atan2(dy, dx) / (2.0 * math.pi)) % 1.0
        self._color = self._compute_hex()
        self._update_visuals()
        if self._on_change:
            self._on_change(self._color)


class AsyncRunner:
    """Runs the PartyBoxClient asyncio loop in a dedicated background thread."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.client = PartyBoxClient()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def submit(self, coro, on_done: Callable[[dict[str, Any] | None, Exception | None], None] | None = None) -> None:
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        if on_done:
            def _cb(f):
                try:
                    on_done(f.result(), None)
                except Exception as exc:
                    on_done(None, exc)

            fut.add_done_callback(_cb)

    def stop(self) -> None:
        try:
            fut = asyncio.run_coroutine_threadsafe(self.client.disconnect(), self.loop)
            fut.result(timeout=3)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)


class PartyBoxFlyout:
    """Modern borderless Windows 11 flyout anchored above the system tray."""

    def __init__(self, runner: AsyncRunner, on_state_change: Callable[[dict[str, Any]], None]) -> None:
        self.runner = runner
        self.on_state_change = on_state_change
        self._on_restart_requested: Callable[[], None] | None = None

        ctk.set_appearance_mode("dark")
        self.root = ctk.CTk(fg_color=BG_WINDOW)
        self.root.title("JBL PartyBox Controller")
        self.root.overrideredirect(True)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)

        self._updating_slider = False
        self._power_busy = False
        self._vol_after_id: str | None = None
        self._light_after_id: str | None = None
        self._focus_check_id: str | None = None
        self._visible = False
        self._modal_open = False
        self._opened_at = 0.0
        self._hidden_at = 0.0

        self.root.bind("<Escape>", lambda _e: self.hide())
        self.root.bind("<FocusOut>", self._on_focus_out)

        self._build_ui()
        self.root.withdraw()

        # Connect on startup with automatic retries (Windows login Bluetooth/A2DP may still be settling)
        self._startup_retry_delays = [1500, 6000, 12000]
        self.root.after(self._startup_retry_delays.pop(0), self._startup_connect_attempt)
        self.root.after(4000, self._poll_state)
        self.root.after(3000, lambda: self.check_updates_async(notify_up_to_date=False))

    def _build_ui(self) -> None:
        font_display, font_body, font_small = _resolve_native_fonts(self.root)

        # Outer frame with subtle 1px border (compact GNOME-like width with comfortable spacing)
        outer = ctk.CTkFrame(
            self.root,
            fg_color=BG_WINDOW,
            border_color=BORDER_SUBTLE,
            border_width=1,
            corner_radius=12,
            width=304,
        )
        outer.pack(fill="both", expand=True)

        pad = ctk.CTkFrame(outer, fg_color="transparent")
        pad.pack(fill="both", expand=True, padx=14, pady=12)

        # Header row: JBL badge + title/status + compact refresh icon button
        header = ctk.CTkFrame(pad, fg_color="transparent")
        header.pack(fill="x", pady=(0, 12))

        badge = ctk.CTkLabel(
            header,
            text="JBL",
            fg_color=ACCENT_JBL,
            text_color="#ffffff",
            corner_radius=6,
            width=34,
            height=24,
            font=ctk.CTkFont(family=font_display, size=11, weight="bold"),
        )
        badge.pack(side="left", padx=(0, 8))

        title_col = ctk.CTkFrame(header, fg_color="transparent")
        title_col.pack(side="left", fill="x", expand=True)

        self.title_lbl = ctk.CTkLabel(
            title_col,
            text="JBL PartyBox Stage 320",
            text_color=TEXT_PRIMARY,
            anchor="w",
            height=17,
            font=ctk.CTkFont(family=font_display, size=12, weight="bold"),
        )
        self.title_lbl.pack(fill="x")

        self.status_lbl = ctk.CTkLabel(
            title_col,
            text="Procurando caixa...",
            text_color=TEXT_SECONDARY,
            anchor="w",
            height=15,
            font=ctk.CTkFont(family=font_small, size=10),
        )
        self.status_lbl.pack(fill="x", pady=(1, 0))

        self.refresh_btn = ctk.CTkButton(
            header,
            text="↻",
            width=28,
            height=28,
            corner_radius=7,
            fg_color=BG_CARD,
            hover_color=BG_BUTTON_HOVER,
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=font_body, size=14),
            command=self._refresh_or_connect,
        )
        self.refresh_btn.pack(side="right")

        # Power row
        power_row = ctk.CTkFrame(pad, fg_color="transparent")
        power_row.pack(fill="x", pady=(0, 12))
        power_row.grid_columnconfigure((0, 1), weight=1, uniform="power")

        self.on_btn = ctk.CTkButton(
            power_row,
            text="Ligar",
            width=10,
            height=34,
            corner_radius=8,
            fg_color=GREEN_BTN,
            hover_color=GREEN_HOVER,
            text_color="#ffffff",
            font=ctk.CTkFont(family=font_body, size=11, weight="bold"),
            command=lambda: self._run_power_action("on"),
        )
        self.on_btn.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.off_btn = ctk.CTkButton(
            power_row,
            text="Desligar",
            width=10,
            height=34,
            corner_radius=8,
            fg_color=RED_BG,
            hover_color=RED_HOVER,
            border_color=RED_BORDER,
            border_width=1,
            text_color=RED_TEXT,
            font=ctk.CTkFont(family=font_body, size=11, weight="bold"),
            command=lambda: self._run_power_action("off"),
        )
        self.off_btn.grid(row=0, column=1, sticky="ew", padx=(5, 0))

        # Volume card
        vol_card = ctk.CTkFrame(pad, fg_color=BG_CARD, corner_radius=10)
        vol_card.pack(fill="x", pady=(0, 12))

        vol_inner = ctk.CTkFrame(vol_card, fg_color="transparent")
        vol_inner.pack(fill="x", padx=10, pady=9)

        self.mute_btn = ctk.CTkButton(
            vol_inner,
            text="Som",
            width=38,
            height=24,
            corner_radius=6,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_small, size=10, weight="bold"),
            command=lambda: self._run_action(self.runner.client.set_mute(None)),
        )
        self.mute_btn.pack(side="left")

        self.vol_slider = ctk.CTkSlider(
            vol_inner,
            from_=0,
            to=VOLUME_MAX,
            number_of_steps=VOLUME_MAX,
            width=96,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            button_hover_color="#e5e7eb",
            fg_color="#3a3a45",
            height=16,
            command=self._on_slider_move,
        )
        self.vol_slider.set(0)
        self.vol_slider.pack(side="left", fill="x", expand=True, padx=(8, 6))

        self.vol_minus_btn = ctk.CTkButton(
            vol_inner,
            text="-",
            width=22,
            height=22,
            corner_radius=6,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=12, weight="bold"),
            command=lambda: self._step_volume(-1),
        )
        self.vol_minus_btn.pack(side="left", padx=(0, 3))

        self.vol_plus_btn = ctk.CTkButton(
            vol_inner,
            text="+",
            width=22,
            height=22,
            corner_radius=6,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=12, weight="bold"),
            command=lambda: self._step_volume(1),
        )
        self.vol_plus_btn.pack(side="left", padx=(0, 5))

        self.vol_lbl = ctk.CTkLabel(
            vol_inner,
            text="--%",
            width=34,
            anchor="e",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11, weight="bold"),
        )
        self.vol_lbl.pack(side="right")

        # Media row (crisp supersampled icons)
        self._icon_prev = _make_media_icon("prev", display_size=14)
        self._icon_play = _make_media_icon("play", display_size=14)
        self._icon_pause = _make_media_icon("pause", display_size=14)
        self._icon_next = _make_media_icon("next", display_size=14)

        media_row = ctk.CTkFrame(pad, fg_color="transparent")
        media_row.pack(fill="x", pady=(0, 12))
        media_row.grid_columnconfigure((0, 1, 2), weight=1, uniform="media")

        self.prev_btn = ctk.CTkButton(
            media_row,
            text="",
            image=self._icon_prev,
            width=10,
            height=32,
            corner_radius=8,
            fg_color=BG_CARD,
            hover_color=BG_BUTTON_HOVER,
            command=lambda: self._run_action(self.runner.client.media("prev")),
        )
        self.prev_btn.grid(row=0, column=0, sticky="ew", padx=(0, 4))

        self.play_btn = ctk.CTkButton(
            media_row,
            text="",
            image=self._icon_play,
            width=10,
            height=32,
            corner_radius=8,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            command=lambda: self._run_action(self.runner.client.media("toggle")),
        )
        self.play_btn.grid(row=0, column=1, sticky="ew", padx=4)

        self.next_btn = ctk.CTkButton(
            media_row,
            text="",
            image=self._icon_next,
            width=10,
            height=32,
            corner_radius=8,
            fg_color=BG_CARD,
            hover_color=BG_BUTTON_HOVER,
            command=lambda: self._run_action(self.runner.client.media("next")),
        )
        self.next_btn.grid(row=0, column=2, sticky="ew", padx=(4, 0))

        # Lights card (switch + collapsible color ring)
        light_card = ctk.CTkFrame(pad, fg_color=BG_CARD, corner_radius=10)
        light_card.pack(fill="x", pady=(0, 12))

        light_inner = ctk.CTkFrame(light_card, fg_color="transparent")
        light_inner.pack(fill="x", padx=12, pady=9)

        light_header = ctk.CTkFrame(light_inner, fg_color="transparent")
        light_header.pack(fill="x")

        self.light_enabled_var = ctk.BooleanVar(value=self.runner.client.light_enabled)
        self.light_switch = ctk.CTkSwitch(
            light_header,
            text="Luzes",
            variable=self.light_enabled_var,
            switch_width=32,
            switch_height=16,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            fg_color="#3f3f4a",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11),
            command=self._on_light_toggle,
        )
        self.light_switch.pack(side="left", fill="x", expand=True)

        self.light_dot = ctk.CTkFrame(
            light_header,
            width=12,
            height=12,
            corner_radius=6,
            fg_color=self.runner.client.light_color if self.runner.client.light_enabled else "#4b5563",
        )
        self.light_dot.pack(side="right")

        self.color_ring_wrap = ctk.CTkFrame(light_inner, fg_color="transparent")
        self.color_ring = ColorRingWidget(
            self.color_ring_wrap,
            size=112,
            ring_width=15,
            bg_color=BG_CARD,
            initial_color=self.runner.client.light_color,
            on_change=self._on_light_color_change,
        )
        self.color_ring.pack()

        contrast_row = ctk.CTkFrame(self.color_ring_wrap, fg_color="transparent")
        contrast_row.pack(fill="x", pady=(8, 0))

        ctk.CTkLabel(
            contrast_row,
            text="Contraste",
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=font_small, size=10),
        ).pack(side="left", padx=(0, 8))

        init_sat_pct = round(self.color_ring.saturation * 100)
        self.light_contrast_slider = ctk.CTkSlider(
            contrast_row,
            from_=0,
            to=100,
            number_of_steps=100,
            width=120,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            button_hover_color="#e5e7eb",
            fg_color="#3a3a45",
            height=14,
            command=self._on_light_contrast_slider,
        )
        self.light_contrast_slider.set(init_sat_pct)
        self.light_contrast_slider.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.light_contrast_lbl = ctk.CTkLabel(
            contrast_row,
            text=f"{init_sat_pct}%",
            width=32,
            anchor="e",
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=font_small, size=10, weight="bold"),
        )
        self.light_contrast_lbl.pack(side="right")

        if self.runner.client.light_enabled:
            self.color_ring_wrap.pack(fill="x", pady=(8, 2))

        # Settings card with compact switches
        settings_card = ctk.CTkFrame(pad, fg_color=BG_CARD, corner_radius=10)
        settings_card.pack(fill="x")

        settings_inner = ctk.CTkFrame(settings_card, fg_color="transparent")
        settings_inner.pack(fill="x", padx=12, pady=10)

        self.keep_awake_var = ctk.BooleanVar(value=self.runner.client.keep_awake)
        self.keep_awake_switch = ctk.CTkSwitch(
            settings_inner,
            text="Manter ligada",
            variable=self.keep_awake_var,
            switch_width=32,
            switch_height=16,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            fg_color="#3f3f4a",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11),
            command=self._on_keep_awake_toggle,
        )
        self.keep_awake_switch.pack(fill="x", pady=(0, 8))

        self.wake_on_media_var = ctk.BooleanVar(value=self.runner.client.wake_on_media)
        self.wake_on_media_switch = ctk.CTkSwitch(
            settings_inner,
            text="Ligar caixa ao detectar mídia",
            variable=self.wake_on_media_var,
            switch_width=32,
            switch_height=16,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            fg_color="#3f3f4a",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11),
            command=self._on_wake_on_media_toggle,
        )
        self.wake_on_media_switch.pack(fill="x", pady=(0, 8))

        self.autostart_var = ctk.BooleanVar(value=is_windows_autostart_enabled())
        self.autostart_switch = ctk.CTkSwitch(
            settings_inner,
            text="Iniciar com o Windows",
            variable=self.autostart_var,
            switch_width=32,
            switch_height=16,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            fg_color="#3f3f4a",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11),
            command=self._on_autostart_toggle,
        )
        self.autostart_switch.pack(fill="x", pady=(0, 8))

        self.sv_enabled_var = ctk.BooleanVar(value=self.runner.client.startup_volume_enabled)
        self.sv_enabled_switch = ctk.CTkSwitch(
            settings_inner,
            text="Volume inicial ao conectar",
            variable=self.sv_enabled_var,
            switch_width=32,
            switch_height=16,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            fg_color="#3f3f4a",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11),
            command=self._on_startup_vol_change,
        )
        self.sv_enabled_switch.pack(fill="x", pady=(0, 8))

        sv_row = ctk.CTkFrame(settings_inner, fg_color="transparent")
        sv_row.pack(fill="x")

        init_sv_level = round((self.runner.client.startup_volume_percent / 100.0) * VOLUME_MAX)
        init_sv_pct = round((init_sv_level / VOLUME_MAX) * 100)

        self.sv_slider = ctk.CTkSlider(
            sv_row,
            from_=0,
            to=VOLUME_MAX,
            number_of_steps=VOLUME_MAX,
            width=120,
            progress_color=ACCENT_JBL,
            button_color="#ffffff",
            button_hover_color="#e5e7eb",
            fg_color="#3a3a45",
            height=14,
            command=self._on_startup_vol_slider,
        )
        self.sv_slider.set(init_sv_level)
        self.sv_slider.pack(side="left", fill="x", expand=True, padx=(0, 6))

        self.sv_minus_btn = ctk.CTkButton(
            sv_row,
            text="-",
            width=20,
            height=20,
            corner_radius=5,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11, weight="bold"),
            command=lambda: self._step_startup_volume(-1),
        )
        self.sv_minus_btn.pack(side="left", padx=(0, 3))

        self.sv_plus_btn = ctk.CTkButton(
            sv_row,
            text="+",
            width=20,
            height=20,
            corner_radius=5,
            fg_color=BG_BUTTON,
            hover_color=BG_BUTTON_HOVER,
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family=font_body, size=11, weight="bold"),
            command=lambda: self._step_startup_volume(1),
        )
        self.sv_plus_btn.pack(side="left", padx=(0, 5))

        self.sv_lbl = ctk.CTkLabel(
            sv_row,
            text=f"{init_sv_pct}%",
            width=34,
            anchor="e",
            text_color=TEXT_SECONDARY,
            font=ctk.CTkFont(family=font_small, size=10, weight="bold"),
        )
        self.sv_lbl.pack(side="right")

        # Error line (collapsed when empty)
        self.error_lbl = ctk.CTkLabel(
            pad,
            text="",
            text_color="#f87171",
            anchor="w",
            justify="left",
            wraplength=260,
            height=1,
            font=ctk.CTkFont(family=font_small, size=10),
        )
        self.error_lbl.pack(fill="x", pady=(4, 0))

        self._lockable_buttons = [
            (self.refresh_btn, BG_CARD, TEXT_SECONDARY),
            (self.mute_btn, BG_BUTTON, TEXT_PRIMARY),
            (self.vol_minus_btn, BG_BUTTON, TEXT_PRIMARY),
            (self.vol_plus_btn, BG_BUTTON, TEXT_PRIMARY),
            (self.prev_btn, BG_CARD, TEXT_PRIMARY),
            (self.play_btn, BG_BUTTON, TEXT_PRIMARY),
            (self.next_btn, BG_CARD, TEXT_PRIMARY),
            (self.sv_minus_btn, BG_BUTTON, TEXT_PRIMARY),
            (self.sv_plus_btn, BG_BUTTON, TEXT_PRIMARY),
        ]
        self._lockable_sliders = [self.vol_slider, self.light_contrast_slider, self.sv_slider]
        self._lockable_switches = [
            self.light_switch,
            self.keep_awake_switch,
            self.wake_on_media_switch,
            self.autostart_switch,
            self.sv_enabled_switch,
        ]

    def _set_power_busy(self, busy: bool, mode: str | None = None) -> None:
        self._power_busy = busy
        state = "disabled" if busy else "normal"
        self.color_ring.set_disabled(busy)
        for btn, normal_bg, normal_fg in self._lockable_buttons:
            btn.configure(
                state=state,
                fg_color=BG_DISABLED if busy else normal_bg,
                text_color=TEXT_DISABLED if busy else normal_fg,
                text_color_disabled=TEXT_DISABLED,
            )
        for slider in self._lockable_sliders:
            slider.configure(
                state=state,
                progress_color="#4b5563" if busy else ACCENT_JBL,
                button_color="#6b7280" if busy else "#ffffff",
            )
        for sw in self._lockable_switches:
            sw.configure(
                state=state,
                text_color=TEXT_DISABLED if busy else TEXT_PRIMARY,
                progress_color="#4b5563" if busy else ACCENT_JBL,
            )

        if busy:
            self.on_btn.configure(
                state="disabled",
                text="Ligando..." if mode == "on" else "Ligar",
                fg_color="#14532d" if mode == "on" else BG_DISABLED,
                text_color_disabled="#86efac" if mode == "on" else TEXT_DISABLED,
            )
            self.off_btn.configure(
                state="disabled",
                text="Desligando..." if mode == "off" else "Desligar",
                fg_color="#451a1f" if mode == "off" else BG_DISABLED,
                border_color="#7f1d1d" if mode == "off" else BORDER_SUBTLE,
                text_color_disabled=RED_TEXT if mode == "off" else TEXT_DISABLED,
            )
            status_msg = "● Ligando caixa..." if mode == "on" else "● Desligando caixa..."
            self.status_lbl.configure(text=status_msg, text_color=ACCENT_JBL)
            self.error_lbl.configure(text="")
        else:
            self.on_btn.configure(
                state="normal",
                text="Ligar",
                fg_color=GREEN_BTN,
                text_color="#ffffff",
            )
            self.off_btn.configure(
                state="normal",
                text="Desligar",
                fg_color=RED_BG,
                border_color=RED_BORDER,
                text_color=RED_TEXT,
            )

    def _run_power_action(self, mode: str) -> None:
        if self._power_busy:
            return
        self._set_power_busy(True, mode)
        coro = self.runner.client.power_on() if mode == "on" else self.runner.client.power_off()

        def _done(state: dict[str, Any] | None, err: Exception | None) -> None:
            def _finish() -> None:
                self._set_power_busy(False)
                self._apply_state(state or self.runner.client.snapshot(), err)

            self.root.after(0, _finish)

        self.runner.submit(coro, _done)

    def _on_focus_out(self, _event=None) -> None:
        if not self._visible or self._modal_open:
            return
        if time.monotonic() - self._opened_at < 0.25:
            return
        if self._focus_check_id:
            self.root.after_cancel(self._focus_check_id)
        self._focus_check_id = self.root.after(90, self._check_focus_and_hide)

    def _check_focus_and_hide(self) -> None:
        self._focus_check_id = None
        if not self._visible or self._modal_open:
            return
        try:
            if self.root.focus_displayof() is None:
                self.hide()
        except Exception:
            self.hide()

    def check_updates_async(self, notify_up_to_date: bool = False) -> None:
        def _worker() -> None:
            try:
                info = check_for_update(ROOT)
            except Exception as exc:
                if notify_up_to_date:
                    self.root.after(0, lambda: self._show_modal_error(f"Não foi possível verificar atualizações:\n{exc}"))
                return

            if info.available:
                self.root.after(0, lambda: self._prompt_and_update(info))
            elif notify_up_to_date:
                short = info.remote_sha[:7]
                self.root.after(
                    0,
                    lambda: self._show_modal_info(f"Você já está na versão mais recente ({short})."),
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _show_modal_info(self, text: str) -> None:
        self._modal_open = True
        try:
            messagebox.showinfo("JBL PartyBox Controller", text)
        finally:
            self._modal_open = False

    def _show_modal_error(self, text: str) -> None:
        self._modal_open = True
        try:
            messagebox.showerror("JBL PartyBox Controller", text)
        finally:
            self._modal_open = False

    def _prompt_and_update(self, info: UpdateInfo) -> None:
        local_short = info.local_sha[:7] if info.local_sha else "desconhecida"
        remote_short = info.remote_sha[:7]
        self._modal_open = True
        try:
            approved = messagebox.askyesno(
                "Atualização disponível — JBL PartyBox Controller",
                (
                    f"Uma nova versão está disponível no GitHub.\n\n"
                    f"Atual: {local_short}\n"
                    f"Nova: {remote_short}\n"
                    f"Novidade: {info.message}\n\n"
                    "Deseja baixar e instalar a atualização automaticamente agora?\n"
                    "O aplicativo será reiniciado ao concluir."
                ),
            )
        finally:
            self._modal_open = False

        if not approved:
            return

        self.status_lbl.configure(text="Instalando atualização...", text_color=ACCENT_JBL)

        def _install() -> None:
            try:
                apply_update(ROOT, info.remote_sha)
            except Exception as exc:
                self.root.after(0, lambda: self._show_modal_error(f"Não foi possível instalar a atualização:\n{exc}"))
                return
            self.root.after(0, self._finish_update_restart)

        threading.Thread(target=_install, daemon=True).start()

    def _finish_update_restart(self) -> None:
        if self._on_restart_requested:
            self._on_restart_requested()

    def _on_autostart_toggle(self) -> None:
        target = bool(self.autostart_var.get())
        if not set_windows_autostart(target) and sys.platform == "win32":
            self.autostart_var.set(is_windows_autostart_enabled())
            self.error_lbl.configure(text="Não foi possível alterar a inicialização automática.")
        else:
            self.error_lbl.configure(text="")

    def toggle_autostart_from_tray(self) -> None:
        self.autostart_var.set(not bool(self.autostart_var.get()))
        self._on_autostart_toggle()

    def _on_keep_awake_toggle(self) -> None:
        enabled = bool(self.keep_awake_var.get())

        async def _apply() -> dict[str, Any]:
            return self.runner.client.update_settings(keep_awake=enabled)

        self.runner.submit(_apply())

    def _on_wake_on_media_toggle(self) -> None:
        enabled = bool(self.wake_on_media_var.get())

        async def _apply() -> dict[str, Any]:
            return self.runner.client.update_settings(wake_on_media=enabled)

        self.runner.submit(_apply())

    def _sync_light_ring_visibility(self, enabled: bool) -> None:
        is_packed = bool(self.color_ring_wrap.winfo_manager())
        if enabled and not is_packed:
            self.color_ring_wrap.pack(fill="x", pady=(8, 2))
            if self._visible:
                self.root.after(10, self.show_near_tray)
        elif not enabled and is_packed:
            self.color_ring_wrap.pack_forget()
            if self._visible:
                self.root.after(10, self.show_near_tray)

    def _on_light_contrast_slider(self, value: float) -> None:
        if self._power_busy:
            return
        pct = round(float(value))
        self.light_contrast_lbl.configure(text=f"{pct}%")
        self.color_ring.set_saturation(pct / 100.0, emit=True)

    def _on_light_toggle(self) -> None:
        if self._power_busy:
            return
        enabled = bool(self.light_enabled_var.get())
        self._sync_light_ring_visibility(enabled)
        self.light_dot.configure(fg_color=self.runner.client.light_color if enabled else "#4b5563")
        self._run_action(
            self.runner.client.set_light(
                enabled=enabled,
                color=self.runner.client.light_color if enabled else None,
            )
        )

    def _on_light_color_change(self, hex_color: str) -> None:
        if self._power_busy:
            return
        self.light_dot.configure(fg_color=hex_color)
        if not self.light_enabled_var.get():
            self.light_enabled_var.set(True)
            self._sync_light_ring_visibility(True)
        if self._light_after_id:
            self.root.after_cancel(self._light_after_id)
        self._light_after_id = self.root.after(
            120, lambda: self._run_action(self.runner.client.set_light(enabled=True, color=hex_color))
        )

    def _step_volume(self, delta: int) -> None:
        if self._power_busy:
            return
        cur_level = round(float(self.vol_slider.get()))
        new_level = max(0, min(VOLUME_MAX, cur_level + delta))
        self._updating_slider = True
        self.vol_slider.set(new_level)
        self._updating_slider = False
        self.vol_lbl.configure(text=f"{round((new_level / VOLUME_MAX) * 100)}%")
        self._run_action(self.runner.client.set_volume(level=new_level))

    def _apply_startup_level(self, level: int) -> None:
        clamped = max(0, min(VOLUME_MAX, int(level)))
        pct = round((clamped / VOLUME_MAX) * 100)
        self.sv_slider.set(clamped)
        self.sv_lbl.configure(text=f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _step_startup_volume(self, delta: int) -> None:
        if self._power_busy:
            return
        cur_level = round(float(self.sv_slider.get()))
        self._apply_startup_level(cur_level + delta)

    def _on_startup_vol_slider(self, value: float) -> None:
        if self._power_busy:
            return
        level = round(float(value))
        pct = round((level / VOLUME_MAX) * 100)
        self.sv_lbl.configure(text=f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _on_startup_vol_change(self) -> None:
        if self._power_busy:
            return
        level = round(float(self.sv_slider.get()))
        pct = round((level / VOLUME_MAX) * 100)
        self.sv_lbl.configure(text=f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _on_slider_move(self, value: float) -> None:
        if self._updating_slider or self._power_busy:
            return
        level = round(float(value))
        self.vol_lbl.configure(text=f"{round((level / VOLUME_MAX) * 100)}%")
        if self._vol_after_id:
            self.root.after_cancel(self._vol_after_id)
        self._vol_after_id = self.root.after(
            120, lambda: self._run_action(self.runner.client.set_volume(level=level))
        )

    def _startup_connect_attempt(self) -> None:
        if self.runner.client.is_connected:
            return
        self.status_lbl.configure(text="Procurando caixa...", text_color=TEXT_SECONDARY)

        def _done(state: dict[str, Any] | None, err: Exception | None) -> None:
            def _ui() -> None:
                snap = state or self.runner.client.snapshot()
                if snap.get("connected"):
                    self._startup_retry_delays.clear()
                    self._apply_state(snap, None)
                elif self._startup_retry_delays:
                    # Still warming up at Windows login; retry silently before showing an offline error
                    delay = self._startup_retry_delays.pop(0)
                    self.root.after(delay, self._startup_connect_attempt)
                else:
                    self._apply_state(snap, err)

            self.root.after(0, _ui)

        self.runner.submit(self.runner.client.connect(scan_timeout=7.0), _done)

    def _refresh_or_connect(self) -> None:
        if self.runner.client.is_connected:
            self._run_action(self.runner.client.refresh())
        else:
            self._run_action(self.runner.client.connect())

    def _run_action(self, coro) -> None:
        if self._power_busy:
            coro.close()
            return
        self.status_lbl.configure(text="Enviando comando...", text_color=TEXT_SECONDARY)

        def _done(state: dict[str, Any] | None, err: Exception | None) -> None:
            self.root.after(0, lambda: self._apply_state(state or self.runner.client.snapshot(), err))

        self.runner.submit(coro, _done)

    def _poll_state(self) -> None:
        if not self._power_busy:
            self._apply_state(self.runner.client.snapshot(), None)
        self.root.after(2500 if self._visible else 6000, self._poll_state)

    def _apply_state(self, state: dict[str, Any], err: Exception | None) -> None:
        self.title_lbl.configure(text=state.get("speaker_name") or "JBL PartyBox Stage 320")
        if state.get("connected"):
            bat = state.get("battery")
            charging = state.get("charging")
            if bat is not None:
                status_text = f"● Conectada · Bateria {bat}%{' ⚡' if charging else ''}"
            elif charging:
                status_text = "● Conectada · Na tomada ⚡"
            else:
                status_text = "● Conectada"
            self.status_lbl.configure(text=status_text, text_color=GREEN_TEXT)

            muted = bool(state.get("mute"))
            self.mute_btn.configure(
                text="Mudo" if muted else "Som",
                fg_color=RED_BG if muted else BG_BUTTON,
                text_color=RED_TEXT if muted else TEXT_PRIMARY,
            )

            vol = state.get("volume")
            if vol is not None:
                self._updating_slider = True
                self.vol_slider.set(vol)
                self._updating_slider = False
                pct = state.get("volume_percent")
                self.vol_lbl.configure(
                    text=f"{pct if pct is not None else round((vol / VOLUME_MAX) * 100)}%"
                )

            playing = state.get("playback_status") == "playing"
            self.play_btn.configure(image=self._icon_pause if playing else self._icon_play)
        else:
            self.status_lbl.configure(text="● Standby / Desconectada", text_color=TEXT_SECONDARY)
            self.vol_lbl.configure(text="--%")
            self.play_btn.configure(image=self._icon_play)

        if "light_enabled" in state:
            light_on = bool(state.get("light_enabled"))
            light_hex = state.get("light_color") or self.runner.client.light_color
            if bool(self.light_enabled_var.get()) != light_on:
                self.light_enabled_var.set(light_on)
            self._sync_light_ring_visibility(light_on)
            self.color_ring.set_color(light_hex)
            sat_pct = round(self.color_ring.saturation * 100)
            self.light_contrast_slider.set(sat_pct)
            self.light_contrast_lbl.configure(text=f"{sat_pct}%")
            self.light_dot.configure(fg_color=light_hex if light_on else "#4b5563")

        msg = str(err) if err else (state.get("last_error") if not state.get("connected") else "")
        self.error_lbl.configure(text=msg or "")
        self.on_state_change(state)

    def show_near_tray(self) -> None:
        self.root.update_idletasks()
        # winfo_reqwidth/height are already in physical pixels; use tk.Tk.geometry directly
        # so CustomTkinter doesn't multiply them by the Windows DPI scale a second time.
        w = self.root.winfo_reqwidth()
        h = self.root.winfo_reqheight()
        work_area = _get_windows_work_area()
        if work_area:
            _left, _top, right, bottom = work_area
            x = max(8, right - w - 12)
            y = max(8, bottom - h - 12)
        else:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            x = max(8, sw - w - 14)
            y = max(8, sh - h - 64)

        tk.Tk.geometry(self.root, f"{w}x{h}+{x}+{y}")
        self.root.deiconify()
        _apply_win11_rounded_corners(self.root)
        self.root.lift()
        self.root.focus_force()
        self._opened_at = time.monotonic()
        self._visible = True

    def hide(self) -> None:
        self._visible = False
        self._hidden_at = time.monotonic()
        self.root.withdraw()

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
            # Avoid immediately re-opening if a click on the tray icon just triggered FocusOut
            if time.monotonic() - self._hidden_at < 0.25:
                return
            self.show_near_tray()

    def quit(self) -> None:
        self.root.quit()


def main() -> None:
    runner = AsyncRunner()
    tray_ref: list[pystray.Icon | None] = [None]

    def on_state_change(state: dict[str, Any]) -> None:
        icon = tray_ref[0]
        if not icon:
            return
        connected = bool(state.get("connected"))
        icon.icon = _make_tray_icon(connected=connected)
        if connected:
            vol = state.get("volume_percent")
            bat = state.get("battery")
            parts = ["JBL PartyBox 320"]
            if vol is not None:
                parts.append(f"Vol {vol}%")
            if bat is not None:
                parts.append(f"Bat {bat}%")
            icon.title = " · ".join(parts)
        else:
            icon.title = "JBL PartyBox 320 (Standby)"

    flyout = PartyBoxFlyout(runner, on_state_change)

    def _restart_after_update() -> None:
        if tray_ref[0]:
            tray_ref[0].stop()
        runner.stop()
        relaunch_tray(Path(__file__).resolve())
        flyout.root.after(0, flyout.quit)

    flyout._on_restart_requested = _restart_after_update

    def run_tray() -> None:
        menu = pystray.Menu(
            pystray.MenuItem("Abrir Controle", lambda: flyout.root.after(0, flyout.toggle), default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Ligar (Acordar)", lambda: flyout.root.after(0, lambda: flyout._run_power_action("on"))),
            pystray.MenuItem("Desligar", lambda: flyout.root.after(0, lambda: flyout._run_power_action("off"))),
            pystray.MenuItem("Mudo", lambda: flyout.root.after(0, lambda: flyout._run_action(runner.client.set_mute(None)))),
            pystray.MenuItem("Play / Pause", lambda: flyout.root.after(0, lambda: flyout._run_action(runner.client.media("toggle")))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Iniciar com o Windows",
                lambda: flyout.root.after(0, flyout.toggle_autostart_from_tray),
                checked=lambda _item: bool(flyout.autostart_var.get()),
            ),
            pystray.MenuItem(
                "Buscar atualizações",
                lambda: flyout.root.after(0, lambda: flyout.check_updates_async(notify_up_to_date=True)),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Sair", lambda: _exit_all()),
        )
        icon = pystray.Icon("jbl-partybox-controller", _make_tray_icon(False), "JBL PartyBox 320", menu)
        tray_ref[0] = icon
        icon.run()

    def _exit_all() -> None:
        if tray_ref[0]:
            tray_ref[0].stop()
        runner.stop()
        flyout.root.after(0, flyout.quit)

    threading.Thread(target=run_tray, daemon=True).start()
    flyout.root.mainloop()


if __name__ == "__main__":
    main()
