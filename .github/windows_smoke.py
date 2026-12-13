"""Run the menu's real background actions only on an ephemeral GitHub Windows machine."""

import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch
from urllib.request import urlopen


def main():
    if sys.platform != "win32" or os.getenv("RUNNER_ENVIRONMENT") != "github-hosted":
        raise SystemExit("Only for GitHub-hosted Windows runners.")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import windows_setup as launcher

    original = launcher.definition

    def offline(service, sid):
        job = original(service, sid)
        job.Actions.Item(1).Arguments += " --offline"
        return job

    if launcher.in_use():
        raise RuntimeError("Port already in use")
    try:
        with patch.object(launcher, "definition", offline), patch("webbrowser.open") as opened:
            launcher.background(True)
            opened.assert_called_once_with(launcher.ADDRESS)
        with urlopen(launcher.ADDRESS + "api/state", timeout=5) as res:
            state = json.load(res)
        if len(state["rows"]) < 3000 or state["bot"]["connected"] or not state["meta"]["offline"]:
            raise RuntimeError("Unexpected offline state")
        print("Scheduled startup OK", len(state["rows"]))
    finally:
        launcher.background(False)
    import socket
    for _ in range(20):
        with socket.socket() as sock:
            sock.settimeout(0.5)
            if sock.connect_ex(("127.0.0.1", 18626)) != 0:
                return
        time.sleep(0.5)
    raise RuntimeError("Scheduled process still running")


if __name__ == "__main__":
    main()
