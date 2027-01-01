import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from PIL import Image

from resourceful.lib import net


def picture(seed: int, size=(800, 600), fmt="JPEG") -> bytes:
    """Smooth random picture: different seeds look different, the same seed looks the same."""
    import random

    rng = random.Random(seed)
    small = Image.new("RGB", (6, 6))
    small.putdata([tuple(rng.randrange(256) for _ in range(3)) for _ in range(36)])
    out = io.BytesIO()
    small.resize(size, Image.Resampling.BICUBIC).save(out, fmt)
    return out.getvalue()


@pytest.fixture
def site():
    """A local website. Add pages with site.pages[path] = (content_type, body)."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            kind, body = self.server.pages.get(self.path, (None, b""))
            missing = 403 if self.path in self.server.refused else 404
            self.send_response(200 if kind else missing)
            self.send_header("Content-Type", kind or "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args): ...

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.pages, server.refused = {}, set()
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("RESOURCEFUL_DIR", str(tmp_path / "out"))
    monkeypatch.setattr(net, "LOCAL_TOO", True)  # the tests' website is on this machine
    monkeypatch.delenv("RESOURCEFUL_COOKIES", raising=False)
