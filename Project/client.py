"""
BLACKOUT client (Host: client machine).  Raw sockets only.

Examples:
    python client.py get hospital_directory.txt
    python client.py get city_map.txt --save
    python client.py --mode close get city_map.txt --repeat 5 --csv logs/results.csv
    python client.py list
    python client.py pin flood_guide.txt
    python client.py check hospital_directory.txt
    python client.py stats
    python client.py shell
"""
import argparse
import csv
import os
import re
import socket
import statistics
import sys
import time

import config
from bop_common import (BopError, ConnectionClosed, ConnectionFailed, ProtocolError,
                        ResponseTimeout, build_request, read_response, COMMANDS)

ARG_RE = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")   # item / category names


class Response:
    def __init__(self, command, arg, code, name, headers, body, elapsed,
                 connect_time, new_connection, bytes_sent, bytes_received):
        self.command, self.arg = command, arg
        self.code, self.name, self.headers, self.body = code, name, headers, body
        self.elapsed = elapsed                  # seconds, includes connect time
        self.connect_time = connect_time        # seconds, 0 if connection reused
        self.new_connection = new_connection
        self.bytes_sent, self.bytes_received = bytes_sent, bytes_received

    @property
    def ok(self):
        return 200 <= self.code < 300

    @property
    def stale(self):
        return self.code == 211 or self.headers.get("Freshness") == "STALE"


class BopClient:
    def __init__(self, host=None, port=None, keep_alive=True, connect_timeout=None,
                 read_timeout=None, retries=None, retry_delay=None):
        self.host = host or config.PROXY_HOST
        self.port = port or config.PROXY_PORT
        self.keep_alive = keep_alive
        self.connect_timeout = connect_timeout or config.CONNECT_TIMEOUT
        self.read_timeout = read_timeout or config.READ_TIMEOUT
        self.retries = retries if retries is not None else config.MAX_RETRIES
        self.retry_delay = retry_delay if retry_delay is not None else config.RETRY_DELAY
        self.sock = None
        self.rfile = None

    # ---------- connection handling ----------
    def _connect_with_retry(self):
        last = None
        attempts = max(1, self.retries)
        for i in range(1, attempts + 1):
            try:
                s = socket.create_connection((self.host, self.port), timeout=self.connect_timeout)
                s.settimeout(self.read_timeout)
                s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.sock, self.rfile = s, s.makefile("rb")
                return
            except OSError as e:
                last = e
                if i < attempts:
                    time.sleep(self.retry_delay)
        raise ConnectionFailed(
            "Cannot reach proxy at %s:%d after %d attempt(s): %s. Check that the proxy "
            "is running, the IP is correct and the firewall allows the port."
            % (self.host, self.port, attempts, last))

    def close(self):
        for obj in (self.rfile, self.sock):
            try:
                if obj:
                    obj.close()
            except OSError:
                pass
        self.sock = self.rfile = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- one request / response ----------
    def request(self, command, arg=""):
        command = command.upper()
        if command not in COMMANDS:
            raise ValueError("unknown command %r" % command)
        if command in ("GET", "PIN", "CHECK") and not arg:
            raise ValueError("%s needs an item name" % command)
        if arg and (not ARG_RE.match(arg) or ".." in arg):
            raise ValueError("invalid name %r (use letters, digits, . _ - only)" % arg)
        payload = build_request(command, arg,
                                {"Connection": "KEEP" if self.keep_alive else "CLOSE"})
        t0 = time.perf_counter()
        for attempt in (1, 2):
            reused = self.sock is not None
            new_conn, connect_time = False, 0.0
            try:
                if not reused:
                    c0 = time.perf_counter()
                    self._connect_with_retry()
                    connect_time = time.perf_counter() - c0
                    new_conn = True
                self.sock.sendall(payload)
                code, name, headers, body, nrecv = read_response(self.rfile)
                break
            except (ConnectionClosed, BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError) as e:
                self.close()
                if reused and attempt == 1:
                    continue            # stale persistent connection: reconnect once
                raise ConnectionFailed("connection lost: %s" % e)
            except (socket.timeout, TimeoutError):
                self.close()
                raise ResponseTimeout("no response within %.1f s" % self.read_timeout)
            except ConnectionFailed:
                self.close()
                raise
            except ProtocolError:
                self.close()
                raise
            except OSError as e:
                self.close()
                raise ConnectionFailed("network error: %s" % e)
        elapsed = time.perf_counter() - t0
        if (not self.keep_alive or headers.get("Connection", "").upper() == "CLOSE"
                or command == "BYE"):
            self.close()
        return Response(command, arg, code, name, headers, body, elapsed,
                        connect_time, new_conn, len(payload), nrecv)


# ====================== presentation helpers ======================
def describe(resp):
    h = resp.headers
    bits = ["Source=%s" % h["Source"] if "Source" in h else None,
            "Freshness=%s" % h["Freshness"] if "Freshness" in h else None,
            "Category=%s" % h["Category"] if "Category" in h else None,
            "Max-Age=%s" % h["Max-Age"] if "Max-Age" in h else None,
            "Length=%s" % h.get("Length", "0")]
    return "  ".join(b for b in bits if b)


def print_response(resp, show_body=True, save=False):
    arg = (" " + resp.arg) if resp.arg else ""
    print(">> %s%s" % (resp.command, arg))
    print("<< %d %s   %s" % (resp.code, resp.name, describe(resp)))
    conn = "new connection (connect %.1f ms)" % (resp.connect_time * 1000) \
        if resp.new_connection else "reused connection"
    print("   time=%.2f ms, %s, bytes sent=%d received=%d"
          % (resp.elapsed * 1000, conn, resp.bytes_sent, resp.bytes_received))
    if resp.stale:
        print("   WARNING: this copy is EXPIRED and may be outdated (origin unreachable).")
    if resp.code >= 400:
        print("   ERROR: %s" % (resp.body.decode("utf-8", "replace").strip() or resp.name))
        return
    if save and resp.command in ("GET",) and resp.arg and resp.body:
        os.makedirs(config.DOWNLOAD_DIR, exist_ok=True)
        path = os.path.join(config.DOWNLOAD_DIR, os.path.basename(resp.arg))
        with open(path, "wb") as f:
            f.write(resp.body)
        print("   saved to %s" % path)
    elif show_body and resp.body:
        if b"\x00" in resp.body[:1024]:
            print("   <binary data, %d bytes>" % len(resp.body))
        else:
            text = resp.body.decode("utf-8", "replace")
            print("   " + text[:300].replace("\n", "\n   ") + ("..." if len(text) > 300 else ""))


def append_csv(path, mode, run, resp):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["timestamp", "mode", "command", "item", "run", "code", "source",
                        "freshness", "elapsed_ms", "connect_ms", "bytes_sent",
                        "bytes_received", "new_connection"])
        w.writerow([time.strftime("%Y-%m-%d %H:%M:%S"), mode, resp.command, resp.arg, run,
                    resp.code, resp.headers.get("Source", ""), resp.headers.get("Freshness", ""),
                    "%.3f" % (resp.elapsed * 1000), "%.3f" % (resp.connect_time * 1000),
                    resp.bytes_sent, resp.bytes_received, int(resp.new_connection)])


def run_repeated(client, command, arg, repeat, csv_path, mode):
    times = []
    for i in range(1, repeat + 1):
        r = client.request(command, arg)
        times.append(r.elapsed * 1000)
        print("run %d: %d %s  %.2f ms  %s" % (i, r.code, r.name, r.elapsed * 1000,
              "(new connection)" if r.new_connection else "(reused)"))
        if csv_path:
            append_csv(csv_path, mode, i, r)
    sd = statistics.stdev(times) if len(times) > 1 else 0.0
    print("mean=%.2f ms  std dev=%.2f ms  min=%.2f  max=%.2f  (n=%d)"
          % (statistics.mean(times), sd, min(times), max(times), len(times)))


# ============================ shell ============================
HELP = ("Commands: get <item> | save <item> | list [category] | pin <item> | check <item> |\n"
        "          stats | mode keep|close | bye | quit | help")


def shell(client):
    print("BLACKOUT client shell -> %s:%d   (type 'help')" % (client.host, client.port))
    while True:
        try:
            line = input("bop> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        parts = line.split(None, 1)
        cmd, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
        if cmd in ("quit", "exit"):
            break
        if cmd == "help":
            print(HELP)
            continue
        if cmd == "mode":
            if arg in ("keep", "close"):
                client.keep_alive = arg == "keep"
                if not client.keep_alive:
                    client.close()
                print("mode = %s" % arg)
            else:
                print("usage: mode keep|close")
            continue
        real = "GET" if cmd == "save" else cmd.upper()
        if real not in COMMANDS:
            print("unknown command; type 'help'")
            continue
        try:
            print_response(client.request(real, arg), save=(cmd == "save"))
        except (ValueError, BopError) as e:
            print("error: %s" % e)
    client.close()


# ============================== CLI ==============================
def main(argv=None):
    p = argparse.ArgumentParser(description="BLACKOUT BOP client")
    p.add_argument("--host", default=config.PROXY_HOST)
    p.add_argument("--port", type=int, default=config.PROXY_PORT)
    p.add_argument("--mode", choices=["keep", "close"], default="keep",
                   help="keep = persistent connection, close = new connection per request")
    p.add_argument("--timeout", type=float, default=config.READ_TIMEOUT)
    p.add_argument("--retries", type=int, default=config.MAX_RETRIES)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("get", "pin", "check"):
        sp = sub.add_parser(name)
        sp.add_argument("item")
        sp.add_argument("--repeat", type=int, default=1)
        sp.add_argument("--csv", default=None, help="append timing rows to this CSV file")
        sp.add_argument("--quiet", action="store_true", help="do not print the body")
        if name == "get":
            sp.add_argument("--save", action="store_true", help="save body in downloads/")
    sp = sub.add_parser("list")
    sp.add_argument("category", nargs="?", default="")
    sub.add_parser("stats")
    sub.add_parser("bye")
    sub.add_parser("shell")
    a = p.parse_args(argv)

    client = BopClient(a.host, a.port, keep_alive=(a.mode == "keep"),
                       read_timeout=a.timeout, retries=a.retries)
    try:
        if a.cmd == "shell":
            shell(client)
            return 0
        command = a.cmd.upper()
        arg = getattr(a, "item", None) or getattr(a, "category", "") or ""
        if getattr(a, "repeat", 1) > 1:
            run_repeated(client, command, arg, a.repeat, a.csv, a.mode)
            return 0
        resp = client.request(command, arg)
        print_response(resp, show_body=not getattr(a, "quiet", False),
                       save=getattr(a, "save", False))
        if getattr(a, "csv", None):
            append_csv(a.csv, a.mode, 1, resp)
        return 0 if resp.ok else 1
    except ValueError as e:
        print("error: %s" % e)
        return 2
    except BopError as e:
        print("ERROR: %s" % e)
        return 2
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main())
