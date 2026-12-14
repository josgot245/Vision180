"""
Vision180 Launcher
==================

Kleine GUI zum Starten/Beenden des lokalen Servers. "Spielen" startet den
Server (falls nötig) und öffnet das Frontend im Browser.

Läuft mit dem eingebetteten Python aus dem Installer oder dem System-Python:
    python launcher.py
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tkinter as tk
import webbrowser
from tkinter import messagebox, ttk

ROOT = os.path.dirname(os.path.abspath(__file__))
PYTHON_EXE = sys.executable
LOG_PATH = os.path.join(ROOT, "vision180.log")


def autodarts_running() -> bool:
    if os.name != "nt":
        return False
    try:
        result = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq autodarts-desktop.exe"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return "autodarts-desktop.exe" in (result.stdout or "").lower()
    except Exception:
        return False


class Launcher(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Vision180")
        self.geometry("460x340")
        self.resizable(False, False)
        self.process: subprocess.Popen | None = None
        self._log_handle = None
        self._pending_open = False

        self._build_ui()
        self._refresh_status()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- UI ------------------------------------------------------------- #

    def _build_ui(self) -> None:
        frame = ttk.Frame(self, padding=18)
        frame.pack(fill="both", expand=True)

        title = ttk.Label(
            frame, text="Vision180", font=("Segoe UI", 20, "bold")
        )
        title.pack(anchor="w")
        ttk.Label(
            frame, text="Lokale Dart-Wertung mit Kamera-Erkennung",
            foreground="#666666",
        ).pack(anchor="w", pady=(0, 14))

        self.status_var = tk.StringVar(value="Server gestoppt")
        ttk.Label(frame, textvariable=self.status_var, font=("Segoe UI", 11)).pack(
            anchor="w", pady=(0, 12)
        )

        row = ttk.Frame(frame)
        row.pack(anchor="w", pady=(0, 8))
        ttk.Label(row, text="Port:").pack(side="left", padx=(0, 6))
        self.port_entry = ttk.Entry(row, width=8)
        self.port_entry.insert(0, "8000")
        self.port_entry.pack(side="left")

        self.no_vision_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            frame,
            text="Ohne Kamera-Erkennung starten (--no-vision)",
            variable=self.no_vision_var,
        ).pack(anchor="w", pady=(2, 4))
        if autodarts_running():
            ttk.Label(
                frame,
                text="autodarts läuft – Vision180 startet ohne Kamera.",
                foreground="#b7791f",
            ).pack(anchor="w")

        self.play_button = ttk.Button(
            frame, text="▶  Spielen", command=self._on_play
        )
        self.play_button.pack(fill="x", pady=(12, 8), ipady=8)

        button_row = ttk.Frame(frame)
        button_row.pack(fill="x")
        self.open_button = ttk.Button(
            button_row, text="Frontend öffnen", command=self._open_browser
        )
        self.open_button.pack(side="left", padx=(0, 8))
        self.stop_button = ttk.Button(
            button_row, text="Beenden", command=self._on_stop
        )
        self.stop_button.pack(side="left", padx=(0, 8))
        ttk.Button(
            button_row, text="Log anzeigen", command=self._show_log
        ).pack(side="left")

        ttk.Label(
            frame,
            text="Beim Schließen des Fensters wird der Server beendet.",
            foreground="#888888",
        ).pack(anchor="w", pady=(14, 0))

    # -- Status ---------------------------------------------------------- #

    def _port(self) -> int:
        try:
            return int(self.port_entry.get())
        except ValueError:
            return 8000

    def _port_open(self) -> bool:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(0.4)
        try:
            return sock.connect_ex(("127.0.0.1", self._port())) == 0
        finally:
            sock.close()

    def _refresh_status(self) -> None:
        if self.process is not None and self.process.poll() is not None:
            self._cleanup_process()
        running = self.process is not None and self.process.poll() is None
        external = running is False and self._port_open()
        if running:
            self.status_var.set(f"● Server läuft (Port {self._port()})")
        elif external:
            self.status_var.set(
                f"● Server läuft bereits auf Port {self._port()} (extern gestartet)"
            )
        else:
            self.status_var.set("○ Server gestoppt")
        self.play_button.config(
            text="▶  Spielen" if running or external else "▶  Spielen (Server starten)"
        )
        self.open_button.config(state="normal" if (running or external) else "disabled")
        self.stop_button.config(state="normal" if running else "disabled")
        if self._pending_open and (running or external):
            self._pending_open = False
            self._open_browser()
        self.after(1000, self._refresh_status)

    # -- Aktionen -------------------------------------------------------- #

    def _on_play(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self._open_browser()
            return
        if self._port_open():
            self._open_browser()
            return
        args = [
            PYTHON_EXE,
            os.path.join(ROOT, "run.py"),
            "--port",
            str(self._port()),
        ]
        if self.no_vision_var.get():
            args.append("--no-vision")
        try:
            self._log_handle = open(LOG_PATH, "ab")
            self.process = subprocess.Popen(
                args,
                cwd=ROOT,
                stdout=self._log_handle,
                stderr=self._log_handle,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Vision180", f"Server konnte nicht starten:\n{exc}")
            return
        self._pending_open = True

    def _open_browser(self) -> None:
        webbrowser.open(f"http://127.0.0.1:{self._port()}")

    def _on_stop(self) -> None:
        self._terminate()
        self.status_var.set("○ Server gestoppt")

    def _show_log(self) -> None:
        if os.path.exists(LOG_PATH):
            os.startfile(LOG_PATH)  # type: ignore[attr-defined]
        else:
            messagebox.showinfo("Vision180", "Noch keine Log-Datei vorhanden.")

    def _terminate(self) -> None:
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=5)
            except Exception:
                try:
                    self.process.kill()
                except Exception:
                    pass
        self._cleanup_process()

    def _cleanup_process(self) -> None:
        self.process = None
        if self._log_handle is not None:
            try:
                self._log_handle.close()
            except Exception:
                pass
            self._log_handle = None

    def _on_close(self) -> None:
        self._terminate()
        self.destroy()


def main() -> None:
    app = Launcher()
    app.mainloop()


if __name__ == "__main__":
    main()
