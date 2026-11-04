"""
Self-test for the client. Runs entirely on this laptop against the mock proxy.
    python run_tests.py
All tests should print PASS. (127.0.0.1 is fine here: this is a unit test, not the demo.)
"""
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import config
from bop_common import ProtocolError, build_response, read_head
from client import BopClient, ConnectionFailed, ResponseTimeout
from mock_proxy import MockProxy

FAILS = []


def t(name, cond, detail=""):
    print("%s  %s %s" % ("PASS" if cond else "FAIL", name, detail))
    if not cond:
        FAILS.append(name)


def expect_raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    except Exception as e:
        print("   got %r instead" % e)
        return False
    return False


def main():
    mp = MockProxy("127.0.0.1", 0, max_age=2).start()
    H, P = "127.0.0.1", mp.port

    # --- basic commands ---
    c = BopClient(H, P, keep_alive=True)
    r = c.request("GET", "city_map.txt")
    t("GET miss -> 200 LIVE from ORIGIN", r.code == 200 and r.headers["Source"] == "ORIGIN"
      and r.headers["Freshness"] == "FRESH" and r.new_connection)
    r = c.request("GET", "city_map.txt")
    t("GET hit -> 210 CACHED, connection reused", r.code == 210 and r.headers["Source"] == "CACHE"
      and not r.new_connection and r.connect_time == 0)
    t("body length matches Length header", len(r.body) == int(r.headers["Length"]) > 0)
    r = c.request("GET", "big_map.bin")
    t("large binary body (~200 KB) read completely", len(r.body) == 256 * 800 and r.body[:3] == b"\x00\x01\x02")
    r = c.request("GET", "nothing.txt")
    t("missing item -> 404", r.code == 404 and not r.ok)
    r = c.request("PIN", "flood_guide.txt")
    t("PIN -> 220 PINNED", r.code == 220)
    r = c.request("GET", "flood_guide.txt")
    t("pinned item then served from cache (210)", r.code == 210)
    r = c.request("CHECK", "flood_guide.txt")
    t("CHECK unchanged -> 230", r.code == 230)
    mp.origin["flood_guide.txt"]["version"] += 1
    r = c.request("CHECK", "flood_guide.txt")
    t("CHECK after origin change -> 231 with body", r.code == 231 and len(r.body) > 0)
    r = c.request("LIST")
    t("LIST -> 240 with items", r.code == 240 and b"city_map.txt" in r.body)
    r = c.request("LIST", "map")
    t("LIST map filters by category", b"city_map.txt" in r.body and b"flood_guide.txt" not in r.body)
    r = c.request("STATS")
    t("STATS -> 240 key=value", r.code == 240 and b"requests=" in r.body)

    # --- staleness / failure ---
    time.sleep(2.3)
    mp.origin_up = False
    r = c.request("GET", "city_map.txt")
    t("origin down + expired -> 211 STALE flagged", r.code == 211 and r.stale
      and r.headers["Freshness"] == "STALE" and len(r.body) > 0)
    r = c.request("GET", "uncached_item.txt")
    t("origin down + not cached -> 504", r.code == 504)
    mp.origin_up = True

    # --- BYE ---
    r = c.request("BYE")
    t("BYE -> 250 and connection closed", r.code == 250 and c.sock is None)

    # --- non-persistent mode ---
    c2 = BopClient(H, P, keep_alive=False)
    r1 = c2.request("GET", "city_map.txt")
    r2 = c2.request("GET", "city_map.txt")
    t("non-persistent: every request opens a new connection", r1.new_connection and r2.new_connection
      and c2.sock is None and r2.connect_time > 0)

    # --- persistent connection survives server-side drop (transparent reconnect) ---
    c3 = BopClient(H, P, keep_alive=True)
    c3.request("GET", "city_map.txt")
    mp.drop_all()
    time.sleep(0.2)
    r = c3.request("GET", "city_map.txt")
    t("stale persistent connection -> client reconnects transparently", r.ok and r.new_connection)
    c3.close()

    # --- input validation (client side) ---
    cv = BopClient(H, P)
    t("rejects '..' in names", expect_raises(ValueError, lambda: cv.request("GET", "../etc/passwd")))
    t("rejects spaces/newlines in names",
      expect_raises(ValueError, lambda: cv.request("GET", "a b\r\nX: y")))
    t("GET without item rejected", expect_raises(ValueError, lambda: cv.request("GET", "")))
    t("unknown command rejected", expect_raises(ValueError, lambda: cv.request("DELETE", "x")))

    # --- connection failure ---
    t0 = time.time()
    t("unreachable port -> ConnectionFailed after retries",
      expect_raises(ConnectionFailed, lambda: BopClient(H, 1, retries=3, retry_delay=0.2).request("LIST")))
    t("retries take time (>=0.4 s for 3 attempts)", time.time() - t0 >= 0.4)

    # --- read timeout (server accepts but never answers) ---
    dead = socket.socket()
    dead.bind((H, 0))
    dead.listen(1)
    ok = expect_raises(ResponseTimeout,
                       lambda: BopClient(H, dead.getsockname()[1], read_timeout=0.5, retries=1).request("LIST"))
    t("silent server -> ResponseTimeout", ok)
    dead.close()

    # --- garbage / truncated replies from server ---
    def fake_server(payload):
        s = socket.socket()
        s.bind((H, 0))
        s.listen(1)

        def run():
            conn, _ = s.accept()
            conn.recv(4096)
            conn.sendall(payload)
            conn.close()
            s.close()
        threading.Thread(target=run, daemon=True).start()
        return s.getsockname()[1]

    port = fake_server(b"HTTP/1.1 200 OK\r\n\r\nhello")
    t("non-BOP reply -> ProtocolError",
      expect_raises(ProtocolError, lambda: BopClient(H, port, retries=1).request("LIST")))
    port = fake_server(build_response(200, {"Source": "ORIGIN"}, b"0123456789")[:-4])
    t("truncated body -> error (no hang, no partial data)",
      expect_raises((ConnectionFailed, ProtocolError), lambda: BopClient(H, port, retries=1).request("LIST")))

    # --- proxy robustness against bad clients (mock) ---
    s = socket.create_connection((H, P), timeout=2)
    s.sendall(b"GET city_ma")
    s.close()
    time.sleep(0.2)
    t("proxy survives half-sent request", BopClient(H, P).request("LIST").code == 240)

    # --- busy ---
    mp2 = MockProxy("127.0.0.1", 0, max_conns=1).start()
    hold = BopClient(H, mp2.port)
    hold.request("LIST")
    r = BopClient(H, mp2.port, keep_alive=False).request("LIST")
    t("connection limit -> 503 BUSY", r.code == 503)
    hold.close()
    mp2.stop()

    # --- CLI + CSV ---
    tmp = tempfile.mkdtemp()
    env = dict(os.environ)
    base = [sys.executable, "client.py", "--host", H, "--port", str(P)]
    out = subprocess.run(base + ["get", "city_map.txt", "--save"], cwd=os.getcwd(), env=env,
                         capture_output=True, text=True)
    t("CLI get --save works (exit 0)", out.returncode == 0 and os.path.exists("downloads/city_map.txt"),
      out.stdout.strip().splitlines()[1] if out.stdout else out.stderr)
    csvp = os.path.join(tmp, "r.csv")
    out = subprocess.run(base + ["--mode", "close", "get", "city_map.txt", "--repeat", "5", "--csv", csvp,
                                 "--quiet"], capture_output=True, text=True)
    rows = open(csvp).read().strip().splitlines() if os.path.exists(csvp) else []
    t("CLI --repeat 5 prints mean/SD and writes 5 CSV rows",
      "mean=" in out.stdout and len(rows) == 6, out.stdout.strip().splitlines()[-1] if out.stdout else out.stderr)
    out = subprocess.run(base + ["get", "nothing.txt"], capture_output=True, text=True)
    t("CLI exit code 1 on 404", out.returncode == 1)
    out = subprocess.run([sys.executable, "client.py", "--host", H, "--port", "1", "--retries", "1",
                          "get", "x.txt"], capture_output=True, text=True)
    t("CLI exit code 2 + clear message when proxy unreachable",
      out.returncode == 2 and "Cannot reach proxy" in out.stdout)
    out = subprocess.run(base + ["shell"], input="get city_map.txt\nlist\nbogus\nquit\n",
                         capture_output=True, text=True)
    t("CLI shell works", ("<< 200 LIVE" in out.stdout or "<< 210 CACHED" in out.stdout)
      and "<< 240 OK" in out.stdout and "unknown command" in out.stdout)

    shutil.rmtree(tmp, ignore_errors=True)
    mp.stop()
    print("\n%s" % ("ALL TESTS PASSED" if not FAILS else "FAILED: %s" % FAILS))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
