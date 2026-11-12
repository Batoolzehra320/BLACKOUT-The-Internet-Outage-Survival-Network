import socket
import threading
import time
import os
import config
from bop_common import build_response, read_head, read_body

origin_is_down = False
last_heartbeat_time = time.time()


# HEARTBEAT & WATCHDOG

def udp_heartbeat_listener():
    global origin_is_down, last_heartbeat_time
    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_sock.bind(('0.0.0.0', config.ORIGIN_UDP_PORT))
    print(f"[*] Proxy listening for heartbeat on UDP {config.ORIGIN_UDP_PORT}")

    while True:
        try:
            data, _ = udp_sock.recvfrom(1024)
            if data.startswith(b"PING"):
                last_heartbeat_time = time.time()
                if origin_is_down:
                    print("[ALERT] Origin is BACK ONLINE!")
                    origin_is_down = False
        except Exception as e:
            print(f"UDP Error: {e}")

def check_heartbeat_timeout():
    global origin_is_down, last_heartbeat_time
    while True:
        time.sleep(1)
        if (time.time() - last_heartbeat_time) > config.MAX_MISSED_PINGS and not origin_is_down:
            print("[ALERT] 3 heartbeats missed. Origin is DOWN! Serving STALE cache.")
            origin_is_down = True


# FETCHING FROM ORIGIN

def fetch_from_origin(filename):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(3)
        s.connect((config.ORIGIN_HOST, config.ORIGIN_TCP_PORT))
        
        # Build request using Anas's format
        req = f"GET {filename}\r\nConnection: CLOSE\r\n\r\n".encode('utf-8')
        s.sendall(req)
        
        rfile = s.makefile("rb")
        first, headers, _ = read_head(rfile)
        body = read_body(rfile, headers)
        s.close()
        
        # Check if origin returned 200
        if " 200 " in first or "210" in first:
            filepath = os.path.join(config.CACHE_DIR, filename)
            with open(filepath, 'wb') as f:
                f.write(body)
            return body, headers
        return None, headers
    except Exception as e:
        print(f"[!] Failed to fetch {filename} from Origin: {e}")
        return None, None


# HANDLING THE CLIENT

def handle_client(client_socket):
    global origin_is_down
    try:
        rfile = client_socket.makefile("rb")
        first, headers, _ = read_head(rfile)
        
        parts = first.split(None, 1)
        command = parts[0]
        filename = parts[1].strip() if len(parts) > 1 else ""
        
        print(f"[*] Client requested: {command} {filename}")
        
        if command == "GET" and filename:
            filepath = os.path.join(config.CACHE_DIR, filename)
            file_in_cache = os.path.exists(filepath)
            
            # SCENARIO A: ORIGIN IS UP
            if not origin_is_down:
                if file_in_cache:
                    print(f"[-] Serving {filename} from CACHE (210)")
                    with open(filepath, 'rb') as f:
                        content = f.read()
                    resp = build_response(210, {"Source": "CACHE", "Freshness": "FRESH", "Connection": "CLOSE"}, content)
                    client_socket.sendall(resp)
                else:
                    print(f"[*] {filename} not in cache. Fetching from Origin...")
                    content, hdrs = fetch_from_origin(filename)
                    if content is not None:
                        print(f"[+] Fetched {filename} from Origin. Sending LIVE (200).")
                        resp = build_response(200, {"Source": "ORIGIN", "Freshness": "FRESH", "Connection": "CLOSE"}, content)
                        client_socket.sendall(resp)
                    else:
                        client_socket.sendall(build_response(404, {"Connection": "CLOSE"}, b"Not found at origin"))
            
            # SCENARIO B: BLACKOUT (ORIGIN IS DOWN)
            else:
                if file_in_cache:
                    print(f"[!] BLACKOUT! Serving {filename} from STALE cache (211)")
                    with open(filepath, 'rb') as f:
                        content = f.read()
                    resp = build_response(211, {"Source": "CACHE", "Freshness": "STALE", "Connection": "CLOSE"}, content)
                    client_socket.sendall(resp)
                else:
                    print(f"[X] BLACKOUT! {filename} not in cache. Sending 504.")
                    client_socket.sendall(build_response(504, {"Connection": "CLOSE"}, b"Origin down and not cached"))
        else:
            client_socket.sendall(build_response(400, {"Connection": "CLOSE"}, b"Bad Request"))
                    
    except Exception as e:
        print(f"Client Error: {e}")
    finally:
        client_socket.close()


# START SERVER

def start_proxy():
    threading.Thread(target=udp_heartbeat_listener, daemon=True).start()
    threading.Thread(target=check_heartbeat_timeout, daemon=True).start()

    tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp_sock.bind(('0.0.0.0', config.PROXY_PORT))
    tcp_sock.listen(5)
    
    print(f"[*] Proxy is LIVE on TCP {config.PROXY_PORT}")

    while True:
        client_socket, addr = tcp_sock.accept()
        threading.Thread(target=handle_client, args=(client_socket,)).start()

if __name__ == "__main__":
    if not os.path.exists(config.CACHE_DIR):
        os.makedirs(config.CACHE_DIR)
    start_proxy()