"""pydeps.py as a program and its PyPI client against a loopback HTTP server."""

import http.server
import json
import subprocess
import sys
import threading

import pydeps
from conftest import PACKAGING


def test_the_json_api_is_read_over_http():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # the stdlib's handler naming
            body = json.dumps({"path": self.path}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/pypi/segno/1.6.6/json"
        assert pydeps._get_json(url) == {"path": "/pypi/segno/1.6.6/json"}
    finally:
        server.shutdown()


def test_the_program_explains_itself():
    done = subprocess.run(
        [sys.executable, str(PACKAGING / "flatpak/pydeps.py"), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0 and "--lock" in done.stdout and "flatpak-builder sources" in done.stdout


def test_the_real_lock_reads_and_pins_every_package_with_hashes():
    pins = pydeps.parse_lock((PACKAGING / "flatpak/requirements.txt").read_text())
    names = {pin.name for pin in pins}
    # What the receiver, its plugins and the TV app import at run time.
    assert {"aiohttp", "zeroconf", "cryptography", "dbus-next", "aiortc", "segno"} <= names
    assert all(pin.hashes for pin in pins)
    assert "pyside6" not in names  # from the PySide BaseApp, built against the runtime's Qt
    [ytdlp] = pydeps.parse_lock((PACKAGING / "yt-dlp/requirements.txt").read_text())
    assert ytdlp.name == "yt-dlp" and len(ytdlp.hashes) >= 1 and "yt-dlp" not in names
