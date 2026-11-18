import os

<<<<<<< HEAD
# --- HOSTS (Use the REAL 10.110.156.x IPs) ---
ORIGIN_HOST = os.environ.get("BOP_ORIGIN_HOST", "10.110.156.139")  
PROXY_HOST  = os.environ.get("BOP_PROXY_HOST", "10.110.156.171")   
CLIENT_HOST = os.environ.get("BOP_CLIENT_HOST", "10.110.156.61")  
=======
# --- HOSTS ---
ORIGIN_HOST = os.environ.get("BOP_ORIGIN_HOST", "10.110.156.139")
PROXY_HOST  = os.environ.get("BOP_PROXY_HOST", "10.110.156.171")
CLIENT_HOST = os.environ.get("BOP_CLIENT_HOST", "10.110.156.61")
>>>>>>> 37f3732a547e3adc0c90dbc70e4abdbd54f19c56

# --- PORTS ---
PROXY_PORT = 9090
ORIGIN_TCP_PORT = 8080
ORIGIN_PORT = 8080  
ORIGIN_UDP_PORT = 8081

# --- TIMING ---
HEARTBEAT_INTERVAL = 1
MAX_MISSED_PINGS = 3
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 5.0
MAX_RETRIES = 3
RETRY_DELAY = 1.0

# --- DEMO ITEMS ---
DEMO_ITEM = "hospital_directory.txt"
DEMO_UNCACHED = "uncached_item.txt"
DEMO_MISSING = "does_not_exist.txt"

# --- FOLDERS ---
DOWNLOAD_DIR = "downloads"
LOG_DIR = "logs"
CACHE_DIR = "cache"