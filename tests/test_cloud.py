"""What happens on a cloud machine whose network settings only allow a few sites."""

import os
import socketserver
import subprocess
import sys
import threading

import pytest

from resourceful.registry import BLOCKED_EXIT


@pytest.fixture
def strict_proxy():
    class Refuse(socketserver.StreamRequestHandler):
        def handle(self):
            while self.rfile.readline().strip():
                pass
            self.wfile.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Refuse) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_address[1]}"
        server.shutdown()


@pytest.mark.parametrize(
    ("name", "param"),
    [
        ("read_page", "url=https://blocked.example"),
        ("screenshot_page", "url=https://blocked.example"),
        ("download_video", "url=https://streamable.com/moo"),
        ("find_icons", "query=rocket"),
    ],
)
def test_the_network_setting_is_named_as_the_cause(strict_proxy, tmp_path, name, param):
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env |= {"HTTPS_PROXY": strict_proxy, "https_proxy": strict_proxy}
    done = subprocess.run(
        [sys.executable, "-m", "resourceful", "use", name, param, "--dir", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", env=env, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == BLOCKED_EXIT, done.stderr
    assert "set Network access to Full" in done.stderr
