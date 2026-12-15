"""Quiet entrypoint for launching PulseDesktopApp via pythonw.exe on Windows login."""

from __future__ import annotations

from pulse.channels.tray import PulseDesktopApp


def main() -> None:
    PulseDesktopApp().run()


if __name__ == "__main__":
    main()
