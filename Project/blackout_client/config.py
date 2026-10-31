"""
BLACKOUT - shared settings (Anas Faisal's part).

IP badalni ho to file edit karne ki zaroorat nahi, environment variable do:
    Windows (cmd):   set BOP_PROXY_HOST=192.168.43.20
    Linux/macOS:     export BOP_PROXY_HOST=192.168.43.20
Nothing here is hardcoded to 127.0.0.1.
"""
import os

# ---- Hosts (proposal ke planned IPs; asli IPs ipconfig se dekh kar badlo) ----
ORIGIN_HOST = os.environ.get("BOP_ORIGIN_HOST", "192.168.1.10")
PROXY_HOST = os.environ.get("BOP_PROXY_HOST", "192.168.1.20")
CLIENT_HOST = os.environ.get("BOP_CLIENT_HOST", "192.168.1.30")

# ---- Ports ----
ORIGIN_TCP_PORT = int(os.environ.get("BOP_ORIGIN_PORT", "8080"))
ORIGIN_UDP_PORT = int(os.environ.get("BOP_HEARTBEAT_PORT", "8081"))
PROXY_PORT = int(os.environ.get("BOP_PROXY_PORT", "9090"))

# ---- Client behaviour ----
CONNECT_TIMEOUT = 3.0      # seconds to wait while connecting
READ_TIMEOUT = 5.0         # seconds to wait for a response
MAX_RETRIES = 3            # connection attempts when proxy is unreachable
RETRY_DELAY = 1.0          # seconds between connection attempts

# ---- Failure demo items (names must exist at the origin) ----
DEMO_ITEM = "hospital_directory.txt"     # gets cached, then origin is stopped
DEMO_UNCACHED = "uncached_item.txt"      # exists at origin but is never requested first
DEMO_MISSING = "does_not_exist.txt"      # exists nowhere -> 404

# ---- Output folders ----
DOWNLOAD_DIR = "downloads"
LOG_DIR = "logs"
