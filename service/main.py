"""Entry point for `synapless` CLI command (defined in pyproject.toml)."""

import sys

try:
    from .daemon import debug_run, _WIN32_AVAILABLE
except ImportError:
    from service.daemon import debug_run, _WIN32_AVAILABLE

USAGE = """\
synapless — Razer peripheral control without Synapse

Usage:
  synapless debug               Run in foreground (Ctrl+C to stop)
  synapless install             Install as Windows Service
  synapless start               Start Windows Service
  synapless stop                Stop Windows Service
  synapless remove              Remove Windows Service

  synapless agent               Run macros in this desktop session (needed with
                                the service; debug mode runs macros itself)
  synapless agent install       Start the agent automatically at logon (admin)
  synapless agent remove        Stop starting it at logon

  synapless driver status       Show kbfiltr.sys install state
  synapless driver testsign     Enable test-signing (admin, reboot)
  synapless driver install      Install the macro filter driver (admin)
  synapless driver uninstall    Remove it (admin)
  synapless driver clearflag    Clear a failed-start flag, then replug
"""


def main() -> None:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(USAGE)
        return

    if args[0] == "debug":
        debug_run()
        return

    if args[0] == "agent":
        try:
            from . import agent
        except ImportError:
            from service import agent
        sys.exit(agent.main(args[1:]))

    if args[0] == "driver":
        # Previously documented but missing: "driver" fell through to the
        # service command parser, so EXE users could not install the driver.
        try:
            from . import driver_install
        except ImportError:
            from service import driver_install
        sys.argv = [sys.argv[0]] + args[1:]
        driver_install.main()
        return

    if _WIN32_AVAILABLE:
        import win32serviceutil
        from .daemon import OpenRazerService
        sys.argv = [sys.argv[0]] + args
        win32serviceutil.HandleCommandLine(OpenRazerService)
    else:
        print("pywin32 not installed. Only 'debug' mode is available.")
        print("Install: pip install pywin32")
        sys.exit(1)


if __name__ == "__main__":
    main()
