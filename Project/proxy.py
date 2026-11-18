"""

Implemented BOP command:
    GET <name>    200 LIVE / 210 CACHED / 211 STALE / 404 / 503 / 504
    LIST          240 OK   (items held in the cache)
    PIN <name>    220 PINNED (preload an item from the origin and protect it)
    CHECK <name>  230 UNCHANGED / 231 UPDATED (revalidate against the origin)
    STATS         240 OK   (counters, useful for the sustainability analysis)
    BYE           250 BYE  (clean close)
    anything else 400 BAD_REQUEST

Features:
  * persistent (Connection: KEEP) and non-persistent (Connection: CLOSE) modes
  * per-item metadata: Category, Max-Age, Fetched-At, Source, Freshness
  * UDP heartbeat listener; 3 missed heartbeats => origin marked DOWN
  * concurrent clients, connection limit (503 BUSY), one origin fetch per item
    even when several clients miss on it at the same instant
  * timestamped log file (logs/proxy.log) as evidence for the failure tests

"""
import json
import os
import re
import socket
import threading
import time

import config
from bop_common import (COMMANDS, STATUS_NAMES, ConnectionClosed, ProtocolError,
                        build_request, build_response, read_body, read_head,
                        read_response)


def cfg(name, default):
    """Read an optional setting from config.py, falling back to a default."""
    return getattr(config, name, default)


HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, config.CACHE_DIR)
LOG_DIR = os.path.join(HERE, cfg("LOG_DIR", "logs"))
LOG_FILE = os.path.join(LOG_DIR, "proxy.log")
META_FILE = os.path.join(HERE, "cache_meta.json")   # kept outside the cache dir

NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

DEFAULT_MAX_AGE = cfg("DEFAULT_MAX_AGE", 60)          # seconds, if origin sends none
MAX_CONNECTIONS = cfg("MAX_CONNECTIONS", 50)          # beyond this => 503 BUSY
IDLE_TIMEOUT = cfg("IDLE_TIMEOUT", 30)                # idle persistent connection
MAX_CACHE_ITEMS = cfg("MAX_CACHE_ITEMS", 200)         # unpinned items evicted first
CONNECT_TIMEOUT = cfg("CONNECT_TIMEOUT", 3.0)
READ_TIMEOUT = cfg("READ_TIMEOUT", 5.0)
DOWN_AFTER = cfg("HEARTBEAT_INTERVAL", 1) * cfg("MAX_MISSED_PINGS", 3)

# ---------------------------------------------------------------- shared state
state_lock = threading.Lock()      # heartbeat state, counters, connection count
cache_lock = threading.RLock()     # cache files + metadata
log_lock = threading.Lock()
name_locks = {}
name_locks_guard = threading.Lock()

origin_is_down = False
last_heartbeat_time = time.time()
active_connections = 0
START_TIME = time.time()
meta = {}                          # name -> {category, max_age, fetched_at, pinned}
stats = {
    "requests": 0,
    "cache_hits": 0,
    "cache_misses": 0,
    "stale_served": 0,
    "origin_fetches": 0,
    "origin_failures": 0,
    "bytes_from_cache": 0,
    "bytes_from_origin": 0,
    "busy_rejections": 0,
}


def log(message):
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    with log_lock:
        print(line, flush=True)
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass


def bump(key, amount=1):
    with state_lock:
        stats[key] += amount


# UDP heartbeat
def udp_heartbeat_listener():
    global origin_is_down, last_heartbeat_time
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp_sock:
        udp_sock.bind(("0.0.0.0", config.ORIGIN_UDP_PORT))
        log("[*] Proxy listening for heartbeat on UDP %d" % config.ORIGIN_UDP_PORT)
        while True:
            try:
                data, _ = udp_sock.recvfrom(1024)
            except OSError as exc:
                log("[!] Heartbeat socket error: %s" % exc)
                time.sleep(0.5)
                continue
            if data.startswith(b"PING "):
                with state_lock:
                    last_heartbeat_time = time.time()
                    came_back = origin_is_down
                    origin_is_down = False
                if came_back:
                    log("[ALERT] Origin is BACK ONLINE!")


def check_heartbeat_timeout():
    global origin_is_down
    while True:
        time.sleep(1)
        with state_lock:
            timed_out = time.time() - last_heartbeat_time > DOWN_AFTER
            went_down = timed_out and not origin_is_down
            if went_down:
                origin_is_down = True
        if went_down:
            log("[ALERT] Heartbeats missed. Origin is DOWN; serving cached items.")


def is_origin_down():
    with state_lock:
        return origin_is_down


#  cache layer
def cache_path(name):
    if not name or name.startswith(".") or not NAME_RE.fullmatch(name):
        return None
    return os.path.join(CACHE_DIR, name)


def name_lock(name):
    with name_locks_guard:
        return name_locks.setdefault(name, threading.Lock())


def iso(timestamp):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(timestamp))


def parse_max_age(value, default):
    try:
        number = int(value)
        return number if number >= 0 else default
    except (TypeError, ValueError):
        return default


def load_meta():
    global meta
    try:
        with open(META_FILE, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        meta = {k: v for k, v in data.items() if isinstance(v, dict)}
    except (OSError, ValueError):
        meta = {}


def save_meta():
    """Caller must hold cache_lock."""
    tmp = META_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(meta, handle)
        os.replace(tmp, META_FILE)
    except OSError as exc:
        log("[!] Cannot save cache metadata: %s" % exc)


def make_info(headers, old=None, pinned=None):
    old = old or {}
    return {
        "category": headers.get("Category") or old.get("category", "unknown"),
        "max_age": parse_max_age(headers.get("Max-Age"),
                                 old.get("max_age", DEFAULT_MAX_AGE)),
        "fetched_at": time.time(),
        "pinned": old.get("pinned", False) if pinned is None else pinned,
    }


def read_entry(name):
    """Return (body, info) for a cached item, or None."""
    path = cache_path(name)
    with cache_lock:
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "rb") as handle:
                body = handle.read()
        except OSError:
            return None
        info = meta.get(name)
        if info is None:            # file placed in the cache folder by hand
            info = {"category": "unknown", "max_age": DEFAULT_MAX_AGE,
                    "fetched_at": os.path.getmtime(path), "pinned": False}
        return body, dict(info)


def evict_if_needed():
    """Caller must hold cache_lock. Drops the oldest unpinned items."""
    excess = len(meta) - MAX_CACHE_ITEMS
    if excess <= 0:
        return
    victims = sorted((n for n, i in meta.items() if not i.get("pinned")),
                     key=lambda n: meta[n].get("fetched_at", 0))[:excess]
    for victim in victims:
        try:
            os.remove(os.path.join(CACHE_DIR, victim))
        except OSError:
            pass
        meta.pop(victim, None)
        log("[*] Evicted %s from cache" % victim)


def store_entry(name, body, info):
    """Write body + metadata atomically. Raises OSError on failure."""
    path = cache_path(name)
    tmp = os.path.join(CACHE_DIR, ".tmp-%d-%s" % (threading.get_ident(), name))
    with cache_lock:
        try:
            with open(tmp, "wb") as handle:
                handle.write(body)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        meta[name] = info
        evict_if_needed()
        save_meta()


def is_fresh(info):
    return time.time() - info["fetched_at"] <= info["max_age"]


def content_headers(info, source, fresh):
    return {
        "Category": info["category"],
        "Max-Age": info["max_age"],
        "Fetched-At": iso(info["fetched_at"]),
        "Source": source,
        "Freshness": "FRESH" if fresh else "STALE",
    }


#  origin
def fetch_from_origin(name):
    """Return (code, headers, body), or None when the origin cannot be reached."""
    bump("origin_fetches")
    try:
        with socket.create_connection(
                (config.ORIGIN_HOST, config.ORIGIN_TCP_PORT),
                timeout=CONNECT_TIMEOUT) as origin:
            origin.settimeout(READ_TIMEOUT)
            origin_file = origin.makefile("rb")
            try:
                origin.sendall(build_request("GET", name, {"Connection": "CLOSE"}))
                code, _, headers, body, _ = read_response(origin_file)
            finally:
                origin_file.close()
    except (OSError, ProtocolError) as exc:
        bump("origin_failures")
        log("[!] Failed to fetch %s from Origin: %s" % (name, exc))
        return None
    bump("bytes_from_origin", len(body))
    return code, headers, body


def origin_error(code, body):
    """Map a non-200 origin answer to a response the proxy may forward."""
    if code in (404, 503):
        return code, {}, body or STATUS_NAMES[code].encode("ascii")
    return 504, {}, b"Origin returned an unexpected response"


def serve_cached(body, info, code, fresh):
    bump("bytes_from_cache", len(body))
    return code, content_headers(info, "CACHE", fresh), body


#  commands
def do_get(name):
    with name_lock(name):
        entry = read_entry(name)
        down = is_origin_down()

        if entry:
            body, info = entry
            if is_fresh(info):
                bump("cache_hits")
                return serve_cached(body, info, 210, True)
            bump("cache_misses")                 # expired: try to revalidate
            if down:
                bump("stale_served")
                return serve_cached(body, info, 211, False)
        else:
            bump("cache_misses")
            if down:
                return 504, {}, b"Origin down and item not cached"

        result = fetch_from_origin(name)
        if result is None:
            if entry:
                bump("stale_served")
                return serve_cached(body, info, 211, False)
            return 504, {}, b"Origin unavailable and item not cached"

        code, headers, new_body = result
        if code != 200:
            return origin_error(code, new_body)

        new_info = make_info(headers, entry[1] if entry else None)
        try:
            store_entry(name, new_body, new_info)
        except OSError as exc:
            log("[!] Cannot write cache entry %s: %s (serving live copy)" % (name, exc))
        return 200, content_headers(new_info, "ORIGIN", True), new_body


def do_pin(name):
    with name_lock(name):
        entry = read_entry(name)
        down = is_origin_down()
        result = None if down else fetch_from_origin(name)

        if result is None:
            if entry:                           # cannot refresh, but keep what we have
                body, info = entry
                info["pinned"] = True
                try:
                    store_entry(name, body, info)
                except OSError as exc:
                    return 503, {}, ("Cache write failed: %s" % exc).encode("utf-8")
                msg = ("Pinned existing copy of %s (origin unreachable)\n" % name)
                return 220, content_headers(info, "CACHE", is_fresh(info)), msg.encode("utf-8")
            return 504, {}, b"Origin unavailable; cannot preload item"

        code, headers, body = result
        if code != 200:
            return origin_error(code, body)

        info = make_info(headers, entry[1] if entry else None, pinned=True)
        try:
            store_entry(name, body, info)
        except OSError as exc:
            log("[!] Cannot write cache entry %s: %s" % (name, exc))
            return 503, {}, b"Cache write failed"
        msg = "Pinned %s (%d bytes)\n" % (name, len(body))
        return 220, content_headers(info, "ORIGIN", True), msg.encode("utf-8")


def do_check(name):
    with name_lock(name):
        entry = read_entry(name)
        if not entry:
            return 404, {}, b"Item is not cached; use GET or PIN first"
        old_body, old_info = entry
        if is_origin_down():
            return 504, {}, b"Origin down; cannot revalidate"

        result = fetch_from_origin(name)
        if result is None:
            return 504, {}, b"Origin unavailable; cannot revalidate"
        code, headers, new_body = result
        if code != 200:
            return origin_error(code, new_body)

        new_info = make_info(headers, old_info)
        try:
            store_entry(name, new_body, new_info)
        except OSError as exc:
            log("[!] Cannot write cache entry %s: %s" % (name, exc))
            return 503, {}, b"Cache write failed"

        if new_body == old_body:
            # Copy is still valid: nothing to resend (saves bytes).
            return 230, content_headers(new_info, "ORIGIN", True), b""
        return 231, content_headers(new_info, "ORIGIN", True), new_body


def do_list():
    try:
        with cache_lock:
            names = sorted(
                n for n in os.listdir(CACHE_DIR)
                if not n.startswith(".") and NAME_RE.fullmatch(n)
                and os.path.isfile(os.path.join(CACHE_DIR, n)))
            states = {n: ("pinned" if meta.get(n, {}).get("pinned") else "cached")
                      for n in names}
    except OSError as exc:
        log("[!] Cannot list cache: %s" % exc)
        return 503, {}, b"Cache unavailable"
    body = "".join("%s\t%s\n" % (n, states[n]) for n in names).encode("utf-8")
    return 240, {"Source": "CACHE"}, body


def do_stats():
    with state_lock:
        snap = dict(stats)
        down = origin_is_down
        active = active_connections
    lookups = snap["cache_hits"] + snap["cache_misses"]
    with cache_lock:
        pinned = sum(1 for i in meta.values() if i.get("pinned"))
        cached = len(meta)
    lines = [
        ("uptime_seconds", int(time.time() - START_TIME)),
        ("origin_status", "DOWN" if down else "UP"),
        ("active_connections", active),
        ("items_cached", cached),
        ("items_pinned", pinned),
        ("hit_ratio_percent", "%.1f" % (100.0 * snap["cache_hits"] / lookups if lookups else 0.0)),
    ] + sorted(snap.items())
    body = "".join("%s: %s\n" % (k, v) for k, v in lines).encode("utf-8")
    return 240, {"Source": "PROXY"}, body


def handle_request(first, request_headers):
    """Return (code, headers, body, keep_connection_open)."""
    parts = first.split(None, 1)
    if not parts:
        return 400, {}, b"Empty request", False

    command = parts[0].upper()
    arg = parts[1].strip() if len(parts) > 1 else ""

    mode = request_headers.get("Connection", "KEEP").upper()
    if mode not in ("KEEP", "CLOSE"):
        return 400, {}, b"Connection must be KEEP or CLOSE", False
    keep = mode == "KEEP"

    if command not in COMMANDS:
        return 400, {}, b"Unknown command", keep

    if command == "BYE":
        return 250, {}, b"", False
    if command == "LIST":
        return do_list() + (keep,)
    if command == "STATS":
        return do_stats() + (keep,)

    if cache_path(arg) is None:
        return 400, {}, b"Missing or invalid item name", keep
    if command == "GET":
        return do_get(arg) + (keep,)
    if command == "PIN":
        return do_pin(arg) + (keep,)
    return do_check(arg) + (keep,)          # CHECK


#  clients
def handle_client(client_socket, address):
    global active_connections
    client_socket.settimeout(IDLE_TIMEOUT)
    reader = client_socket.makefile("rb")
    try:
        while True:
            try:
                first, headers, _ = read_head(reader)
                read_body(reader, headers)          # requests normally have no body
            except ConnectionClosed as exc:
                log("[*] Client %s disconnected: %s" % (address[0], exc))
                return
            except ProtocolError as exc:
                log("[!] Client %s sent a bad message: %s" % (address[0], exc))
                client_socket.sendall(build_response(
                    400, {"Connection": "CLOSE"}, str(exc).encode("utf-8")))
                return

            bump("requests")
            try:
                code, response_headers, body, keep = handle_request(first, headers)
            except Exception as exc:                # never let one request kill the thread
                log("[!] Internal error on %r: %s" % (first, exc))
                code, response_headers, body, keep = 503, {}, b"Internal error", False

            response_headers = dict(response_headers)
            response_headers["Connection"] = "KEEP" if keep else "CLOSE"
            log("[*] Client %s: %s -> %d %s (%d bytes, %s)" % (
                address[0], first, code, STATUS_NAMES[code], len(body),
                response_headers.get("Source", "-")))
            client_socket.sendall(build_response(code, response_headers, body))

            if not keep:
                return
    except OSError as exc:
        log("[*] Client %s connection ended: %s" % (address[0], exc))
    finally:
        reader.close()
        client_socket.close()
        with state_lock:
            active_connections -= 1


def reject_busy(client_socket):
    try:
        client_socket.settimeout(1)
        client_socket.sendall(build_response(
            503, {"Connection": "CLOSE"}, b"Service at connection limit"))
    except OSError:
        pass
    finally:
        client_socket.close()


def start_proxy():
    global active_connections, last_heartbeat_time
    os.makedirs(CACHE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    for leftover in os.listdir(CACHE_DIR):         # temp files from a previous crash
        if leftover.startswith(".tmp-"):
            try:
                os.remove(os.path.join(CACHE_DIR, leftover))
            except OSError:
                pass
    load_meta()
    with state_lock:
        last_heartbeat_time = time.time()

    threading.Thread(target=udp_heartbeat_listener, daemon=True).start()
    threading.Thread(target=check_heartbeat_timeout, daemon=True).start()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", config.PROXY_PORT))
        server.listen(50)
        log("[*] Proxy is LIVE on TCP %d (origin %s:%d)" % (
            config.PROXY_PORT, config.ORIGIN_HOST, config.ORIGIN_TCP_PORT))
        while True:
            try:
                client, address = server.accept()
            except OSError as exc:
                log("[!] accept() failed: %s" % exc)
                continue
            with state_lock:
                busy = active_connections >= MAX_CONNECTIONS
                if not busy:
                    active_connections += 1
            if busy:
                bump("busy_rejections")
                log("[!] Rejecting %s: connection limit reached" % address[0])
                threading.Thread(target=reject_busy, args=(client,), daemon=True).start()
                continue
            threading.Thread(target=handle_client, args=(client, address),
                             daemon=True).start()


if __name__ == "__main__":
    try:
        start_proxy()
    except KeyboardInterrupt:
        print("\n[*] Proxy stopped.")