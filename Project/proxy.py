"""
BLACKOUT BOP proxy with persistent client connections.

To run it, rename/copy this file to new_proxy.py and run:
    python new_proxy.py
"""
import os
import re
import socket
import threading
import time

import config
from bop_common import (ConnectionClosed, ProtocolError, build_response,
                        read_body, read_head)

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, config.CACHE_DIR)
NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

state_lock = threading.Lock()
origin_is_down = False
last_heartbeat_time = time.time()
stats = {"requests": 0, "cache_hits": 0, "origin_fetches": 0}


def udp_heartbeat_listener():
    global origin_is_down, last_heartbeat_time
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp_sock:
        udp_sock.bind(("0.0.0.0", config.ORIGIN_UDP_PORT))
        print("[*] Proxy listening for heartbeat on UDP %d" % config.ORIGIN_UDP_PORT)
        while True:
            data, _ = udp_sock.recvfrom(1024)
<<<<<<< HEAD
<<<<<<< HEAD
=======

>>>>>>> f7bc598c1a3dce7768d7320ab61dcbd46cf4a340
            if data.startswith(b"PING "):
                with state_lock:
                    last_heartbeat_time = time.time()
                    came_back = origin_is_down
<<<<<<< HEAD
=======
            if data.startswith(b"PING"):
                last_heartbeat_time = time.time()
                if origin_is_down:
                    print("[ALERT] Origin is BACK ONLINE!")
>>>>>>> 37f3732a547e3adc0c90dbc70e4abdbd54f19c56
=======
>>>>>>> f7bc598c1a3dce7768d7320ab61dcbd46cf4a340
                    origin_is_down = False
                if came_back:
                    print("[ALERT] Origin is BACK ONLINE!")


def check_heartbeat_timeout():
    global origin_is_down
    while True:
        time.sleep(1)
        with state_lock:
            timed_out = time.time() - last_heartbeat_time > config.MAX_MISSED_PINGS
            went_down = timed_out and not origin_is_down
            if went_down:
                origin_is_down = True
        if went_down:
            print("[ALERT] Heartbeats missed. Origin is DOWN; serving cached items.")


def is_origin_down():
    with state_lock:
        return origin_is_down


def cache_path(name):
    if not NAME_RE.fullmatch(name) or ".." in name:
        return None
    return os.path.join(CACHE_DIR, name)


def fetch_from_origin(name):
    """Return (status, headers, body), or None when the origin cannot be reached."""
    with state_lock:
        stats["origin_fetches"] += 1
    try:
        with socket.create_connection(
                (config.ORIGIN_HOST, config.ORIGIN_TCP_PORT), timeout=3) as origin:
            origin.settimeout(config.READ_TIMEOUT)
            origin_file = origin.makefile("rb")
            try:
                request = ("GET %s\r\nConnection: CLOSE\r\n\r\n" % name).encode("ascii")
                origin.sendall(request)
                first, headers, _ = read_head(origin_file)
                body = read_body(origin_file, headers)
            finally:
                origin_file.close()
        parts = first.split(None, 2)
        if len(parts) < 2 or parts[0] != "BOP/1.0":
            raise ProtocolError("invalid origin status line")
        code = int(parts[1])
        return code, headers, body
    except (OSError, ValueError, ProtocolError) as exc:
        print("[!] Failed to fetch %s from Origin: %s" % (name, exc))
        return None


def handle_request(first, request_headers):
    parts = first.split(None, 1)
    if not parts:
        return 400, {}, b"Bad Request", False

    command = parts[0].upper()
    arg = parts[1].strip() if len(parts) > 1 else ""
    keep = request_headers.get("Connection", "KEEP").upper() == "KEEP"

    if command == "BYE":
        return 250, {}, b"", False

    if command == "LIST":
        try:
            names = sorted(
                name for name in os.listdir(CACHE_DIR)
                if os.path.isfile(os.path.join(CACHE_DIR, name))
            )
        except OSError as exc:
            print("[!] Cannot list cache: %s" % exc)
            return 503, {}, b"Cache unavailable", keep
        body = "".join("%s\tcached\n" % name for name in names).encode("utf-8")
        return 240, {"Source": "CACHE"}, body, keep

    if command != "GET" or cache_path(arg) is None:
        return 400, {}, b"Bad Request", False

    path = cache_path(arg)
    if is_origin_down():
        if os.path.isfile(path):
            with open(path, "rb") as cached:
                body = cached.read()
            return 211, {"Source": "CACHE", "Freshness": "STALE"}, body, keep
        return 504, {}, b"Origin down and item not cached", keep

    if os.path.isfile(path):
        with open(path, "rb") as cached:
            body = cached.read()
        with state_lock:
            stats["cache_hits"] += 1
        return 210, {"Source": "CACHE", "Freshness": "FRESH"}, body, keep

    result = fetch_from_origin(arg)
    if result is None:
        return 504, {}, b"Origin unavailable and item not cached", keep
    code, headers, body = result
    if code != 200:
        return code, headers, body, keep

    try:
        with open(path, "wb") as cached:
            cached.write(body)
    except OSError as exc:
        print("[!] Cannot write cache entry %s: %s" % (arg, exc))
        return 503, {}, b"Cache write failed", keep

    headers = dict(headers)
    headers["Source"] = "ORIGIN"
    headers["Freshness"] = "FRESH"
    return 200, headers, body, keep


def handle_client(client_socket, address):
    client_socket.settimeout(config.READ_TIMEOUT)
    reader = client_socket.makefile("rb")
    try:
        while True:
            try:
                first, headers, _ = read_head(reader)
            except ConnectionClosed:
                return
            except ProtocolError as exc:
                client_socket.sendall(
                    build_response(400, {"Connection": "CLOSE"}, str(exc).encode("utf-8"))
                )
                return

            with state_lock:
                stats["requests"] += 1
            print("[*] Client %s requested: %s" % (address[0], first))
            try:
                code, response_headers, body, keep = handle_request(first, headers)
                response_headers = dict(response_headers)
                response_headers["Connection"] = "KEEP" if keep else "CLOSE"
                client_socket.sendall(build_response(code, response_headers, body))
            except (OSError, ValueError) as exc:
                print("[!] Client request failed: %s" % exc)
                return

            if not keep:
                return
    except (OSError, socket.timeout) as exc:
        print("[*] Client %s connection ended: %s" % (address[0], exc))
    finally:
        reader.close()
        client_socket.close()


def start_proxy():
    os.makedirs(CACHE_DIR, exist_ok=True)
    threading.Thread(target=udp_heartbeat_listener, daemon=True).start()
    threading.Thread(target=check_heartbeat_timeout, daemon=True).start()

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", config.PROXY_PORT))
        server.listen(50)
        print("[*] Proxy is LIVE on TCP %d" % config.PROXY_PORT)
        while True:
            client, address = server.accept()
            threading.Thread(
                target=handle_client, args=(client, address), daemon=True
            ).start()


if __name__ == "__main__":
    try:
        start_proxy()
    except KeyboardInterrupt:
        print("\n[*] Proxy stopped.")
