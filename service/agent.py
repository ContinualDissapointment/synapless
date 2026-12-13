"""
Macro agent — runs the macro engine inside the user's desktop session.

Why: the Windows Service runs as SYSTEM in session 0, which is isolated from
the desktop. Keystrokes it injects (pynput/SendInput) and keyboard hooks it
installs never reach the user's apps, so macros silently did nothing when
synapless was installed as a service. The service now keeps lighting and the
REST API; this agent fetches the macro table from the API and plays macros.

    synapless agent            run in the foreground (Ctrl+C to stop)
    synapless agent install    start automatically at logon (Task Scheduler,
                               elevated so it can use kbfiltr.sys)
    synapless agent remove     undo `agent install`

Debug mode (`synapless debug`) already runs in the user's session and keeps
running macros in-process, so the agent is only needed with the service.
"""

import json
import logging
import logging.handlers
import os
import pathlib
import subprocess
import sys
import threading
import urllib.request

API_MACROS = "http://127.0.0.1:8083/api/v1/macros"
POLL_SECONDS = 2.0
TASK_NAME = "Synapless Macro Agent"

log = logging.getLogger("synapless.agent")


def _setup_logging() -> None:
    log_dir = pathlib.Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))) / "synapless"
    log_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-8s %(name)s: %(message)s",
        handlers=[
            logging.handlers.RotatingFileHandler(
                log_dir / "agent.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def _fetch_macros() -> dict | None:
    try:
        with urllib.request.urlopen(API_MACROS, timeout=3) as resp:
            return json.loads(resp.read().decode("utf-8")).get("macros", {})
    except Exception as exc:  # service not running yet, restarting, ...
        log.debug("Cannot reach service: %s", exc)
        return None


def _hide_console() -> None:
    """When started at logon from the console EXE, don't leave a window open."""
    if os.name == "nt":
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)  # SW_HIDE


def run(hidden: bool = False) -> None:
    _setup_logging()
    if hidden:
        _hide_console()

    from .macro_manager import MacroManager

    macros = MacroManager(persist=False)
    stop = threading.Event()

    def _sigint(*_):
        stop.set()

    import signal
    signal.signal(signal.SIGINT, _sigint)

    first = _fetch_macros()
    if first is not None:
        macros.replace_all(first)
    macros.start()
    log.info("Macro agent running (%d macro(s)); polling %s", len(first or {}), API_MACROS)

    reachable = first is not None
    while not stop.wait(POLL_SECONDS):
        table = _fetch_macros()
        if table is None:
            if reachable:
                log.warning("Service unreachable — keeping the last macro table")
            reachable = False
            continue
        if not reachable:
            log.info("Service reachable again")
        reachable = True
        if macros.replace_all(table):
            log.info("Macro table updated (%d macro(s))", len(table))

    macros.stop()
    log.info("Macro agent stopped")


def _agent_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" agent --hidden'
    # From source: use pythonw (no console) and run.py from the repo root.
    pyw = pathlib.Path(sys.executable).with_name("pythonw.exe")
    exe = pyw if pyw.exists() else pathlib.Path(sys.executable)
    run_py = pathlib.Path(__file__).resolve().parent.parent / "run.py"
    return f'"{exe}" "{run_py}" agent --hidden'


def install() -> bool:
    cmd = [
        "schtasks", "/Create", "/F",
        "/TN", TASK_NAME,
        "/SC", "ONLOGON",
        "/RL", "HIGHEST",   # elevated, so it can open \\.\SynaplessFilter
        "/TR", _agent_command(),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    print((r.stdout + r.stderr).strip())
    if r.returncode != 0:
        print("Run this from an Administrator prompt.")
        return False
    print(f'Installed. The agent starts at your next logon; to start it now: schtasks /Run /TN "{TASK_NAME}"')
    return True


def remove() -> bool:
    r = subprocess.run(["schtasks", "/Delete", "/F", "/TN", TASK_NAME],
                       capture_output=True, text=True)
    print((r.stdout + r.stderr).strip())
    return r.returncode == 0


def main(args: list[str]) -> int:
    if args and args[0] == "install":
        return 0 if install() else 1
    if args and args[0] == "remove":
        return 0 if remove() else 1
    run(hidden="--hidden" in args)
    return 0
