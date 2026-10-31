"""
BLACKOUT failure demonstration (R7).  Every step is logged to logs/failure_demo.log.

REAL demo (3 hosts): run on the client machine, follow the prompts:
    python failure_demo.py
REHEARSAL on one laptop (uses the mock proxy, 127.0.0.1, only for practice):
    python failure_demo.py --mock
Options: --wait N  seconds to wait for the cache to expire (default: Max-Age + 1)
"""
import argparse
import os
import socket
import sys
import time

import config
from bop_common import build_request, read_response
from client import BopClient, BopError, ConnectionFailed

RESULTS = []
LOG = None


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    print(line)
    if LOG:
        LOG.write(line + "\n")
        LOG.flush()


def check(name, ok, detail=""):
    RESULTS.append((name, ok))
    log("%s  %s %s" % ("PASS" if ok else "FAIL", name, ("- " + detail) if detail else ""))
    return ok


def raw_exchange(host, port, data, read_reply=True, close_early=False):
    """Send raw bytes, optionally read one response. Used for abnormal clients."""
    s = socket.create_connection((host, port), timeout=config.CONNECT_TIMEOUT)
    s.settimeout(config.READ_TIMEOUT)
    try:
        s.sendall(data)
        if close_early or not read_reply:
            return None
        rfile = s.makefile("rb")
        return read_response(rfile)
    finally:
        try:
            s.close()
        except OSError:
            pass


def get(host, port, item):
    with BopClient(host, port, keep_alive=False, retries=1) as c:
        return c.request("GET", item)


class Controller:
    """Switches the origin off/on: automatic in --mock mode, manual (prompt) otherwise."""
    def __init__(self, mock):
        self.mock = mock

    def origin(self, up):
        if self.mock:
            self.mock.origin_up = up
            log("(mock) origin is now %s" % ("UP" if up else "DOWN"))
        else:
            msg = "START the origin server again" if up else "STOP the origin server now (Ctrl+C on the origin host)"
            input("\n>>> %s, then press Enter... " % msg)
            log("operator confirmed: origin %s" % ("started" if up else "stopped"))


def run(host, port, ctl, wait_override):
    item, uncached, missing = config.DEMO_ITEM, config.DEMO_UNCACHED, config.DEMO_MISSING
    log("=== BLACKOUT failure demo against proxy %s:%d ===" % (host, port))

    # 1. proxy unreachable when client starts
    log("--- Scenario 1: proxy unreachable when the client starts ---")
    try:
        with BopClient(host, 1, retries=2, retry_delay=0.5) as c:
            c.request("GET", item)
        check("S1 unreachable proxy is reported cleanly", False, "no error was raised")
    except ConnectionFailed as e:
        check("S1 unreachable proxy is reported cleanly (retried, clear message)", True, str(e)[:110])

    # 2. warm the cache while origin is up
    log("--- Scenario 2: warm the cache while the origin is up ---")
    r = get(host, port, item)
    check("S2 GET %s while origin up gives 200 or 210" % item, r.code in (200, 210),
          "%d %s Source=%s" % (r.code, r.name, r.headers.get("Source")))
    max_age = int(r.headers.get("Max-Age", "10") or 10)
    r = get(host, port, missing)
    check("S2b missing item gives 404 NOT_FOUND while origin is up", r.code == 404,
          "%d %s" % (r.code, r.name))

    # 3. origin down, cached item
    log("--- Scenario 3: origin goes down, cached item requested ---")
    ctl.origin(False)
    r = get(host, port, item)
    check("S3a cached item is still served (210 fresh or 211 stale)", r.code in (210, 211),
          "%d %s Freshness=%s" % (r.code, r.name, r.headers.get("Freshness")))
    wait = wait_override if wait_override is not None else max_age + 1
    log("waiting %d s so the cached copy expires..." % wait)
    time.sleep(wait)
    r = get(host, port, item)
    check("S3b expired copy is served and flagged STALE (211)",
          r.code == 211 and r.headers.get("Freshness") == "STALE",
          "%d %s Freshness=%s" % (r.code, r.name, r.headers.get("Freshness")))

    # 4. origin down, item never cached
    log("--- Scenario 4: origin down, item that was never cached ---")
    r = get(host, port, uncached)
    check("S4 uncached item gives 504 ORIGIN_DOWN", r.code == 504, "%d %s" % (r.code, r.name))

    # 5. abnormal clients
    log("--- Scenario 5: clients that misbehave ---")
    try:
        raw_exchange(host, port, b"GET hospital_dir", close_early=True)       # half a request line
        raw_exchange(host, port, build_request("GET", item, {"Connection": "KEEP"}),
                     close_early=True)                                          # never reads the reply
        r = BopClient(host, port, keep_alive=False, retries=1).request("LIST")
        check("S5 proxy survives clients that disconnect mid-exchange (LIST still 240)",
              r.code == 240, "%d %s" % (r.code, r.name))
    except BopError as e:
        check("S5 proxy survives clients that disconnect mid-exchange", False, str(e))
    try:
        code, name, _, _, _ = raw_exchange(host, port, b"HELLO world\r\n\r\n")
        check("S5b malformed request gives 400 BAD_REQUEST", code == 400, "%d %s" % (code, name))
    except (BopError, OSError) as e:
        check("S5b malformed request gives 400 BAD_REQUEST", False, str(e))

    # 6. recovery
    log("--- Scenario 6: origin recovers ---")
    ctl.origin(True)
    r = get(host, port, item)
    check("S6 after recovery the stale copy is refreshed (200 LIVE, FRESH)",
          r.code == 200 and r.headers.get("Freshness") == "FRESH",
          "%d %s Source=%s" % (r.code, r.name, r.headers.get("Source")))

    passed = sum(1 for _, ok in RESULTS if ok)
    log("=== SUMMARY: %d / %d checks passed ===" % (passed, len(RESULTS)))
    for name, ok in RESULTS:
        log("   [%s] %s" % ("PASS" if ok else "FAIL", name))
    return 0 if passed == len(RESULTS) else 1


def main():
    global LOG
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=config.PROXY_HOST)
    ap.add_argument("--port", type=int, default=config.PROXY_PORT)
    ap.add_argument("--mock", action="store_true", help="rehearse with the built-in mock proxy")
    ap.add_argument("--wait", type=int, default=None)
    a = ap.parse_args()
    os.makedirs(config.LOG_DIR, exist_ok=True)
    LOG = open(os.path.join(config.LOG_DIR, "failure_demo.log"), "a", encoding="utf-8")
    mock = None
    host, port = a.host, a.port
    if a.mock:
        from mock_proxy import MockProxy
        mock = MockProxy("127.0.0.1", 0, max_age=3).start()
        host, port = "127.0.0.1", mock.port
        log("MOCK MODE (rehearsal only, not valid evidence for the three-host demo)")
    try:
        return run(host, port, Controller(mock), a.wait)
    finally:
        if mock:
            mock.stop()
        LOG.close()


if __name__ == "__main__":
    sys.exit(main())
