"""
BLACKOUT origin server  (Host: origin machine)         Author: Zainab
Speaks BOP/1.0 over raw sockets (TCP 8080) and sends a UDP heartbeat "PING <seq>" every second.

Run:   python origin_server.py --proxy-host <PROXY_IP>
Files are served from ./resources next to this script.

Commands handled : GET <item> | LIST [category] | CHECK <item> (+ "Version:" header) | BYE
Anything else    : 400 BAD_REQUEST (the connection is closed so both sides resynchronise)
"""
import argparse
import os
import re
import socket
import threading
import time

VERSION = "BOP/1.0"
STATUS = {200: "LIVE", 230: "UNCHANGED", 231: "UPDATED", 240: "OK", 250: "BYE",
          400: "BAD_REQUEST", 404: "NOT_FOUND", 503: "BUSY"}

HERE = os.path.dirname(os.path.abspath(__file__))
RESOURCES = os.path.join(HERE, "resources")
LOG_FILE = os.path.join(HERE, "logs", "origin.log")

# ---- content rules: category decides how long a cache may keep the item (Max-Age, seconds)
CATEGORY_OF = {"hospital_directory.txt": "hospital", "city_map.txt": "map",
               "big_map.bin": "map", "flood_guide.txt": "guide",
               "uncached_item.txt": "shelter"}
MAX_AGE = {"hospital": 20, "map": 60, "guide": 120, "shelter": 30}   # beds change fast, guides do not
DEFAULT_CATEGORY, DEFAULT_MAX_AGE = "general", 60

NAME_RE = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")      # same rule as the client
MAX_HEADER_BYTES = 16384
PARTIAL_TIMEOUT = 5      # seconds allowed to finish a request once its first byte arrived

active = 0
lock = threading.Lock()


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ------------------------------------------------------------------ wire format
def build_response(code, headers=None, body=b""):
    h = {"Length": len(body)}
    h.update(headers or {})
    head = "%s %d %s\r\n" % (VERSION, code, STATUS[code])
    head += "".join("%s: %s\r\n" % kv for kv in h.items()) + "\r\n"
    return head.encode("utf-8") + body


class BadRequest(Exception):
    pass


class PeerClosed(Exception):
    pass


class IdleTimeout(Exception):
    pass


def read_request(conn, buf, idle):
    """Collect bytes until the blank line that ends the headers.
    Returns (first_line, headers, leftover_bytes)."""
    while b"\r\n\r\n" not in buf:
        conn.settimeout(PARTIAL_TIMEOUT if buf else idle)
        try:
            chunk = conn.recv(4096)
        except socket.timeout:
            if buf:
                raise BadRequest("incomplete request (timed out)")
            raise IdleTimeout()
        if not chunk:
            if buf:
                raise BadRequest("half-sent request (peer closed)")
            raise PeerClosed()
        buf += chunk
        if len(buf) > MAX_HEADER_BYTES:
            raise BadRequest("header too large")
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", "replace").split("\r\n")
    if not lines[0].strip():
        raise BadRequest("empty request")
    headers = {}
    for raw in lines[1:]:
        if ":" not in raw:
            raise BadRequest("bad header line")
        k, v = raw.split(":", 1)
        headers[k.strip().title()] = v.strip()
    return lines[0], headers, rest


# ------------------------------------------------------------------ BOP logic
def item_path(name):
    p = os.path.join(RESOURCES, name)
    return p if os.path.isfile(p) else None


def item_headers(name, path):
    cat = CATEGORY_OF.get(name, DEFAULT_CATEGORY)
    return {"Category": cat, "Max-Age": MAX_AGE.get(cat, DEFAULT_MAX_AGE),
            "Version": int(os.path.getmtime(path)),          # Version = modification time
            "Fetched-At": int(time.time()), "Source": "ORIGIN", "Freshness": "FRESH"}


def dispatch(first, hdrs):
    """Returns (code, headers, body, command). Raises BadRequest for malformed input."""
    parts = first.split(None, 1)
    cmd = parts[0].upper()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "BYE":
        return 250, {}, b"", cmd
    if cmd == "LIST":
        if arg and not NAME_RE.match(arg):
            raise BadRequest("invalid category")
        rows = []
        for n in sorted(os.listdir(RESOURCES)):
            p = os.path.join(RESOURCES, n)
            cat = CATEGORY_OF.get(n, DEFAULT_CATEGORY)
            if os.path.isfile(p) and (not arg or cat == arg):
                rows.append("%s\t%s\t%d\n" % (n, cat, os.path.getsize(p)))
        return 240, {"Source": "ORIGIN"}, "".join(rows).encode(), cmd
    if cmd in ("GET", "CHECK"):
        if not NAME_RE.match(arg) or ".." in arg:
            raise BadRequest("missing or invalid item name")
        path = item_path(arg)
        if path is None:
            return 404, {}, b"item not found", cmd
        h = item_headers(arg, path)
        if cmd == "CHECK" and hdrs.get("Version", "") == str(h["Version"]):
            return 230, h, b"", cmd                          # proxy's copy is still current
        with open(path, "rb") as f:
            body = f.read()
        return (200 if cmd == "GET" else 231), h, body, cmd
    raise BadRequest("unsupported command %r" % cmd[:20])


# ------------------------------------------------------------------ one client
def handle(conn, addr, idle, busy):
    global active
    who = "%s:%d" % addr
    buf = b""
    try:
        if busy:
            try:
                read_request(conn, b"", PARTIAL_TIMEOUT)   # read it first so Windows does not reset us
            except Exception:
                pass
            conn.sendall(build_response(503, {"Connection": "CLOSE"}, b"service busy"))
            log("%s refused -> 503 BUSY" % who)
            return
        while True:
            try:
                first, hdrs, buf = read_request(conn, buf, idle)
            except PeerClosed:
                log("%s closed the connection" % who)
                return
            except IdleTimeout:
                log("%s idle for %ds -> connection closed" % (who, idle))
                return
            except BadRequest as e:
                try:
                    conn.sendall(build_response(400, {"Connection": "CLOSE"}, str(e).encode()))
                except OSError:
                    pass
                log("%s bad request (%s) -> 400" % (who, e))
                return
            keep = hdrs.get("Connection", "KEEP").upper() != "CLOSE"
            try:
                code, headers, body, cmd = dispatch(first, hdrs)
            except BadRequest as e:
                conn.sendall(build_response(400, {"Connection": "CLOSE"}, str(e).encode()))
                log("%s '%s' -> 400 (%s)" % (who, first[:40], e))
                return
            if cmd == "BYE":
                keep = False
            headers["Connection"] = "KEEP" if keep else "CLOSE"
            conn.sendall(build_response(code, headers, body))
            log("%s %s -> %d %s (%d bytes, %s)" % (who, first[:60], code, STATUS[code], len(body),
                                                   "keep" if keep else "close"))
            if not keep:
                return
    except OSError as e:                      # client vanished mid-reply etc.: never crash
        log("%s connection error: %s" % (who, e))
    except Exception as e:                    # any bug: log it, keep the server alive
        log("%s INTERNAL ERROR: %r" % (who, e))
    finally:
        try:
            conn.close()
        except OSError:
            pass
        if not busy:
            with lock:
                active -= 1


# ------------------------------------------------------------------ heartbeat
def heartbeat(host, port, interval):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    seq, failing = 0, False
    log("heartbeat: sending 'PING <seq>' to %s:%d every %ss" % (host, port, interval))
    while True:
        seq += 1
        try:
            s.sendto(("PING %d" % seq).encode(), (host, port))
            if failing or seq == 1:
                log("heartbeat: sending ok (seq %d)" % seq)
            failing = False
        except OSError as e:
            if not failing:
                log("heartbeat: cannot send (%s)" % e)
            failing = True
        time.sleep(interval)


# ------------------------------------------------------------------ main
def main():
    global active
    ap = argparse.ArgumentParser(description="BLACKOUT origin server")
    ap.add_argument("--port", type=int, default=int(os.environ.get("BOP_ORIGIN_PORT", 8080)))
    ap.add_argument("--proxy-host", default=os.environ.get("BOP_PROXY_HOST", "192.168.1.20"))
    ap.add_argument("--udp-port", type=int, default=8081, help="proxy's heartbeat port")
    ap.add_argument("--max-conns", type=int, default=50)
    ap.add_argument("--idle", type=int, default=30, help="close idle persistent connections after N s")
    ap.add_argument("--no-heartbeat", action="store_true")
    a = ap.parse_args()

    os.makedirs(RESOURCES, exist_ok=True)
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    if not a.no_heartbeat:
        threading.Thread(target=heartbeat, args=(a.proxy_host, a.udp_port, 1), daemon=True).start()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", a.port))
    srv.listen(64)
    log("origin listening on TCP %d, serving %s (max %d connections)" % (a.port, RESOURCES, a.max_conns))
    while True:
        conn, addr = srv.accept()
        with lock:
            busy = active >= a.max_conns
            if not busy:
                active += 1
        threading.Thread(target=handle, args=(conn, addr, a.idle, busy), daemon=True).start()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("origin stopped")