"""Length-prefixed message framing for TCP.

Wire format:  [4-byte big-endian length N][N bytes of UTF-8 JSON]

TCP is a byte stream with no message boundaries, so the receiver must
read exactly the number of bytes the header announces.
"""

import json
import struct

HEADER = struct.Struct("!I")          # 4 bytes, network byte order
MAX_MESSAGE_SIZE = 1_000_000          # 1 MB safety limit


class ConnectionClosed(Exception):
    """The peer closed the connection (recv returned zero bytes)."""


class ProtocolError(Exception):
    """The received data does not follow our framing or JSON format."""


def recv_exact(sock, n):
    """Read exactly n bytes. recv() may return fewer, so we loop."""
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionClosed("peer closed the connection")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def encode_message(obj):
    """Turn a dict into framed bytes (header + JSON payload)."""
    payload = json.dumps(obj).encode("utf-8")
    if len(payload) > MAX_MESSAGE_SIZE:
        raise ProtocolError(f"message too large: {len(payload)} bytes")
    return HEADER.pack(len(payload)) + payload


def send_message(sock, obj):
    """Send one framed message. Returns the number of bytes put on the wire."""
    data = encode_message(obj)
    sock.sendall(data)
    return len(data)


def recv_frame(sock):
    """Receive one framed message. Returns (obj, wire_bytes)."""
    header = recv_exact(sock, HEADER.size)
    (length,) = HEADER.unpack(header)
    if length > MAX_MESSAGE_SIZE:
        raise ProtocolError(f"announced length too large: {length}")
    payload = recv_exact(sock, length)
    try:
        obj = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"invalid JSON payload: {exc}") from exc
    return obj, HEADER.size + length


def recv_message(sock):
    """Receive one framed message and return just the object."""
    obj, _ = recv_frame(sock)
    return obj
