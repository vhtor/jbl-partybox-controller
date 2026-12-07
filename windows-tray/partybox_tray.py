"""Windows System Tray controller for JBL PartyBox Stage 320.

Borderless Windows 11-style dark flyout anchored cleanly above the taskbar.
Auto-dismisses when clicking outside or pressing Escape.
"""

from __future__ import annotations

import asyncio
import ctypes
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
from PIL import Image, ImageDraw, ImageFont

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

        self.vol_entry = ctk.CTkEntry(
            vol_inner,
            width=42,
            height=24,
            corner_radius=6,
            fg_color=BG_BUTTON,
            border_color=BORDER_SUBTLE,
            border_width=1,
            text_color=TEXT_PRIMARY,
            justify="center",
            font=ctk.CTkFont(family=font_small, size=10, weight="bold"),
        )
        self.vol_entry.insert(0, "--%")
        self.vol_entry.bind("<FocusIn>", lambda _e: self._on_pct_entry_focus_in(self.vol_entry))
        self.vol_entry.bind("<Return>", lambda _e: self._commit_vol_entry())
        self.vol_entry.bind("<FocusOut>", lambda _e: self._commit_vol_entry(from_blur=True))
        self.vol_entry.pack(side="right")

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

        # Settings card with compact switches
        settings_card = ctk.CTkFrame(pad, fg_color=BG_CARD, corner_radius=10)
        settings_card.pack(fill="x")

        settings_inner = ctk.CTkFrame(settings_card, fg_color="transparent")
        settings_inner.pack(fill="x", padx=12, pady=10)

        self.keep_awake_var = ctk.BooleanVar(value=self.runner.client.keep_awake)
        ctk.CTkSwitch(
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
        ).pack(fill="x", pady=(0, 8))

        self.autostart_var = ctk.BooleanVar(value=is_windows_autostart_enabled())
        ctk.CTkSwitch(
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
        ).pack(fill="x", pady=(0, 8))

        self.sv_enabled_var = ctk.BooleanVar(value=self.runner.client.startup_volume_enabled)
        ctk.CTkSwitch(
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
        ).pack(fill="x", pady=(0, 8))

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

        self.sv_entry = ctk.CTkEntry(
            sv_row,
            width=42,
            height=22,
            corner_radius=6,
            fg_color=BG_BUTTON,
            border_color=BORDER_SUBTLE,
            border_width=1,
            text_color=TEXT_SECONDARY,
            justify="center",
            font=ctk.CTkFont(family=font_small, size=10, weight="bold"),
        )
        self.sv_entry.insert(0, f"{init_sv_pct}%")
        self.sv_entry.bind("<FocusIn>", lambda _e: self._on_pct_entry_focus_in(self.sv_entry))
        self.sv_entry.bind("<Return>", lambda _e: self._commit_sv_entry())
        self.sv_entry.bind("<FocusOut>", lambda _e: self._commit_sv_entry(from_blur=True))
        self.sv_entry.pack(side="right")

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

        self._lockable_widgets = [
            self.refresh_btn,
            self.on_btn,
            self.off_btn,
            self.mute_btn,
            self.vol_slider,
            self.vol_minus_btn,
            self.vol_plus_btn,
            self.vol_entry,
            self.prev_btn,
            self.play_btn,
            self.next_btn,
            self.sv_slider,
            self.sv_minus_btn,
            self.sv_plus_btn,
            self.sv_entry,
        ]

    def _set_power_busy(self, busy: bool, mode: str | None = None) -> None:
        self._power_busy = busy
        state = "disabled" if busy else "normal"
        for widget in self._lockable_widgets:
            try:
                widget.configure(state=state)
            except Exception:
                pass
        if busy:
            self.on_btn.configure(text="Ligando..." if mode == "on" else "Ligar")
            self.off_btn.configure(text="Desligando..." if mode == "off" else "Desligar")
            status_msg = "● Ligando caixa..." if mode == "on" else "● Desligando caixa..."
            self.status_lbl.configure(text=status_msg, text_color=ACCENT_JBL)
            self.error_lbl.configure(text="")
        else:
            self.on_btn.configure(text="Ligar")
            self.off_btn.configure(text="Desligar")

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

    def _set_entry_text(self, entry: ctk.CTkEntry, text: str) -> None:
        entry.delete(0, "end")
        entry.insert(0, text)

    def _entry_is_focused(self, entry: ctk.CTkEntry) -> bool:
        try:
            focused = self.root.focus_get()
            return focused is not None and (focused == entry or getattr(entry, "_entry", None) == focused)
        except Exception:
            return False

    def _on_pct_entry_focus_in(self, entry: ctk.CTkEntry) -> None:
        raw = entry.get().replace("%", "").replace("-", "").strip()
        self._set_entry_text(entry, raw)
        entry.select_range(0, "end")

    def _parse_pct(self, raw: str) -> int | None:
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not digits:
            return None
        return max(0, min(100, int(digits)))

    def _step_volume(self, delta: int) -> None:
        cur_level = round(float(self.vol_slider.get()))
        new_level = max(0, min(VOLUME_MAX, cur_level + delta))
        self._updating_slider = True
        self.vol_slider.set(new_level)
        self._updating_slider = False
        self._set_entry_text(self.vol_entry, f"{round((new_level / VOLUME_MAX) * 100)}%")
        self._run_action(self.runner.client.set_volume(level=new_level))

    def _commit_vol_entry(self, from_blur: bool = False) -> None:
        pct = self._parse_pct(self.vol_entry.get())
        if pct is None:
            if self.runner.client.is_connected and self.runner.client.state.volume is not None:
                cur_pct = round((self.runner.client.state.volume / VOLUME_MAX) * 100)
                self._set_entry_text(self.vol_entry, f"{cur_pct}%")
            else:
                self._set_entry_text(self.vol_entry, "--%")
            return
        level = round((pct / 100.0) * VOLUME_MAX)
        snapped_pct = round((level / VOLUME_MAX) * 100)
        self._updating_slider = True
        self.vol_slider.set(level)
        self._updating_slider = False
        self._set_entry_text(self.vol_entry, f"{snapped_pct}%")
        if not from_blur:
            self.root.focus_set()
        self._run_action(self.runner.client.set_volume(level=level))

    def _apply_startup_level(self, level: int) -> None:
        clamped = max(0, min(VOLUME_MAX, int(level)))
        pct = round((clamped / VOLUME_MAX) * 100)
        self.sv_slider.set(clamped)
        self._set_entry_text(self.sv_entry, f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _step_startup_volume(self, delta: int) -> None:
        cur_level = round(float(self.sv_slider.get()))
        self._apply_startup_level(cur_level + delta)

    def _commit_sv_entry(self, from_blur: bool = False) -> None:
        pct = self._parse_pct(self.sv_entry.get())
        if pct is None:
            self._set_entry_text(self.sv_entry, f"{self.runner.client.startup_volume_percent}%")
            return
        level = round((pct / 100.0) * VOLUME_MAX)
        self._apply_startup_level(level)
        if not from_blur:
            self.root.focus_set()

    def _on_startup_vol_slider(self, value: float) -> None:
        level = round(float(value))
        pct = round((level / VOLUME_MAX) * 100)
        if not self._entry_is_focused(self.sv_entry):
            self._set_entry_text(self.sv_entry, f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _on_startup_vol_change(self) -> None:
        level = round(float(self.sv_slider.get()))
        pct = round((level / VOLUME_MAX) * 100)
        if not self._entry_is_focused(self.sv_entry):
            self._set_entry_text(self.sv_entry, f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _on_slider_move(self, value: float) -> None:
        if self._updating_slider:
            return
        level = round(float(value))
        if not self._entry_is_focused(self.vol_entry):
            self._set_entry_text(self.vol_entry, f"{round((level / VOLUME_MAX) * 100)}%")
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
                if not self._entry_is_focused(self.vol_entry):
                    self._set_entry_text(
                        self.vol_entry,
                        f"{pct if pct is not None else round((vol / VOLUME_MAX) * 100)}%",
                    )

            playing = state.get("playback_status") == "playing"
            self.play_btn.configure(image=self._icon_pause if playing else self._icon_play)
        else:
            self.status_lbl.configure(text="● Standby / Desconectada", text_color=TEXT_SECONDARY)
            if not self._entry_is_focused(self.vol_entry):
                self._set_entry_text(self.vol_entry, "--%")
            self.play_btn.configure(image=self._icon_play)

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
