"""
BLACKOUT GUI Bridge Server
A minimal HTTP server (stdlib only, no Flask) that exposes the BOP client
over a simple JSON API so the HTML GUI can talk to the backend.

Run:   python gui_server.py
Then open http://localhost:7777 in your browser.
"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

# Make sure we can import the project modules
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config
from bop_common import BopError
from client import BopClient, describe

# ─────────────────────────── BOP helper ────────────────────────────

def bop_request(command, arg="", host=None, port=None, mode="keep"):
    """Run one BOP command and return a dict ready for JSON."""
    client = BopClient(
        host=host or config.PROXY_HOST,
        port=port or config.PROXY_PORT,
        keep_alive=(mode == "keep"),
        connect_timeout=config.CONNECT_TIMEOUT,
        read_timeout=config.READ_TIMEOUT,
        retries=config.MAX_RETRIES,
    )
    try:
        resp = client.request(command, arg)
        body_text = ""
        if resp.body:
            if b"\x00" in resp.body[:512]:
                body_text = "<binary data, %d bytes>" % len(resp.body)
            else:
                body_text = resp.body.decode("utf-8", "replace")

        return {
            "ok": resp.ok,
            "code": resp.code,
            "name": resp.name,
            "source": resp.headers.get("Source", ""),
            "freshness": resp.headers.get("Freshness", ""),
            "category": resp.headers.get("Category", ""),
            "maxAge": resp.headers.get("Max-Age", ""),
            "length": resp.headers.get("Length", "0"),
            "elapsed_ms": round(resp.elapsed * 1000, 2),
            "connect_ms": round(resp.connect_time * 1000, 2),
            "new_connection": resp.new_connection,
            "bytes_sent": resp.bytes_sent,
            "bytes_received": resp.bytes_received,
            "body": body_text,
            "stale": resp.stale,
            "command": resp.command,
            "arg": resp.arg,
        }
    except BopError as e:
        return {"ok": False, "error": str(e), "code": 0, "name": "ERROR"}
    except Exception as e:
        return {"ok": False, "error": str(e), "code": 0, "name": "ERROR"}
    finally:
        client.close()


# ─────────────────────────── HTTP handler ──────────────────────────

class GUIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # silence default access log

    def _send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, mime):
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        def qp(key, default=""):
            v = qs.get(key, [default])
            return v[0] if v else default

        # ── Serve GUI files ──
        if path == "/" or path == "/index.html":
            gui_path = os.path.join(HERE, "blackout_gui.html")
            if os.path.exists(gui_path):
                self._send_file(gui_path, "text/html; charset=utf-8")
            else:
                self.send_error(404, "GUI file not found")
            return

        # ── API routes ──
        if path == "/api/get":
            item = qp("item")
            host = qp("host") or None
            port_s = qp("port")
            port = int(port_s) if port_s else None
            mode = qp("mode", "keep")
            result = bop_request("GET", item, host, port, mode)
            self._send_json(result)
            return

        if path == "/api/list":
            category = qp("category", "")
            host = qp("host") or None
            port_s = qp("port")
            port = int(port_s) if port_s else None
            result = bop_request("LIST", category, host, port)
            # Parse the tab-separated body into structured rows
            if result.get("ok") and result.get("body"):
                rows = []
                for line in result["body"].strip().splitlines():
                    parts = line.split("\t")
                    if len(parts) >= 2:
                        rows.append({
                            "name": parts[0],
                            "category": parts[1],
                            "extra": parts[2] if len(parts) > 2 else ""
                        })
                result["items"] = rows
            self._send_json(result)
            return

        if path == "/api/pin":
            item = qp("item")
            host = qp("host") or None
            port_s = qp("port")
            port = int(port_s) if port_s else None
            result = bop_request("PIN", item, host, port)
            self._send_json(result)
            return

        if path == "/api/check":
            item = qp("item")
            host = qp("host") or None
            port_s = qp("port")
            port = int(port_s) if port_s else None
            result = bop_request("CHECK", item, host, port)
            self._send_json(result)
            return

        if path == "/api/stats":
            host = qp("host") or None
            port_s = qp("port")
            port = int(port_s) if port_s else None
            result = bop_request("STATS", "", host, port)
            # Parse key=value body
            if result.get("ok") and result.get("body"):
                stats = {}
                for line in result["body"].strip().splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        stats[k.strip()] = v.strip()
                result["stats"] = stats
            self._send_json(result)
            return

        if path == "/api/config":
            self._send_json({
                "proxy_host": config.PROXY_HOST,
                "proxy_port": config.PROXY_PORT,
                "origin_host": config.ORIGIN_HOST,
                "origin_port": config.ORIGIN_TCP_PORT,
                "connect_timeout": config.CONNECT_TIMEOUT,
                "read_timeout": config.READ_TIMEOUT,
                "max_retries": config.MAX_RETRIES,
            })
            return

        self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        body_raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(body_raw) if body_raw else {}
        except Exception:
            payload = {}

        host = payload.get("host") or None
        port = payload.get("port") or None
        mode = payload.get("mode", "keep")

        if path == "/api/get":
            result = bop_request("GET", payload.get("item", ""), host, port, mode)
            self._send_json(result)
            return

        if path == "/api/pin":
            result = bop_request("PIN", payload.get("item", ""), host, port)
            self._send_json(result)
            return

        if path == "/api/check":
            result = bop_request("CHECK", payload.get("item", ""), host, port)
            self._send_json(result)
            return

        self.send_error(404)


# ─────────────────────────── entry point ───────────────────────────

if __name__ == "__main__":
    port = 7777
    server = HTTPServer(("0.0.0.0", port), GUIHandler)
    print("=" * 60)
    print("  BLACKOUT GUI Bridge running at http://localhost:%d" % port)
    print("  Proxy  → %s:%d" % (config.PROXY_HOST, config.PROXY_PORT))
    print("  Origin → %s:%d" % (config.ORIGIN_HOST, config.ORIGIN_TCP_PORT))
    print("  Press Ctrl+C to stop.")
    print("=" * 60)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nGUI server stopped.")

