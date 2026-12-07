"""Windows System Tray controller for JBL PartyBox Stage 320.

Runs an embedded asyncio PartyBoxClient + a tray icon in the Windows taskbar.
Clicking the tray icon opens a compact dark flyout near the bottom-right corner
with Power On/Off, Battery, Volume slider, Mute, and Media controls.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Any, Callable

# Ensure repo root is on sys.path when launched directly
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import pystray
from PIL import Image, ImageDraw, ImageFont

from partybox.client import PartyBoxClient
from partybox.protocol import VOLUME_MAX
from updater import UpdateInfo, apply_update, check_for_update, relaunch_tray

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "JBLPartyBoxController"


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


def _make_tray_icon(connected: bool = False) -> Image.Image:
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    bg = (255, 85, 0, 255) if connected else (105, 105, 115, 255)
    draw.rounded_rectangle((2, 6, size - 2, size - 6), radius=14, fill=bg)
    try:
        font = ImageFont.truetype("arialbd.ttf", 26)
    except Exception:
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), "JBL", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((size - tw) / 2 - bbox[0], (size - th) / 2 - bbox[1]), "JBL", fill=(255, 255, 255, 255), font=font)
    return img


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
    """Compact Windows-11-style dark popup anchored above the system tray."""

    BG = "#1f1f23"
    CARD = "#2b2b31"
    FG = "#f4f4f6"
    MUTED = "#a1a1aa"
    ACCENT = "#f25c19"
    GREEN = "#2ec27e"
    RED = "#e01b24"

    def __init__(self, runner: AsyncRunner, on_state_change: Callable[[dict[str, Any]], None]) -> None:
        self.runner = runner
        self.on_state_change = on_state_change
        self.root = tk.Tk()
        self.root.title("JBL PartyBox Controller")
        self.root.configure(bg=self.BG)
        self.root.resizable(False, False)
        self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self.hide)
        self.root.bind("<Escape>", lambda _e: self.hide())

        self._updating_slider = False
        self._vol_after_id: str | None = None
        self._visible = False

        self._build_ui()
        self.root.withdraw()

        # Connect on startup in background
        self._run_action(self.runner.client.connect())
        self.root.after(4000, self._poll_state)
        self.root.after(3000, lambda: self.check_updates_async(notify_up_to_date=False))

    def check_updates_async(self, notify_up_to_date: bool = False) -> None:
        def _worker() -> None:
            try:
                info = check_for_update(ROOT)
            except Exception as exc:
                if notify_up_to_date:
                    self.root.after(
                        0,
                        lambda: messagebox.showerror(
                            "JBL PartyBox Controller",
                            f"Não foi possível verificar atualizações:\n{exc}",
                        ),
                    )
                return

            if info.available:
                self.root.after(0, lambda: self._prompt_and_update(info))
            elif notify_up_to_date:
                short = info.remote_sha[:7]
                self.root.after(
                    0,
                    lambda: messagebox.showinfo(
                        "JBL PartyBox Controller",
                        f"Você já está na versão mais recente ({short}).",
                    ),
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _prompt_and_update(self, info: UpdateInfo) -> None:
        local_short = info.local_sha[:7] if info.local_sha else "desconhecida"
        remote_short = info.remote_sha[:7]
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
        if not approved:
            return

        self.status_lbl.config(text="Instalando atualização...", fg=self.ACCENT)

        def _install() -> None:
            try:
                apply_update(ROOT, info.remote_sha)
            except Exception as exc:
                self.root.after(
                    0,
                    lambda: messagebox.showerror(
                        "Erro ao atualizar",
                        f"Não foi possível instalar a atualização:\n{exc}",
                    ),
                )
                return
            self.root.after(0, self._finish_update_restart)

        threading.Thread(target=_install, daemon=True).start()

    def _finish_update_restart(self) -> None:
        if hasattr(self, "_on_restart_requested") and self._on_restart_requested:
            self._on_restart_requested()

    def _build_ui(self) -> None:
        pad = tk.Frame(self.root, bg=self.BG, padx=16, pady=14)
        pad.pack(fill="both", expand=True)

        self.title_lbl = tk.Label(
            pad, text="JBL PartyBox Stage 320", fg=self.FG, bg=self.BG, font=("Segoe UI", 11, "bold")
        )
        self.title_lbl.pack(anchor="w")

        self.status_lbl = tk.Label(
            pad, text="Procurando caixa...", fg=self.MUTED, bg=self.BG, font=("Segoe UI", 9)
        )
        self.status_lbl.pack(anchor="w", pady=(2, 10))

        # Power row
        power_row = tk.Frame(pad, bg=self.BG)
        power_row.pack(fill="x", pady=(0, 10))

        self.on_btn = tk.Button(
            power_row,
            text="Ligar",
            bg=self.GREEN,
            fg="#ffffff",
            activebackground="#26a269",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
            command=lambda: self._run_action(self.runner.client.power_on()),
        )
        self.on_btn.pack(side="left", expand=True, fill="x", padx=(0, 4), ipady=5)

        self.off_btn = tk.Button(
            power_row,
            text="Desligar",
            bg=self.RED,
            fg="#ffffff",
            activebackground="#c01c28",
            activeforeground="#ffffff",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            cursor="hand2",
            command=lambda: self._run_action(self.runner.client.power_off()),
        )
        self.off_btn.pack(side="left", expand=True, fill="x", padx=(4, 0), ipady=5)

        # Volume card
        vol_card = tk.Frame(pad, bg=self.CARD, padx=10, pady=8)
        vol_card.pack(fill="x", pady=(0, 10))

        vol_top = tk.Frame(vol_card, bg=self.CARD)
        vol_top.pack(fill="x")

        self.mute_btn = tk.Button(
            vol_top,
            text="🔊",
            bg=self.CARD,
            fg=self.FG,
            activebackground="#3b3b44",
            activeforeground=self.FG,
            relief="flat",
            font=("Segoe UI", 11),
            cursor="hand2",
            command=lambda: self._run_action(self.runner.client.set_mute(None)),
        )
        self.mute_btn.pack(side="left")

        self.vol_var = tk.DoubleVar(value=0)
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("PB.Horizontal.TScale", background=self.CARD, troughcolor="#44444e")

        self.vol_scale = ttk.Scale(
            vol_top,
            from_=0,
            to=VOLUME_MAX,
            orient="horizontal",
            variable=self.vol_var,
            style="PB.Horizontal.TScale",
            command=self._on_slider_move,
        )
        self.vol_scale.pack(side="left", fill="x", expand=True, padx=8)

        self.vol_lbl = tk.Label(
            vol_top, text="--%", width=4, anchor="e", fg=self.FG, bg=self.CARD, font=("Segoe UI", 9, "bold")
        )
        self.vol_lbl.pack(side="right")

        # Media row
        media_row = tk.Frame(pad, bg=self.BG)
        media_row.pack(fill="x", pady=(0, 8))

        for text, action in [("⏮", "prev"), ("⏯", "toggle"), ("⏭", "next")]:
            btn = tk.Button(
                media_row,
                text=text,
                bg=self.CARD,
                fg=self.FG,
                activebackground="#3b3b44",
                activeforeground=self.FG,
                relief="flat",
                font=("Segoe UI", 12),
                cursor="hand2",
                command=lambda a=action: self._run_action(self.runner.client.media(a)),
            )
            btn.pack(side="left", expand=True, fill="x", padx=3, ipady=3)

        # Startup volume & Keep-awake card
        sv_card = tk.Frame(pad, bg=self.CARD, padx=10, pady=8)
        sv_card.pack(fill="x", pady=(0, 8))

        self.keep_awake_var = tk.BooleanVar(value=self.runner.client.keep_awake)
        tk.Checkbutton(
            sv_card,
            text="Manter ligada (impedir standby)",
            variable=self.keep_awake_var,
            bg=self.CARD,
            fg=self.FG,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.FG,
            font=("Segoe UI", 8, "bold"),
            command=self._on_keep_awake_toggle,
        ).pack(anchor="w", pady=(0, 4))

        self.autostart_var = tk.BooleanVar(value=is_windows_autostart_enabled())
        tk.Checkbutton(
            sv_card,
            text="Iniciar com o Windows",
            variable=self.autostart_var,
            bg=self.CARD,
            fg=self.FG,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.FG,
            font=("Segoe UI", 8, "bold"),
            command=self._on_autostart_toggle,
        ).pack(anchor="w", pady=(0, 4))

        self.sv_enabled_var = tk.BooleanVar(value=self.runner.client.startup_volume_enabled)
        tk.Checkbutton(
            sv_card,
            text="Volume inicial ao conectar",
            variable=self.sv_enabled_var,
            bg=self.CARD,
            fg=self.FG,
            selectcolor=self.BG,
            activebackground=self.CARD,
            activeforeground=self.FG,
            font=("Segoe UI", 8, "bold"),
            command=self._on_startup_vol_change,
        ).pack(anchor="w")

        sv_row = tk.Frame(sv_card, bg=self.CARD)
        sv_row.pack(fill="x", pady=(4, 0))
        self.sv_var = tk.DoubleVar(value=self.runner.client.startup_volume_percent)
        ttk.Scale(
            sv_row,
            from_=0,
            to=100,
            orient="horizontal",
            variable=self.sv_var,
            style="PB.Horizontal.TScale",
            command=lambda _v: self._on_startup_vol_change(),
        ).pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.sv_lbl = tk.Label(
            sv_row,
            text=f"{self.runner.client.startup_volume_percent}%",
            width=4,
            anchor="e",
            fg=self.FG,
            bg=self.CARD,
            font=("Segoe UI", 9, "bold"),
        )
        self.sv_lbl.pack(side="right")

        self.error_lbl = tk.Label(
            pad, text="", fg="#f66151", bg=self.BG, font=("Segoe UI", 8), wraplength=260, justify="left"
        )
        self.error_lbl.pack(anchor="w")

        footer = tk.Frame(pad, bg=self.BG)
        footer.pack(fill="x", pady=(6, 0))
        tk.Button(
            footer,
            text="Atualizar / Reconectar",
            bg=self.CARD,
            fg=self.MUTED,
            activebackground="#3b3b44",
            activeforeground=self.FG,
            relief="flat",
            font=("Segoe UI", 8),
            cursor="hand2",
            command=self._refresh_or_connect,
        ).pack(side="left", fill="x", expand=True, ipady=3)

    def _on_autostart_toggle(self) -> None:
        target = bool(self.autostart_var.get())
        if not set_windows_autostart(target) and sys.platform == "win32":
            self.autostart_var.set(is_windows_autostart_enabled())
            self.error_lbl.config(text="Não foi possível alterar a inicialização automática no Windows.")
        else:
            self.error_lbl.config(text="")

    def toggle_autostart_from_tray(self) -> None:
        self.autostart_var.set(not bool(self.autostart_var.get()))
        self._on_autostart_toggle()

    def _on_keep_awake_toggle(self) -> None:
        enabled = bool(self.keep_awake_var.get())

        async def _apply() -> dict[str, Any]:
            return self.runner.client.update_settings(keep_awake=enabled)

        self.runner.submit(_apply())

    def _on_startup_vol_change(self) -> None:
        pct = round(float(self.sv_var.get()))
        self.sv_lbl.config(text=f"{pct}%")
        self.runner.client.update_settings(
            startup_volume_enabled=bool(self.sv_enabled_var.get()),
            startup_volume_percent=pct,
        )

    def _on_slider_move(self, val_str: str) -> None:
        if self._updating_slider:
            return
        level = round(float(val_str))
        self.vol_lbl.config(text=f"{round((level / VOLUME_MAX) * 100)}%")
        if self._vol_after_id:
            self.root.after_cancel(self._vol_after_id)
        self._vol_after_id = self.root.after(
            120, lambda: self._run_action(self.runner.client.set_volume(level=level))
        )

    def _refresh_or_connect(self) -> None:
        if self.runner.client.is_connected:
            self._run_action(self.runner.client.refresh())
        else:
            self._run_action(self.runner.client.connect())

    def _run_action(self, coro) -> None:
        self.status_lbl.config(text="Enviando comando...")

        def _done(state: dict[str, Any] | None, err: Exception | None) -> None:
            self.root.after(0, lambda: self._apply_state(state or self.runner.client.snapshot(), err))

        self.runner.submit(coro, _done)

    def _poll_state(self) -> None:
        self._apply_state(self.runner.client.snapshot(), None)
        self.root.after(2500 if self._visible else 6000, self._poll_state)

    def _apply_state(self, state: dict[str, Any], err: Exception | None) -> None:
        self.title_lbl.config(text=state.get("speaker_name") or "JBL PartyBox Stage 320")
        if state.get("connected"):
            bat = state.get("battery")
            charging = state.get("charging")
            if bat is not None:
                bat_str = f"Bateria {bat}%{' ⚡' if charging else ''}"
            else:
                bat_str = "Na tomada ⚡" if charging else "Conectada"
            self.status_lbl.config(text=f"Conectada · {bat_str}", fg=self.GREEN)
            self.mute_btn.config(text="🔇" if state.get("mute") else "🔊")
            vol = state.get("volume")
            if vol is not None:
                self._updating_slider = True
                self.vol_var.set(vol)
                self._updating_slider = False
                pct = state.get("volume_percent")
                self.vol_lbl.config(text=f"{pct if pct is not None else round((vol / VOLUME_MAX) * 100)}%")
        else:
            self.status_lbl.config(text="Standby / Desconectada", fg=self.MUTED)
            self.vol_lbl.config(text="--%")

        msg = str(err) if err else (state.get("last_error") if not state.get("connected") else "")
        self.error_lbl.config(text=msg or "")
        self.on_state_change(state)

    def show_near_tray(self) -> None:
        self.root.update_idletasks()
        w = max(300, self.root.winfo_reqwidth())
        h = max(250, self.root.winfo_reqheight())
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = sw - w - 16
        y = sh - h - 60
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        self._visible = True

    def hide(self) -> None:
        self._visible = False
        self.root.withdraw()

    def toggle(self) -> None:
        if self._visible:
            self.hide()
        else:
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
            pystray.MenuItem("Ligar (Acordar)", lambda: flyout.root.after(0, lambda: flyout._run_action(runner.client.power_on()))),
            pystray.MenuItem("Desligar", lambda: flyout.root.after(0, lambda: flyout._run_action(runner.client.power_off()))),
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
