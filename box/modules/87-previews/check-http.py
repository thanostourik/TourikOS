import asyncio
import base64
import hashlib
import json
import socket
import statistics
import struct
import sys
import time
import urllib.parse

NAME = "box.tail1234.ts.net"
WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
HIDDEN = ("x-forwarded-", "tailscale-", "forwarded")
DIRECT = ["X-Check-Direct: 1"]


def parse(head):
    first, *lines = head.decode("latin-1").split("\r\n")
    return first, [(name, text.strip()) for name, _, text in (line.partition(":") for line in lines if line)]


def field(headers, name):
    return next((text for key, text in headers if key.lower() == name), "")


def serve(name, port, log_path, kind):
    def log(**entry):
        with open(log_path, "a", encoding="utf-8") as log_file:
            log_file.write(json.dumps(entry) + "\n")

    async def body_of(reader, headers):
        if "chunked" in field(headers, "transfer-encoding"):
            body = b""
            while size := int((await reader.readline()).split(b";")[0], 16):
                body += (await reader.readexactly(size + 2))[:-2]
            await reader.readline()
            return body
        return await reader.readexactly(int(field(headers, "content-length") or 0))

    # It greets a client that stays silent for 100 ms, and a client that speaks first after its first bytes:
    # so a gateway that holds those bytes back shows as a client that never gets them
    async def raw(reader, writer):
        try:
            writer.write(await asyncio.wait_for(reader.read(65536), 0.1))
        except TimeoutError:
            pass
        writer.write(f"220 {name}\r\n".encode())
        while data := await reader.read(65536):
            writer.write(data)
        writer.close()

    async def http(reader, writer):
        try:
            first, headers = parse((await reader.readuntil(b"\r\n\r\n"))[:-4])
        except asyncio.IncompleteReadError:
            writer.close()
            return
        log(first=first, headers=headers)
        path, _, query = first.split()[1].partition("?")
        host, origin = field(headers, "host"), field(headers, "origin")
        if field(headers, "upgrade") == "websocket":
            # like Next.js 16: no answer in HTTP for a page that isn't served from localhost
            if host != f"localhost:{port}" or origin != f"http://localhost:{port}":
                writer.write(b"Unauthorized")
                writer.close()
                return
            accept = base64.b64encode(hashlib.sha1(
                (field(headers, "sec-websocket-key") + WEBSOCKET_GUID).encode()).digest()).decode()
            hello = f"hello from {name}".encode()
            writer.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode() + bytes([0x81, len(hello)]) + hello)
            while data := await reader.read(65536):
                writer.write(data)
            writer.close()
            return
        if path == "/vanish":
            if query == "reset":
                writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            writer.close()
            return
        body = await body_of(reader, headers)
        status, extra, answer = "200 OK", [], name
        if path == "/headers":
            answer = json.dumps({"first": first, "headers": headers})
        elif path == "/redirect":
            status, extra, answer = "302 Found", [f"Location: {urllib.parse.unquote(query)}"], urllib.parse.unquote(query)
        elif path == "/cors":
            extra = [f"Access-Control-Allow-Origin: {origin}", "Set-Cookie: sid=1; Domain=localhost; Path=/; HttpOnly",
                     "Set-Cookie: theme=dark; Path=/"]
            answer = origin
        elif path == "/echo":
            answer = f"{len(body)} {hashlib.sha256(body).hexdigest()}"
        elif path == "/hints":
            writer.write(b"HTTP/1.1 103 Early Hints\r\nLink: </style.css>; rel=preload\r\n\r\n")
        elif path == "/stream":
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: tick\n\n")
            try:
                await reader.read(65536)
            except OSError:
                pass
            log(stream="closed")
            writer.close()
            return
        answer = answer.encode()
        writer.write("\r\n".join([f"HTTP/1.1 {status}", "Content-Type: text/plain", f"Content-Length: {len(answer)}",
                                  "Connection: keep-alive", *extra, "", ""]).encode() + answer)
        if path == "/first":
            # the gateway must pass no second request on, so whatever still arrives here is logged
            try:
                more = await asyncio.wait_for(reader.read(65536), 0.3)
            except TimeoutError:
                more = b""
            if more:
                log(extra=more.decode("latin-1"))
        writer.close()

    async def main():
        server = await asyncio.start_server(raw if kind == "raw" else http, "127.0.0.1", port)
        await server.serve_forever()

    asyncio.run(main())


def send(port, lines, body=b"", wait=10):
    connection = socket.create_connection(("127.0.0.1", port), timeout=wait)
    connection.sendall("\r\n".join([*lines, "", ""]).encode() + body)
    return connection


def read_all(connection):
    data = b""
    try:
        while chunk := connection.recv(65536):
            data += chunk
    except OSError:
        pass
    connection.close()
    return data


def tunnel_headers(port):
    return [f"Host: {NAME}:{port}", "X-Forwarded-Proto: https", f"X-Forwarded-Host: {NAME}:{port}",
            "X-Forwarded-For: 100.64.0.7", "Forwarded: for=100.64.0.7;proto=https",
            "Tailscale-User-Login: you@example.com", "Tailscale-User-Name: You"]


def get(port, path, headers):
    head, _, body = read_all(send(port, [f"GET {path} HTTP/1.1", *headers])).partition(b"\r\n\r\n")
    first, answer_headers = parse(head)
    return first, answer_headers, body.decode(errors="replace")


def fact(name, value):
    print(f"{name}={' '.join(str(value).split())}")


def show(port, host, path, *flags):
    headers = [f"Host: {host}"]
    if "navigate" in flags:
        headers += ["Accept: text/html,application/xhtml+xml,*/*;q=0.8", "Sec-Fetch-Mode: navigate"]
    if "fetch" in flags:
        headers += ["Accept: text/html", "Sec-Fetch-Mode: cors"]
    try:
        first, answer_headers, body = get(port, path, headers)
    except OSError as error:
        fact("status", f"no connection: {error.strerror}")
        return
    fact("status", first)
    fact("type", field(answer_headers, "content-type"))
    fact("connection", field(answer_headers, "connection"))
    fact("body", body[:600])


def websocket(port, host, origin):
    connection = send(port, ["GET /ws HTTP/1.1", f"Host: {host}", f"Origin: {origin}", "Upgrade: websocket",
                             "Connection: Upgrade", "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
                             "Sec-WebSocket-Version: 13", *(tunnel_headers(port)[1:] if host.startswith(NAME) else DIRECT)])
    data = b""

    def complete():
        _, end, frame = data.partition(b"\r\n\r\n")
        return end and len(frame) >= 2 and len(frame) >= 2 + frame[1]

    try:
        while not complete():
            chunk = connection.recv(65536)
            if not chunk:
                break
            data += chunk
        if data.startswith(b"HTTP/1.1 101"):
            connection.sendall(b"bytes after the upgrade")
            echoed = connection.recv(65536)
        else:
            echoed = b""
    except OSError:
        echoed = b""
    connection.close()
    head, _, frame = data.partition(b"\r\n\r\n")
    fact("ws-status", head.split(b"\r\n")[0].decode(errors="replace"))
    fact("ws-accept", "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in head.decode(errors="replace"))
    fact("ws-hello", frame[2:].decode(errors="replace"))
    fact("ws-echo", echoed.decode(errors="replace"))


def battery(port, api, other_world):
    public = f"https://{NAME}:{port}"
    seen = json.loads(get(port, "/headers", [*tunnel_headers(port), f"Origin: {public}", f"Referer: {public}/some/page?x=1",
                                             "Connection: keep-alive", "Keep-Alive: timeout=5"])[2])["headers"]
    fact("seen-first", json.loads(get(port, "/headers?a=1", tunnel_headers(port))[2])["first"])
    for name in ("host", "origin", "referer", "connection", "keep-alive"):
        fact(f"seen-{name}", field(seen, name) or "none")
    fact("seen-hidden", sum(key.lower().startswith(HIDDEN) for key, _ in seen))
    loopback = json.loads(get(port, "/headers", [f"Host: 127.0.0.1:{port}", f"Origin: http://127.0.0.1:{port}"])[2])
    fact("seen-loopback-origin", field(loopback["headers"], "origin"))
    fact("seen-no-host", field(json.loads(read_all(send(port, ["GET /headers HTTP/1.0"])).partition(b"\r\n\r\n")[2])
                               ["headers"], "host"))

    for label, origin in (("page", public), ("evil", f"https://evil.example:{port}"),
                          ("other-world", f"https://{NAME}:{other_world}"), ("no-port", f"https://{NAME}")):
        _, headers, body = get(api, "/cors", [*tunnel_headers(api), f"Origin: {origin}"])
        fact(f"cors-{label}-seen", body)
        fact(f"cors-{label}-allowed", field(headers, "access-control-allow-origin"))
    fact("cookies", " | ".join(text for key, text in headers if key.lower() == "set-cookie"))

    clerk = "https://example.clerk.accounts.dev/v1/client/handshake?redirect_url=http%3A%2F%2Flocalhost%3A3000%2F&format=nonce"
    for label, target, sent in (
            ("https", "http://localhost:3000/landed?x=1", tunnel_headers(port)),
            ("loopback", "http://localhost:3000/landed?x=1", [f"Host: 127.0.0.1:{port}"]),
            ("ip", "http://127.0.0.1:3000", tunnel_headers(port)),
            ("api", "http://localhost:8080/login?next=/", tunnel_headers(port)),
            ("unknown", "http://localhost:9999/", tunnel_headers(port)),
            ("longer-port", "http://localhost:30001/", tunnel_headers(port)),
            ("relative", "/login?next=http%3A%2F%2Flocalhost%3A3000%2Fdash", tunnel_headers(port)),
            ("own", "http://localhost:3000/login?next=http://localhost:3000/dash", tunnel_headers(port)),
            ("away-plain", "https://accounts.example/login?back=http://localhost:3000/", tunnel_headers(port)),
            ("away-encoded", clerk, tunnel_headers(port)),
            ("away-loopback", clerk, [f"Host: 127.0.0.1:{port}"]),
            ("away-lower", "https://id.example/a?next=http%3a%2f%2f127.0.0.1%3a8080&x=1", tunnel_headers(port)),
            ("away-end", "https://id.example/a?next=http%3A%2F%2Flocalhost%3A3000", tunnel_headers(port)),
            ("capitals", "HTTP://LOCALHOST:3000/Landed", tunnel_headers(port)),
            ("ipv6", "http://[::1]:3000/landed", tunnel_headers(port)),
            ("away-ipv6", "https://id.example/a?next=http%3A%2F%2F%5B%3A%3A1%5D%3A3000%2F&u=http://[::1]:8080/&v=http://LocalHost:3000",
             tunnel_headers(port)),
            ("away-others", "https://id.example/a?next=http%3A%2F%2Flocalhost%3A30001%2F&u=http://localhost:9999/&v=http://localhost:3000.example/",
             tunnel_headers(port))):
        first, headers, body = get(port, "/redirect?" + urllib.parse.quote(target, safe=""), sent)
        fact(f"redirect-{label}", f"{first.split()[1]} {field(headers, 'location')}")
    fact("redirect-body", body)

    data = read_all(send(port, ["GET /hints HTTP/1.1", *tunnel_headers(port)])).decode(errors="replace")
    fact("hints", " ".join(line.split()[1] for line in data.split("\r\n") if line.startswith("HTTP/1.1 ")))
    fact("hints-link", "Link: </style.css>; rel=preload" in data)

    body = bytes(range(256)) * 1200
    wanted = f"{len(body)} {hashlib.sha256(body).hexdigest()}"
    fact("post", get_post(port, [f"Content-Length: {len(body)}"], body) == wanted)
    chunks = b"".join(b"%x\r\n%s\r\n" % (len(part), part) for part in (body[:70000], body[70000:])) + b"0\r\n\r\n"
    fact("post-chunked", get_post(port, ["Transfer-Encoding: chunked"], chunks) == wanted)
    for label, length in (("superscript", b"\xb2"), ("words", b"five"), ("signed", b"+5")):
        connection = socket.create_connection(("127.0.0.1", port), timeout=10)
        connection.sendall(f"POST /bad-length HTTP/1.1\r\nHost: {NAME}:{port}\r\nContent-Length: ".encode() + length +
                           b"\r\n\r\n12345")
        fact(f"bad-length-{label}", read_all(connection).split(b"\r\n")[0].decode("latin-1"))
    connection = socket.create_connection(("127.0.0.1", port), timeout=10)
    connection.sendall(f"GET /bad-head HTTP/1.1\r\nHost: {NAME}\n:{port}\r\n\r\n".encode())
    fact("bad-head", read_all(connection).split(b"\r\n")[0].decode("latin-1"))
    small = b"12345"
    answer = read_all(send(port, ["POST /echo HTTP/1.1", *tunnel_headers(port), "Content-Length: 5"],
                           small + f"GET /after-body HTTP/1.1\r\nHost: {NAME}:{port}\r\n\r\n".encode()))
    fact("post-then-request", answer.count(b"HTTP/1.1 ") == 1 and
         answer.endswith(f"5 {hashlib.sha256(small).hexdigest()}".encode()))

    connection = send(port, ["GET /first HTTP/1.1", *tunnel_headers(port)],
                      f"GET /second HTTP/1.1\r\nHost: {NAME}:{port}\r\n\r\n".encode())
    data = connection.recv(65536)
    try:
        connection.sendall(f"GET /third HTTP/1.1\r\nHost: {NAME}:{port}\r\n\r\n".encode())
    except OSError:
        pass
    data += read_all(connection)
    fact("pipelined-answers", data.count(b"HTTP/1.1 "))

    connection = send(port, ["GET /stream HTTP/1.1", *tunnel_headers(port)])
    data = b""
    while b"tick" not in data:
        data += connection.recv(65536)
    connection.close()
    fact("stream", "tick")
    for label, path in (("closed", "/vanish"), ("reset", "/vanish?reset")):
        first, headers, body = get(port, path, [*tunnel_headers(port), "Accept: text/html", "Sec-Fetch-Mode: navigate"])
        fact(f"vanish-{label}", f"{first} | {field(headers, 'content-type')} | {body}")
        fact(f"vanish-{label}-plain", " | ".join(get(port, path, tunnel_headers(port))[::2]))
    websocket(port, f"{NAME}:{port}", public)


def get_post(port, headers, body):
    return read_all(send(port, ["POST /echo HTTP/1.1", *tunnel_headers(port), *headers], body)
                    ).partition(b"\r\n\r\n")[2].decode(errors="replace")


def raw(port):
    connection = socket.create_connection(("127.0.0.1", port), timeout=5)
    banner = connection.recv(100)
    connection.sendall(b"\x00\x01ping\n")
    fact("raw-server-first", banner.decode().strip())
    fact("raw-echo", connection.recv(100) == b"\x00\x01ping\n")
    connection.close()
    for label, sent in (("client-first", b"GET me if you can\n"),
                        ("line-feeds", b"GET /marker HTTP/1.1\nHost: " + NAME.encode() + b"\n\n")):
        connection = socket.create_connection(("127.0.0.1", port), timeout=5)
        connection.sendall(sent)
        data = b""
        try:
            while len(data) < len(sent) + len(banner):
                data += connection.recv(100)
        except OSError:
            pass
        connection.close()
        fact(f"raw-{label}", data == sent + banner)


# what reached the server through a preview: the check's requests from inside the world are left out
def log_facts(path):
    with open(path, encoding="utf-8") as file:
        entries = [json.loads(line) for line in file]
    requests = [entry["headers"] for entry in entries if "first" in entry and not field(entry["headers"], "x-check-direct")]
    paths = {entry["first"].split()[1].partition("?")[0] for entry in entries if "first" in entry}
    fact("log-hosts", " ".join(sorted({field(headers, "host") for headers in requests})))
    fact("log-paths", " ".join(sorted(paths)))
    fact("log-hidden", sum(key.lower().startswith(HIDDEN) for headers in requests for key, _ in headers))
    fact("log-not-closing", sum(not field(headers, "upgrade") and field(headers, "connection") != "close"
                                for headers in requests))
    fact("log-extra", sum("extra" in entry for entry in entries))
    fact("log-stream-closed", sum("stream" in entry for entry in entries))


# the connector, started for a holder that ended after the gateway opened its pidfd
def ended_holder():
    import os
    import subprocess
    holder = subprocess.Popen(["sleep", "60"])
    watched = os.pidfd_open(holder.pid)
    holder.kill()
    holder.wait()
    ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    result = subprocess.run(["/usr/bin/python3", "-I", "/usr/local/lib/tourikos/previews.py", "connect", str(watched),
                             str(theirs.fileno())], pass_fds=(watched, theirs.fileno()), capture_output=True, text=True)
    fact("exit", result.returncode)
    fact("errors", result.stderr)


def hold(port, count, seconds):
    held = [socket.create_connection(("127.0.0.1", port), timeout=5) for _ in range(count)]
    time.sleep(seconds)
    for connection in held:
        connection.close()


def timed(port, host, runs):
    times = []
    for _ in range(runs + 1):
        started = time.perf_counter()
        get(port, "/marker", [f"Host: {host}", *DIRECT])
        times.append(time.perf_counter() - started)
    print(f"{statistics.median(times[1:]) * 1000:.2f}")


mode, args = sys.argv[1], sys.argv[2:]
if mode == "serve":
    serve(args[0], int(args[1]), args[2], args[3] if len(args) > 3 else "http")
elif mode == "show":
    show(int(args[0]), *args[1:])
elif mode == "battery":
    battery(*map(int, args))
elif mode == "websocket":
    websocket(int(args[0]), args[1], args[2])
elif mode == "raw":
    raw(int(args[0]))
elif mode == "log":
    log_facts(args[0])
elif mode == "ended-holder":
    ended_holder()
elif mode == "hold":
    hold(int(args[0]), int(args[1]), float(args[2]))
elif mode == "time":
    timed(int(args[0]), args[1], int(args[2]))
