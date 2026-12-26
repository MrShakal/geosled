"""One-click launcher for GeoSled.

Run with pythonw.exe (no console):
    pythonw start.py

It reuses a running GeoSled server or starts one in the background, waits for
the health endpoint, and opens a chromeless Microsoft Edge app window. If Edge
is unavailable it falls back to the default browser.
"""
from __future__ import annotations

import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))
from geosled import config  # noqa: E402

HEALTH_TIMEOUT = 0.7
START_WAIT_SECONDS = 18


def _message(text: str, title: str = "ГеоСлед", error: bool = False) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10 if error else 0x40)
    except Exception:
        pass


def _log(text: str) -> None:
    try:
        config.LOG_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.LOG_DIR / "launcher.log", "a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except Exception:
        pass


def _health(port: int, timeout: float = HEALTH_TIMEOUT) -> dict | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            return data if data.get("app") == config.APP_ID else None
    except Exception:
        return None


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.35)
        return s.connect_ex(("127.0.0.1", port)) != 0


def _choose_port() -> tuple[int, bool]:
    """Return (port, already_running)."""
    for port in range(config.DEFAULT_PORT, config.DEFAULT_PORT + 16):
        if _health(port):
            return port, True
        if _port_free(port):
            return port, False
    raise RuntimeError("Не найден свободный локальный порт в диапазоне 8765–8780.")


def _spawn_server(port: int) -> subprocess.Popen:
    config.ensure_dirs()
    log_out = open(config.LOG_DIR / "server-console.log", "a", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env.setdefault("GEOSLED_DATA_DIR", str(config.DATA_DIR))
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen(
        [sys.executable, str(APP_DIR / "app.py"), "--port", str(port)],
        cwd=str(APP_DIR), env=env, stdin=subprocess.DEVNULL, stdout=log_out,
        stderr=subprocess.STDOUT, creationflags=flags, close_fds=True,
    )
    log_out.close()
    return proc


def _wait_health(port: int) -> dict | None:
    deadline = time.monotonic() + START_WAIT_SECONDS
    while time.monotonic() < deadline:
        health = _health(port, timeout=0.6)
        if health:
            return health
        time.sleep(0.25)
    return None


def _open_window(url: str, force_browser: bool = False) -> None:
    if not force_browser:
        edge = config.find_edge()
        if edge:
            try:
                subprocess.Popen(
                    [str(edge), f"--app={url}", "--window-size=1480,960",
                     "--disable-features=msEdgeTranslate,Translate", "--no-first-run",
                     "--no-default-browser-check"],
                    cwd=str(APP_DIR), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, close_fds=True,
                )
                return
            except OSError as exc:
                _log(f"Edge launch failed: {exc}")
    webbrowser.open(url)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    force_browser = "--browser" in argv
    try:
        config.ensure_dirs()
        port, running = _choose_port()
        url = f"http://127.0.0.1:{port}/"
        if not running:
            _log(f"starting server on port {port}")
            proc = _spawn_server(port)
            health = _wait_health(port)
            if not health:
                _log(f"server did not become healthy; exit={proc.poll()}")
                _message(
                    "Не удалось запустить локальный сервер ГеоСлед.\n\n"
                    f"Журнал: {config.LOG_DIR / 'geosled.log'}\n"
                    f"Запуск: {config.LOG_DIR / 'launcher.log'}\n\n"
                    "Попробуйте запустить start.py через Python из папки проекта.",
                    error=True,
                )
                return 1
        _log(f"opening {url} (reused={running})")
        _open_window(url, force_browser=force_browser)
        return 0
    except Exception as exc:
        _log(f"launcher failed: {exc!r}")
        _message(f"Не удалось открыть ГеоСлед:\n{exc}", error=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
