"""
protocol.py - Shared message protocol for the Campus Emergency Coordination System.

Both server.py and client.py import this file, so the two sides always agree on
how messages are encoded and framed.

WHY FRAMING IS NEEDED
TCP is a byte STREAM, not a message stream. One sendall() on one side can arrive
as several recv() calls on the other side, or two messages can arrive glued
together in one recv(). TCP does not remember where one message ends.

So every message is sent as:

    [4-byte length (big-endian unsigned int)][JSON payload of exactly that length]

The receiver first reads exactly 4 bytes to learn the length, then reads exactly
that many bytes to get one complete JSON message.
"""

import json
import socket
import struct

DEFAULT_PORT = 5000
ENCODING = "utf-8"
HEADER = struct.Struct("!I")    # "!" = network byte order (big-endian), "I" = 4-byte unsigned int
MAX_MESSAGE_SIZE = 1_000_000    # reject anything over 1 MB (protects against corrupt length values)

# ---------------------------------------------------------------- message types
HELLO = "HELLO"                    # client -> server : register station name
WELCOME = "WELCOME"                # server -> client : registration accepted
ALERT = "ALERT"                    # client -> server : new emergency report
ALERT_RECEIVED = "ALERT_RECEIVED"  # server -> client : alert stored, here is its ID
STATUS_UPDATE = "STATUS_UPDATE"    # server -> client : alert status changed
BROADCAST = "BROADCAST"            # server -> all    : message from the control room
ALERT_LIST = "ALERT_LIST"          # server -> client : this station's earlier alerts (after reconnect)

# ---------------------------------------------------------------- shared values
EMERGENCY_TYPES = ["Fire", "Medical", "Security", "Accident", "Other"]
PRIORITIES = ["Low", "Medium", "High", "Critical"]
STATUSES = ["Received", "Acknowledged", "Dispatched", "Resolved"]   # in order


def send_msg(sock, msg):
    """Encode a dict as JSON, prefix it with its length, and send all of it."""
    payload = json.dumps(msg).encode(ENCODING)
    # sendall() keeps calling send() until every byte has been handed to TCP
    sock.sendall(HEADER.pack(len(payload)) + payload)


def recv_exact(sock, n):
    """Read exactly n bytes. recv() may return fewer bytes than asked, so loop."""
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:                      # empty bytes = the other side closed the connection
            raise ConnectionError("Connection closed by peer")
        buf.extend(chunk)
    return bytes(buf)


def recv_msg(sock):
    """Read one complete framed message and return it as a dict."""
    (length,) = HEADER.unpack(recv_exact(sock, HEADER.size))
    if length > MAX_MESSAGE_SIZE:
        raise ValueError(f"Message too large: {length} bytes")
    return json.loads(recv_exact(sock, length).decode(ENCODING))


def get_local_ip():
    """
    Find this PC's LAN IP address (the one other PCs should connect to).
    Connecting a UDP socket sends no packets; it only makes the OS pick the
    network interface it would use, and we read that interface's address.
    """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
