"""
Self-test for the origin server.  Start the origin first, then:
    python test_origin.py --host <ORIGIN_IP> --port 8080
Uses raw sockets only. Every line should print PASS.
"""
import argparse, socket, sys, time

ap = argparse.ArgumentParser()
ap.add_argument("--host", required=True)
ap.add_argument("--port", type=int, default=8080)
ap.add_argument("--slow", action="store_true", help="also run the 5-second half-sent-request test")
A = ap.parse_args()
FAILS = []


def t(name, ok, detail=""):
    print("%s  %s %s" % ("PASS" if ok else "FAIL", name, detail))
    if not ok:
        FAILS.append(name)


def connect():
    s = socket.create_connection((A.host, A.port), timeout=8)
    return s


def read_resp(s):
    buf = b""
    while b"\r\n\r\n" not in buf:
        c = s.recv(4096)
        if not c:
            return None
        buf += c
    head, _, rest = buf.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    h = {k.strip().title(): v.strip() for k, v in (l.split(":", 1) for l in lines[1:])}
    n = int(h["Length"])
    while len(rest) < n:
        c = s.recv(65536)
        if not c:
            break
        rest += c
    parts = lines[0].split(None, 2)
    return int(parts[1]), parts[2], h, rest


def ask(s, text):
    s.sendall(text.encode())
    return read_resp(s)


def closed(s):
    s.settimeout(3)
    try:
        return s.recv(10) == b""
    except socket.timeout:
        return False
    except OSError:
        return True


s = connect()
code, name, h, body = ask(s, "GET hospital_directory.txt\r\nConnection: KEEP\r\n\r\n")
t("GET -> 200 LIVE", code == 200 and name == "LIVE")
t("GET headers (Category, Max-Age, Version, Source, Freshness)",
  all(k in h for k in ("Category", "Max-Age", "Version", "Source", "Freshness")) and
  h["Source"] == "ORIGIN" and h["Freshness"] == "FRESH", str({k: h[k] for k in ("Category", "Max-Age", "Version") if k in h}))
t("Length matches body", int(h["Length"]) == len(body) > 0)
ver = h["Version"]
t("same connection reused for a 2nd request (persistent)", ask(s, "LIST\r\n\r\n")[0] == 240)
code, _, h2, body = ask(s, "GET big_map.bin\r\n\r\n")
t("big binary file (~200 KB) delivered completely", code == 200 and len(body) == 204800 == int(h2["Length"]))
t("different categories give different Max-Age",
  ask(s, "GET flood_guide.txt\r\n\r\n")[2]["Max-Age"] != h["Max-Age"])
code, name, _, _ = ask(s, "GET nothing.txt\r\n\r\n")
t("missing item -> 404 and connection stays usable", code == 404 and ask(s, "LIST\r\n\r\n")[0] == 240)
code, name, _, body = ask(s, "CHECK hospital_directory.txt\r\nVersion: %s\r\n\r\n" % ver)
t("CHECK with current Version -> 230 UNCHANGED, no body", code == 230 and body == b"")
code, name, _, body = ask(s, "CHECK hospital_directory.txt\r\nVersion: 1\r\n\r\n")
t("CHECK with old Version -> 231 UPDATED with body", code == 231 and len(body) > 0)
code, _, _, body = ask(s, "LIST map\r\n\r\n")
t("LIST map filters by category", code == 240 and b"city_map.txt" in body and b"flood_guide.txt" not in body)
code, name, h, _ = ask(s, "BYE\r\n\r\n")
t("BYE -> 250 and server closes", code == 250 and h["Connection"] == "CLOSE" and closed(s))

s = connect()
code, _, h, _ = ask(s, "GET city_map.txt\r\nConnection: CLOSE\r\n\r\n")
t("Connection: CLOSE -> reply says CLOSE and server hangs up", code == 200 and h["Connection"] == "CLOSE" and closed(s))

for label, raw in (("unknown command", "HELLO world\r\n\r\n"),
                   ("path traversal", "GET ../origin_server.py\r\n\r\n"),
                   ("GET without name", "GET\r\n\r\n"),
                   ("bad header line", "GET city_map.txt\r\nnocolonhere\r\n\r\n"),
                   ("PIN (proxy-only command)", "PIN city_map.txt\r\n\r\n")):
    s = connect()
    r = ask(s, raw)
    t("%s -> 400 and connection closed" % label, r is not None and r[0] == 400 and closed(s))

s = connect(); s.sendall(b"GET hospital_dir"); s.close()
time.sleep(0.3)
s = connect(); t("server survives a half-sent request that disconnects", ask(s, "LIST\r\n\r\n")[0] == 240); s.close()

if A.slow:
    s = connect(); s.sendall(b"GET city_ma")
    s.settimeout(9)
    r = read_resp(s)
    t("half-sent request that stalls -> 400 after ~5 s", r is not None and r[0] == 400)
    s.close()

print("\n%s" % ("ALL TESTS PASSED" if not FAILS else "FAILED: %s" % FAILS))
sys.exit(1 if FAILS else 0)