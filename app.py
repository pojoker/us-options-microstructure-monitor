#!/Users/jowang/miniconda3/bin/python3
"""Standalone US options dashboard and local JSON API."""
import argparse
import json
import logging
import os
import signal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from data_engine.service import DashboardService
from data_engine.storage import Storage

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
HOST = "127.0.0.1"
DEFAULT_PORT = 8788
STATIC = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/monitor.js": ("monitor.js", "text/javascript"),
    "/styles.css": ("styles.css", "text/css"),
    "/vendor/chart.umd.min.js": ("vendor/chart.umd.min.js", "text/javascript"),
    "/vendor/inter.woff2": ("vendor/inter.woff2", "font/woff2"),
    "/vendor/noto-sans-sc.woff2": ("vendor/noto-sans-sc.woff2", "font/woff2"),
}
LOG = logging.getLogger(__name__)


class Handler(BaseHTTPRequestHandler):
    def _send(self, body, kind, status=200):
        self.send_response(status)
        self.send_header("Content-Type", kind if kind.startswith("font/") else kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache" if kind == "application/json" else "max-age=0")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload, status=200):
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        self._send(body.encode(), "application/json", status)

    def _handle(self, action):
        try:
            self._json(action())
        except (ValueError, UnicodeError) as exc:
            self._json({"error": str(exc)}, 400)
        except Exception as exc:
            LOG.warning("Request %s failed: %s", self.path, exc)
            self._json({"error": "Unable to complete the request"}, 503)

    def do_GET(self):
        route = urlsplit(self.path).path
        if route == "/api/health":
            self._handle(self.server.service.health)
        elif route == "/api/dashboard":
            self._handle(self.server.service.dashboard)
        elif route == "/favicon.ico":
            self._send(b"", "image/x-icon", 204)
        elif route in STATIC:
            filename, kind = STATIC[route]
            self._send((WEB / filename).read_bytes(), kind)
        else:
            self._json({"error": "Not found"}, 404)

    def _read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Use Content-Type: application/json")
        length = int(self.headers.get("Content-Length", 0))
        if not 0 < length <= 16384:
            raise ValueError("Expected a JSON body up to 16 KiB")
        return json.loads(self.rfile.read(length))

    def do_POST(self):
        url = urlsplit(self.path)
        origin = self.headers.get("Origin")
        if origin is not None and origin != f'http://{self.headers.get("Host")}':
            self._json({"error": "Expected a same-origin request"}, 403)
        elif url.path == "/api/refresh":
            query = parse_qs(url.query)
            self._handle(lambda: self.server.service.refresh(
                include_chain=query.get("include_chain") == ["1"],
                sync_history=query.get("sync_history") == ["1"],
            ))
        elif url.path == "/api/override":
            self._handle(lambda: self.server.service.override(self._read_json()))
        else:
            self._json({"error": "Not found"}, 404)


def make_server(service, port=DEFAULT_PORT):
    server = ThreadingHTTPServer((HOST, port), Handler)
    server.service = service
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=os.environ.get("PORT", DEFAULT_PORT))
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    service = DashboardService(Storage(args.data_dir))

    def stop(_signal, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    with make_server(service, args.port) as server:
        print(f"US Options Monitor running at http://{HOST}:{server.server_port}", flush=True)
        service.start_background()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("US Options Monitor stopped.", flush=True)
        finally:
            service.stop.set()


if __name__ == "__main__":
    main()
