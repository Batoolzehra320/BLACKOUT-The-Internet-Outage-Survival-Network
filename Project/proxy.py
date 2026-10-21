import socket
import threading
import time
import os
import config

# Global state variables
origin_is_down = False
last_heartbeat_time = time.time()


#UDP HEARTBEAT 

def udp_heartbeat_listener():
    global origin_is_down, last_heartbeat_time
    
    udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp_sock.bind(('0.0.0.0', config.UDP_PORT))
    print(f"[*] Listening for Origin heartbeats on UDP port {config.UDP_PORT}...")

    while True:
        try:
            data, addr = udp_sock.recvfrom(1024)
            if data == b"PING":
                last_heartbeat_time = time.time() # Reset timer
                if origin_is_down:
                    print("[ALERT] Origin is BACK ONLINE!")
                    origin_is_down = False
        except Exception as e:
            print(f"UDP Error: {e}")

def check_heartbeat_timeout():
    global origin_is_down, last_heartbeat_time
    
    while True:
        time.sleep(1)
        time_passed = time.time() - last_heartbeat_time
        if time_passed > config.MAX_MISSED_PINGS and not origin_is_down:
            print("[ALERT] 3 heartbeats missed. Origin is DOWN! Serving STALE cache.")
            origin_is_down = True


#FETCHING FROM ORIGIN

def fetch_from_origin(filename):
    """Connects to  origin server, downloads the file, and saves it."""
    try:
        #Connect to Origin via TCP
        origin_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        origin_sock.settimeout(2) # Don't wait forever if origin is dead
        origin_sock.connect((config.ORIGIN_IP, config.TCP_PORT))
        
        #Send request
        request_msg = f"GET {filename}\n".encode('utf-8')
        origin_sock.send(request_msg)
        
        #Receive response
        response = origin_sock.recv(4096) 
        origin_sock.close()
        
        if not response:
            return None
            
        
        header, content = response.split(b"\n", 1)
        
        if b"200" in header:
            #Save to our cache folder!
            filepath = os.path.join(config.CACHE_DIR, filename)
            with open(filepath, 'wb') as f:
                f.write(content)
            return content
        else:
            return None # File not found on origin
            
    except Exception as e:
        print(f"[!] Failed to fetch from origin: {e}")
        return None


#CLIENT Handling
def handle_client(client_socket):
    global origin_is_down
    
    try:
        #Read client needs
        request = client_socket.recv(1024).decode('utf-8').strip()
        print(f"[*] Client requested: {request}")
        
        if request.startswith("GET "):
            filename = request.split(" ")[1]
            filepath = os.path.join(config.CACHE_DIR, filename)
            
            # Is the file already in our cache?
            file_in_cache = os.path.exists(filepath)
            
            # --- SCENARIO A: ORIGIN IS UP ---
            if not origin_is_down:
                if file_in_cache:
                    print(f"[-] Serving {filename} from CACHE (210)")
                    with open(filepath, 'rb') as f:
                        content = f.read()
                    client_socket.send(b"210 CACHED\n" + content)
                else:
                    print(f"[*] {filename} not in cache. Fetching from Origin...")
                    content = fetch_from_origin(filename)
                    if content:
                        print(f"[+] Fetched and saved {filename}. Sending LIVE (200).")
                        client_socket.send(b"200 LIVE\n" + content)
                    else:
                        client_socket.send(b"404 NOT_FOUND\n")
            
            # --- SCENARIO B: BLACKOUT (ORIGIN IS DOWN) ---
            else:
                if file_in_cache:
                    print(f"[!] BLACKOUT! Serving {filename} from STALE cache (211)")
                    with open(filepath, 'rb') as f:
                        content = f.read()
                    client_socket.send(b"211 STALE\n" + content)
                else:
                    print(f"[X] BLACKOUT! {filename} not in cache. Sending 504.")
                    client_socket.send(b"504 ORIGIN_DOWN\n")
                    
    except Exception as e:
        print(f"Client Error: {e}")
    finally:
        client_socket.close()

#STARTING THE SERVER
def start_proxy_server():
    # Start heartbeat threads in the background
    threading.Thread(target=udp_heartbeat_listener, daemon=True).start()
    threading.Thread(target=check_heartbeat_timeout, daemon=True).start()

    # Start TCP server for the client
    tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp_sock.bind(('0.0.0.0', config.TCP_PORT))
    tcp_sock.listen(5)
    
    print(f"[*] Proxy is LIVE on TCP {config.TCP_PORT} and UDP {config.UDP_PORT}")

    while True:
        client_socket, addr = tcp_sock.accept()
        print(f"[*] Accepted connection from {addr}")
        # Handle each client in a new thread
        threading.Thread(target=handle_client, args=(client_socket,)).start()

if __name__ == "__main__":
    # Ensure cache folder exists
    if not os.path.exists(config.CACHE_DIR):
        os.makedirs(config.CACHE_DIR)
        
    start_proxy_server()