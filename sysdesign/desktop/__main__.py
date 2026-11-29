"""Desktop app: python -m sysdesign.desktop [--debug]"""

import argparse
import socket
from pathlib import Path

import webview

from .api import DesktopApi

UI = Path(__file__).parent / "ui" / "index.html"


def main() -> None:
    ap = argparse.ArgumentParser(description="System Design Mentor desktop app")
    ap.add_argument("--debug", action="store_true", help="enable the web inspector")
    args = ap.parse_args()

    api = DesktopApi()
    window = webview.create_window("System Design Mentor", url=str(UI), js_api=api,
                                   width=1320, height=860, min_size=(960, 620), background_color="#0f1115")
    api._window = window
    # Pick a free port for pywebview's local file server, so a second copy of the app
    # (or anything else on the default port) can't break this one.
    webview.start(debug=args.debug, private_mode=False, http_port=_free_port())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


if __name__ == "__main__":
    main()
