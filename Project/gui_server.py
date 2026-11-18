"""
BLACKOUT GUI Bridge Server
Stdlib-only HTTP bridge that exposes the BOP client as JSON for the HTML GUI.

Run:   python gui_server.py
Open:  http://localhost:7777
"""
import json
import os
import statistics
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config
from bop_common import BopError
from client import BopClient


def _decode_body(body):
    if not body:
        return ""
    if b"\x00" in body[:512]:
        return "<binary data, %d bytes>" % len(body)
    return body.decode("utf-8", "replace")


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
            "body": _decode_body(resp.body),
            "stale": resp.stale,
            "command": resp.command,
            "arg": resp.arg,
            "headers": dict(resp.headers),
        }
    except BopError as e:
        return {"ok": False, "error": str(e), "code": 0, "name": "ERROR"}
    except Exception as e:
        return {"ok": False, "error": str(e), "code": 0, "name": "ERROR"}
    finally:
        client.close()


def parse_stats_body(body):
    """Accept both 'key: value' and 'key=value' lines from STATS."""
    stats = {}
    for line in (body or "").strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if ":" in line:
            key, value = line.split(":", 1)
        elif "=" in line:
            key, value = line.split("=", 1)
        else:
            continue
        stats[key.strip()] = value.strip()
    return stats


def parse_list_body(body):
    rows = []
    for line in (body or "").strip().splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            rows.append({
                "name": parts[0],
                "category": parts[1],
                "extra": parts[2] if len(parts) > 2 else "",
            })
        elif len(parts) == 1 and parts[0].strip():
            rows.append({"name": parts[0].strip(), "category": "", "extra": ""})
    return rows


def run_benchmark(item, repeats, host=None, port=None, mode="keep"):
    repeats = max(1, min(int(repeats or 5), 50))
    client = BopClient(
        host=host or config.PROXY_HOST,
        port=port or config.PROXY_PORT,
        keep_alive=(mode == "keep"),
        connect_timeout=config.CONNECT_TIMEOUT,
        read_timeout=config.READ_TIMEOUT,
        retries=config.MAX_RETRIES,
    )
    runs = []
    try:
        for i in range(1, repeats + 1):
            try:
                resp = client.request("GET", item)
                runs.append({
                    "run": i,
                    "ok": resp.ok,
                    "code": resp.code,
                    "name": resp.name,
                    "source": resp.headers.get("Source", ""),
                    "freshness": resp.headers.get("Freshness", ""),
                    "elapsed_ms": round(resp.elapsed * 1000, 2),
                    "connect_ms": round(resp.connect_time * 1000, 2),
                    "new_connection": resp.new_connection,
                    "bytes_received": resp.bytes_received,
                })
            except BopError as e:
                runs.append({
                    "run": i,
                    "ok": False,
                    "code": 0,
                    "name": "ERROR",
                    "error": str(e),
                    "elapsed_ms": None,
                })
                break
    finally:
        client.close()

    times = [r["elapsed_ms"] for r in runs if r.get("elapsed_ms") is not None]
    summary = {
        "count": len(times),
        "mean_ms": round(statistics.mean(times), 2) if times else None,
        "stdev_ms": round(statistics.stdev(times), 2) if len(times) > 1 else 0.0,
        "min_ms": round(min(times), 2) if times else None,
        "max_ms": round(max(times), 2) if times else None,
    }
    return {"ok": bool(times), "item": item, "mode": mode, "runs": runs, "summary": summary}


class GUIHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, data, status=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path, mime):
        with open(path, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def _qp(self, qs, key, default=""):
        values = qs.get(key, [default])
        return values[0] if values else default

    def _endpoint_args(self, qs=None, payload=None):
        qs = qs or {}
        payload = payload or {}
        host = payload.get("host") or self._qp(qs, "host") or None
        port_raw = payload.get("port") or self._qp(qs, "port") or None
        port = int(port_raw) if port_raw not in (None, "") else None
        mode = payload.get("mode") or self._qp(qs, "mode", "keep") or "keep"
        return host, port, mode

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path in ("/", "/index.html"):
            gui_path = os.path.join(HERE, "blackout_gui.html")
            if os.path.exists(gui_path):
                self._send_file(gui_path, "text/html; charset=utf-8")
            else:
                self.send_error(404, "GUI file not found")
            return

        host, port, mode = self._endpoint_args(qs=qs)

        if path == "/api/get":
            self._send_json(bop_request("GET", self._qp(qs, "item"), host, port, mode))
            return

        if path == "/api/list":
            result = bop_request("LIST", self._qp(qs, "category", ""), host, port, mode)
            if result.get("ok"):
                result["items"] = parse_list_body(result.get("body", ""))
            self._send_json(result)
            return

        if path == "/api/pin":
            self._send_json(bop_request("PIN", self._qp(qs, "item"), host, port, mode))
            return

        if path == "/api/check":
            self._send_json(bop_request("CHECK", self._qp(qs, "item"), host, port, mode))
            return

        if path == "/api/stats":
            result = bop_request("STATS", "", host, port, mode)
            if result.get("ok"):
                result["stats"] = parse_stats_body(result.get("body", ""))
            self._send_json(result)
            return

        if path == "/api/bye":
            self._send_json(bop_request("BYE", "", host, port, "close"))
            return

        if path == "/api/bench":
            item = self._qp(qs, "item", config.DEMO_ITEM)
            repeats = self._qp(qs, "repeats", "8")
            self._send_json(run_benchmark(item, repeats, host, port, mode))
            return

        if path == "/api/health":
            started = time.perf_counter()
            probe = bop_request("STATS", "", host, port, mode)
            self._send_json({
                "ok": bool(probe.get("ok")),
                "proxy_reachable": bool(probe.get("ok")),
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
                "proxy": {
                    "host": host or config.PROXY_HOST,
                    "port": port or config.PROXY_PORT,
                },
                "probe": probe,
            })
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
                "demo_item": config.DEMO_ITEM,
                "commands": ["GET", "LIST", "PIN", "CHECK", "STATS", "BYE"],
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

        host, port, mode = self._endpoint_args(payload=payload)

        if path == "/api/get":
            self._send_json(bop_request("GET", payload.get("item", ""), host, port, mode))
            return
        if path == "/api/list":
            result = bop_request("LIST", payload.get("category", ""), host, port, mode)
            if result.get("ok"):
                result["items"] = parse_list_body(result.get("body", ""))
            self._send_json(result)
            return
        if path == "/api/pin":
            self._send_json(bop_request("PIN", payload.get("item", ""), host, port, mode))
            return
        if path == "/api/check":
            self._send_json(bop_request("CHECK", payload.get("item", ""), host, port, mode))
            return
        if path == "/api/stats":
            result = bop_request("STATS", "", host, port, mode)
            if result.get("ok"):
                result["stats"] = parse_stats_body(result.get("body", ""))
            self._send_json(result)
            return
        if path == "/api/bye":
            self._send_json(bop_request("BYE", "", host, port, "close"))
            return
        if path == "/api/bench":
            self._send_json(run_benchmark(
                payload.get("item", config.DEMO_ITEM),
                payload.get("repeats", 8),
                host, port, mode,
            ))
            return

        self.send_error(404)


if __name__ == "__main__":
    port = int(os.environ.get("BOP_GUI_PORT", "7777"))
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
