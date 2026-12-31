"""The connection of `arpp connect` through a shared link (`arpp invite NAME --link`), so people can work
together from anywhere: nobody opens a port, and the other side needs only arpp.

The owner's `arpp share` page takes a WebSocket at /join and passes its bytes to the arpp server's own port on
the same computer, where the token or invitation code is checked like on the local network. On the other side
dial() gives back an ordinary socket, so the rest of arpp doesn't notice. An address through a link looks like
"https://name.trycloudflare.com:443" where one on the network is "host:8766". The traffic is encrypted up to
Cloudflare and from there to the owner's computer; Cloudflare itself could read it.

Closing one direction (git needs that) is the text message "eof"; a side that hears nothing for QUIET seconds
gives up, so a lock never stays with a computer that went away.
"""
import base64
import contextlib
import hashlib
import os
import select
import socket
import ssl
import struct
import threading
import time

PATH = "/join"
PING, QUIET = 25, 100
MAX_FRAME = 1 << 20
TEXT, BINARY, CLOSE, PING_OP, PONG = 1, 2, 8, 9, 10


def is_link(host):
    return host.startswith(("https://", "http://"))


def address_of(text):
    """"https://x.trycloudflare.com:443" for a link however it was typed, or None when it isn't one."""
    t = text.strip().rstrip("/")
    if not is_link(t) and not t.split(":")[0].endswith(".trycloudflare.com"):
        return None
    scheme, _, rest = t.partition("://") if is_link(t) else ("https", "", t)
    host, _, port = rest.split("/")[0].partition(":")
    if host != "127.0.0.1":                    # never unencrypted, except on this computer (tests)
        scheme = "https"
    return f"{scheme}://{host}:{port or 443}"


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()


def frame(op, data, mask):
    n, bit = len(data), 0x80 if mask else 0
    head = bytes([0x80 | op]) + (bytes([bit | n]) if n < 126 else bytes([bit | 126]) + struct.pack(">H", n) if n < 65536
                                 else bytes([bit | 127]) + struct.pack(">Q", n))
    if not mask:
        return head + data
    key = os.urandom(4)
    return head + key + _xor(data, key)


def _xor(data, key):
    n = len(data)
    if not n:
        return b""
    return (int.from_bytes(data, "big") ^ int.from_bytes((key * (n // 4 + 1))[:n], "big")).to_bytes(n, "big")


def frames(buf):
    """Take the complete frames out of bytearray `buf`: [(op, data)]."""
    out = []
    while len(buf) >= 2:
        n, at = buf[1] & 0x7F, 2
        if n > 125:
            size = 2 if n == 126 else 8
            if len(buf) < 2 + size:
                break
            n, at = int.from_bytes(buf[2:2 + size], "big"), 2 + size
        if n > MAX_FRAME:
            raise OSError("the link sent something that isn't arpp")
        masked = bool(buf[1] & 0x80)
        end = at + (4 if masked else 0) + n
        if len(buf) < end:
            break
        data = bytes(buf[end - n:end])
        out.append((buf[0] & 0x0F, _xor(data, bytes(buf[at:at + 4])) if masked else data))
        del buf[:end]
    return out


def relay(ws, plain, client):
    """Pass bytes between the WebSocket `ws` and the socket `plain` until both directions are closed."""
    ws.settimeout(QUIET)
    plain.settimeout(QUIET)
    buf, sent_eof, got_eof, last_op = bytearray(), False, False, BINARY
    heard = pinged = time.time()
    try:
        while not (sent_eof and got_eof):
            waiting = isinstance(ws, ssl.SSLSocket) and ws.pending()
            ready = select.select([ws] + ([] if sent_eof else [plain]), [], [], 0 if waiting else 5)[0]
            now = time.time()
            if now - heard > QUIET:
                break
            if client and now - pinged > PING:
                ws.sendall(frame(PING_OP, b"", client))
                pinged = now
            if waiting or ws in ready:
                data = ws.recv(65536)
                if not data:
                    break
                heard = now
                buf += data
                for op, data in frames(buf):
                    op = last_op if op == 0 else op          # a message cut in pieces on the way
                    if op in (TEXT, BINARY):
                        last_op = op
                    if op == BINARY:
                        plain.sendall(data)
                    elif op == TEXT and not got_eof:
                        got_eof = True
                        with contextlib.suppress(OSError):
                            plain.shutdown(socket.SHUT_WR)
                    elif op == PING_OP:
                        ws.sendall(frame(PONG, data, client))
                    elif op == CLOSE:
                        return
            if plain in ready:
                data = plain.recv(65536)
                sent_eof = not data
                ws.sendall(frame(BINARY, data, client) if data else frame(TEXT, b"eof", client))
    except (OSError, ValueError):
        pass
    finally:
        for s in (plain, ws):
            with contextlib.suppress(OSError):
                s.shutdown(socket.SHUT_RDWR)
            with contextlib.suppress(OSError):
                s.close()


def dial(host, port, timeout=6):
    """A connected socket to an arpp server: straight on the network, or through a link."""
    if not is_link(host):
        return socket.create_connection((host, port), timeout=timeout)
    scheme, _, name = host.partition("://")
    try:
        ws = socket.create_connection((name, port), timeout=max(timeout, 10))
    except socket.gaierror:
        raise OSError(f"{name} isn't known (yet): a link ends with the owner's `arpp share`, and a new one can take "
                      "a minute to work") from None
    try:
        if scheme == "https":
            ws = ssl.create_default_context().wrap_socket(ws, server_hostname=name)
        key = base64.b64encode(os.urandom(16)).decode()
        ws.sendall((f"GET {PATH} HTTP/1.1\r\nHost: {name}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: arpp\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            data = ws.recv(1)                       # not a byte more than the answer's head
            if not data or len(head) > 16384:
                raise OSError("the link gave no answer")
            head += data
        lines = head.decode("latin-1").split("\r\n")
        status = lines[0].split()[1] if len(lines[0].split()) > 1 else "?"
        if status == "403":
            raise OSError("the project is only shown there: ask its owner for an invitation by link "
                          "(`arpp invite NAME --link`)")
        answer = {k.strip().lower(): v.strip() for k, _, v in (x.partition(":") for x in lines[1:])}
        if status != "101" or answer.get("sec-websocket-accept") != accept_key(key):
            raise OSError(f"no project answers at this link any more ({status}): ask its owner for the current one")
    except BaseException:
        ws.close()
        raise
    ours, theirs = socket.socketpair()
    threading.Thread(target=relay, args=(ws, theirs, True), daemon=True).start()
    ours.settimeout(timeout)
    return ours
