"""
MOCK proxy + fake origin, ONLY for testing the client and rehearsing the failure demo
before the real proxy (Batool) and origin (Zainab) are ready.

    python mock_proxy.py --host 0.0.0.0 --port 9090 --max-age 10
Console commands while running:  down | up | bump <item> | stats | quit
"""
import argparse
import re
import socket
import sys
import threading
import time

from bop_common import (ConnectionClosed, ProtocolError, build_response, read_head,
                        COMMANDS)

NAME_RE = re.compile(r"^[A-Za-z0-9._\-]{1,128}$")


def default_items():
    return {
        "hospital_directory.txt": ("hospital", b"HOSPITAL DIRECTORY\nCity Hospital: 021-111-222\n" * 20),
        "city_map.txt": ("map", b"CITY MAP (ascii)\n" + b"#" * 800),
        "flood_guide.txt": ("guide", b"FLOOD GUIDE: move to higher ground.\n" * 10),
        "uncached_item.txt": ("shelter", b"SHELTER LIST: School A, School B\n"),
        "big_map.bin": ("map", bytes(range(256)) * 800),          # ~200 KB binary
    }


class MockProxy:
    def __init__(self, host="127.0.0.1", port=0, max_age=10, max_conns=50, delay=0.0,
                 log=lambda s: None):
        self.host, self.port, self.max_age = host, port, max_age
        self.max_conns, self.delay, self.log = max_conns, delay, log
        self.origin = {n: {"category": c, "data": d, "version": 1}
                       for n, (c, d) in default_items().items()}
        self.cache = {}
        self.origin_up = True
        self.lock = threading.Lock()
        self.active = 0
        self.conns = set()
        self.stats = dict(requests=0, hits=0, misses=0, stale_served=0,
                          origin_fetches=0, connections=0, bytes_sent=0)
        self.running = False
        self.server = None

    # ---------- server lifecycle ----------
    def start(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind((self.host, self.port))
        self.port = self.server.getsockname()[1]
        self.server.listen(64)
        self.server.settimeout(0.3)
        self.running = True
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self

    def stop(self):
        self.running = False
        self.drop_all()
        try:
            self.server.close()
        except OSError:
            pass

    def drop_all(self):
        """Close every client connection (simulates a proxy-side reset)."""
        with self.lock:
            conns = list(self.conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.close()
            except OSError:
                pass

    def _accept_loop(self):
        while self.running:
            try:
                conn, addr = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn, addr), daemon=True).start()

    # ---------- per connection ----------
    def _send(self, conn, data):
        try:
            conn.sendall(data)
            with self.lock:
                self.stats["bytes_sent"] += len(data)
            return True
        except OSError:
            return False

    def _handle(self, conn, addr):
        conn.settimeout(30)
        rfile = conn.makefile("rb")
        with self.lock:
            self.stats["connections"] += 1
            busy = self.active >= self.max_conns
            if not busy:
                self.active += 1
                self.conns.add(conn)
        if busy:
            try:
                # Consume the request before closing so Windows does not reset
                # the socket while the client is reading the BUSY response.
                read_head(rfile)
                self._send(conn, build_response(503, {"Connection": "CLOSE"}, b"service busy"))
            except (ConnectionClosed, ProtocolError, OSError):
                pass
            finally:
                try:
                    rfile.close()
                    conn.close()
                except OSError:
                    pass
            return
        try:
            while True:
                try:
                    first, hdrs, _ = read_head(rfile)
                except ConnectionClosed:
                    self.log("client %s disconnected" % (addr,))
                    break
                except ProtocolError as e:
                    self._send(conn, build_response(400, {"Connection": "CLOSE"}, str(e).encode()))
                    break
                except OSError:
                    break
                keep = hdrs.get("Connection", "KEEP").upper() != "CLOSE"
                code, headers, body, cmd = self._dispatch(first)
                if self.delay:
                    time.sleep(self.delay)
                if cmd == "BYE" or code == 400:
                    keep = False
                headers["Connection"] = "KEEP" if keep else "CLOSE"
                self.log("%s -> %d" % (first, code))
                if not self._send(conn, build_response(code, headers, body)):
                    break
                if not keep:
                    break
        finally:
            with self.lock:
                self.active -= 1
                self.conns.discard(conn)
            try:
                rfile.close()
                conn.close()
            except OSError:
                pass

    # ---------- BOP logic ----------
    def _fetch(self, name):
        item = self.origin[name]
        self.stats["origin_fetches"] += 1
        self.cache[name] = {"data": item["data"], "category": item["category"],
                            "fetched": time.time(), "version": item["version"]}
        return self.cache[name]

    def _hdrs(self, e, source, fresh):
        return {"Category": e["category"], "Max-Age": self.max_age,
                "Fetched-At": int(e["fetched"]), "Source": source, "Freshness": fresh}

    def _dispatch(self, first):
        parts = first.split(None, 1)
        cmd = parts[0].upper() if parts else ""
        arg = parts[1].strip() if len(parts) > 1 else ""
        with self.lock:
            self.stats["requests"] += 1
            if cmd not in COMMANDS:
                return 400, {}, b"unknown command", cmd
            if cmd in ("GET", "PIN", "CHECK") and not NAME_RE.match(arg):
                return 400, {}, b"missing or invalid item name", cmd
            if cmd == "BYE":
                return 250, {}, b"", cmd
            if cmd == "LIST":
                names = [n for n, i in self.origin.items() if not arg or i["category"] == arg]
                body = "".join("%s\t%s\t%s\n" % (n, self.origin[n]["category"],
                               "cached" if n in self.cache else "not-cached") for n in names)
                return 240, {}, body.encode(), cmd
            if cmd == "STATS":
                body = "".join("%s=%s\n" % kv for kv in self.stats.items())
                return 240, {}, body.encode(), cmd
            return self._item_command(cmd, arg)

    def _item_command(self, cmd, arg):
        entry = self.cache.get(arg)
        now = time.time()
        fresh = entry is not None and now - entry["fetched"] <= self.max_age
        if cmd == "GET":
            if fresh:
                self.stats["hits"] += 1
                return 210, self._hdrs(entry, "CACHE", "FRESH"), entry["data"], cmd
            self.stats["misses"] += 1
            return self._refresh_or_stale(entry, arg, cmd)
        if cmd == "PIN":
            if not self.origin_up:
                return 504, {}, b"origin down", cmd
            if arg not in self.origin:
                return 404, {}, b"item not found", cmd
            e = self._fetch(arg)
            return 220, self._hdrs(e, "ORIGIN", "FRESH"), b"", cmd
        # CHECK
        if not self.origin_up:
            if entry:
                self.stats["stale_served"] += 1
                return 211, self._hdrs(entry, "CACHE", "STALE"), b"", cmd
            return 504, {}, b"origin down and item not cached", cmd
        if arg not in self.origin:
            return 404, {}, b"item not found", cmd
        if entry and entry["version"] == self.origin[arg]["version"]:
            entry["fetched"] = now
            return 230, self._hdrs(entry, "ORIGIN", "FRESH"), b"", cmd
        e = self._fetch(arg)
        return 231, self._hdrs(e, "ORIGIN", "FRESH"), e["data"], cmd

    def _refresh_or_stale(self, entry, arg, cmd):
        if self.origin_up:
            if arg not in self.origin:
                return 404, {}, b"item not found", cmd
            e = self._fetch(arg)
            return 200, self._hdrs(e, "ORIGIN", "FRESH"), e["data"], cmd
        if entry:
            self.stats["stale_served"] += 1
            return 211, self._hdrs(entry, "CACHE", "STALE"), entry["data"], cmd
        return 504, {}, b"origin down and item not cached", cmd


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9090)
    ap.add_argument("--max-age", type=int, default=10)
    a = ap.parse_args()
    mp = MockProxy(a.host, a.port, a.max_age,
                   log=lambda s: print("[mock %s] %s" % (time.strftime("%H:%M:%S"), s))).start()
    print("Mock proxy on %s:%d  max-age=%ds. Commands: down | up | bump <item> | stats | quit"
          % (a.host, mp.port, a.max_age))
    try:
        for line in sys.stdin:
            w = line.split()
            if not w:
                continue
            if w[0] == "down":
                mp.origin_up = False
                print("origin is now DOWN")
            elif w[0] == "up":
                mp.origin_up = True
                print("origin is now UP")
            elif w[0] == "bump" and len(w) > 1 and w[1] in mp.origin:
                mp.origin[w[1]]["version"] += 1
                print("origin version bumped")
            elif w[0] == "stats":
                print(mp.stats)
            elif w[0] == "quit":
                break
    except KeyboardInterrupt:
        pass
    mp.stop()


if __name__ == "__main__":
    main()
