"""
BOP v1 wire-format helpers (shared by client, mock proxy and failure demo).

REQUEST                          RESPONSE
  COMMAND [argument]\r\n           BOP/1.0 <code> <NAME>\r\n
  Connection: KEEP|CLOSE\r\n       Length: <n>\r\n
  \r\n                             Category / Max-Age / Fetched-At / Source /
                                   Freshness / Connection : ...\r\n
                                   \r\n
                                   <n bytes of body>
"""
VERSION = "BOP/1.0"
MAX_LINE = 4096
MAX_HEADER_BYTES = 16384
MAX_BODY_BYTES = 50 * 1024 * 1024
COMMANDS = ("GET", "LIST", "PIN", "CHECK", "STATS", "BYE")

STATUS_NAMES = {
    200: "LIVE", 210: "CACHED", 211: "STALE", 220: "PINNED",
    230: "UNCHANGED", 231: "UPDATED", 240: "OK", 250: "BYE",
    400: "BAD_REQUEST", 404: "NOT_FOUND", 503: "BUSY", 504: "ORIGIN_DOWN",
}


class BopError(Exception):
    """Base class for every BOP client-side problem."""


class ConnectionFailed(BopError):
    """Could not connect, or the connection broke."""


class ResponseTimeout(BopError):
    """Connected, but no complete response arrived in time."""


class ProtocolError(BopError):
    """The other side sent something that is not valid BOP."""


class ConnectionClosed(ProtocolError):
    """The connection was closed in the middle of (or before) a message."""


def build_request(command, arg="", headers=None):
    first = command if not arg else "%s %s" % (command, arg)
    lines = [first] + ["%s: %s" % (k, v) for k, v in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")


def build_response(code, headers=None, body=b""):
    hdrs = {"Length": len(body)}
    hdrs.update(headers or {})
    head = "%s %d %s\r\n" % (VERSION, code, STATUS_NAMES[code])
    head += "".join("%s: %s\r\n" % (k, v) for k, v in hdrs.items()) + "\r\n"
    return head.encode("utf-8") + body


def read_head(rfile):
    """Read the first line and headers. Returns (first_line, headers, nbytes)."""
    lines, total = [], 0
    while True:
        line = rfile.readline(MAX_LINE + 1)
        if not line:
            if lines or total:
                raise ConnectionClosed("connection closed in the middle of a message")
            raise ConnectionClosed("connection closed")
        total += len(line)
        if len(line) > MAX_LINE or total > MAX_HEADER_BYTES:
            raise ProtocolError("header too large")
        if not line.endswith(b"\n"):
            raise ConnectionClosed("connection closed in the middle of a message")
        text = line.decode("utf-8", "replace").rstrip("\r\n")
        if text == "":
            break
        lines.append(text)
    if not lines:
        raise ProtocolError("empty message")
    headers = {}
    for raw in lines[1:]:
        if ":" not in raw:
            raise ProtocolError("bad header line: %r" % raw[:60])
        key, value = raw.split(":", 1)
        headers[key.strip().title()] = value.strip()
    return lines[0], headers, total


def read_body(rfile, headers):
    try:
        length = int(headers.get("Length", "0"))
    except ValueError:
        raise ProtocolError("Length is not a number")
    if length < 0 or length > MAX_BODY_BYTES:
        raise ProtocolError("Length out of range")
    body = rfile.read(length) if length else b""
    if len(body) < length:
        raise ConnectionClosed("connection closed before the full body arrived")
    return body


def read_response(rfile):
    """Returns (code, name, headers, body, nbytes_received)."""
    first, headers, nhead = read_head(rfile)
    parts = first.split(None, 2)
    if len(parts) < 2 or parts[0] != VERSION:
        raise ProtocolError("bad status line: %r" % first[:60])
    try:
        code = int(parts[1])
    except ValueError:
        raise ProtocolError("status code is not a number")
    name = parts[2] if len(parts) > 2 else STATUS_NAMES.get(code, "")
    body = read_body(rfile, headers)
    return code, name, headers, body, nhead + len(body)
