import json
import os
import re
import socket
import sys

# the command runs at every preview, and asyncio alone would add 50 ms to it
if sys.argv[1] == "serve":
    import asyncio
    import struct
    import subprocess
    import urllib.parse

RUN = f"/run/user/{os.getuid()}/tourikos"
SOCKET = f"{RUN}/previews.sock"
STATE = f"{RUN}/previews"
WORLDS = "/tmp/tourikos-worlds"
TUNNEL = "/usr/local/lib/tourikos/preview-tunnel"
HOST_EVIDENCE = "~/.local/state/tourikos/evidence/host"
PORTS = range(14000, 15000)
SYSTEMD_SOCKET = 3
LOOPBACKS = ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"))
TUNNEL_SECONDS = 10
IDLE_SECONDS = 10
DOWN_SECONDS = 1
ACCEPT_PAUSE_SECONDS = 1
CONNECTOR_STARTS = 2
HEAD_LIMIT = 65536
CHUNK = 65536
HOP_BY_HOP = ("connection", "keep-alive", "proxy-connection")
WORLD_CGROUP = re.compile(r"/tourikos-world-([0-9a-f]+)\.scope(/|$)", re.MULTILINE)
REQUEST_LINE = re.compile(rb"[A-Z]+ [^ \r\n]+ HTTP/1\.[01]\r\n")
BARE_LINE_FEED = re.compile(rb"(?<!\r)\n")
REQUEST_START = re.compile(rb"[A-Z]+( [^\r\n]*\r?)?")
STATUS_LINE = re.compile(r"HTTP/1\.[01] (\d{3})( |$)")
URL_START = re.compile(r"(https?)://([^/?#]*?):(\d+)(?=[/?#]|$)", re.IGNORECASE)
OWN_NAMES = ("localhost", "127.0.0.1", "[::1]")
HOST_NAME = re.compile(r"(.*?)(:\d+)?")
AUTHORITY_END = r"(?=[/?#&]|%2F|%3F|%23|%26|$)"
OWN_ADDRESS = re.compile(rf"http://(localhost|127\.0\.0\.1|\[::1\]):(\d+){AUTHORITY_END}|"
                         rf"http%3A%2F%2F(localhost|127\.0\.0\.1|%5B%3A%3A1%5D)%3A(\d+){AUTHORITY_END}", re.IGNORECASE)
COOKIE_DOMAIN = re.compile(r";\s*domain=\.?localhost(?=\s*(;|$))", re.IGNORECASE)
USAGE = """usage: tourikos-preview [--qr] <port> [path]   give a port of this world a URL a human can open
       tourikos-preview [--qr] --tcp <scheme> <port>   the same for a port that speaks no HTTP, as <scheme>://host:port
       tourikos-preview list                  this world's previews, as lines of <port> <URL>
       tourikos-preview close <port>          end one
--qr: also draw the URL's QR code in the terminal
exit codes: 0 with a URL, 1 the gateway can't be reached or has no free preview port, 2 usage error"""
WAITING_PAGE = """<!doctype html>
<meta charset="utf-8">
<meta http-equiv="refresh" content="1">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Waiting for port {port}</title>
<body style="font: 16px system-ui, sans-serif; max-width: 32em; margin: 4em auto; padding: 0 1em">
<h1 style="font-size: 1.3em">{why}</h1>
<p>This preview shows <code>localhost:{port}</code> of an agent's session on the box.
This page reloads itself every second until the server there answers.</p>
"""


class Usage(Exception):
    pass


class Failure(Exception):
    pass


# a box without IPv6 can't create that family's socket
def loopback_sockets():
    for family, address in LOOPBACKS:
        try:
            connection = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue
        yield connection, address


def connector(watched, channel):
    channel = socket.socket(fileno=channel)
    try:
        os.setns(watched, os.CLONE_NEWUSER | os.CLONE_NEWNET)
    except ProcessLookupError:
        # the world ended before its connector could join it: the gateway closes its previews next
        return
    while port := channel.recv(16):
        for connection, address in loopback_sockets():
            connection.settimeout(2)
            try:
                connection.connect((address, int(port)))
            except OSError:
                connection.close()
                continue
            socket.send_fds(channel, [b"ok"], [connection.fileno()])
            connection.close()
            break
        else:
            channel.send(b"no")


async def received(channel):
    loop = asyncio.get_running_loop()
    ready = loop.create_future()

    def wake():
        loop.remove_reader(channel)
        ready.set_result(None)

    loop.add_reader(channel, wake)
    try:
        await ready
    finally:
        loop.remove_reader(channel)
    return socket.recv_fds(channel, 16, 1)[:2]


async def connect_here(port):
    for connection, address in loopback_sockets():
        connection.setblocking(False)
        try:
            await asyncio.get_running_loop().sock_connect(connection, (address, port))
            return connection
        except OSError:
            connection.close()
    return None


class World:
    def __init__(self, name, holder, watched):
        self.name, self.holder, self.watched = name, holder, watched
        self.channel = self.connector = None
        self.lock = asyncio.Lock()

    async def connect(self, port):
        if self.holder is None:
            return await connect_here(port)
        async with self.lock:
            for _ in range(CONNECTOR_STARTS):
                if self.connector is None:
                    self.channel, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                    self.connector = subprocess.Popen(
                        [sys.executable, "-I", __file__, "connect", str(self.watched), str(theirs.fileno())],
                        stdin=subprocess.DEVNULL, pass_fds=(self.watched, theirs.fileno()))
                    theirs.close()
                try:
                    self.channel.send(str(port).encode())
                    message, fds = await received(self.channel)
                except OSError:
                    message = b""
                except asyncio.CancelledError:
                    # its answer to this request would be read as the answer to the next one
                    self.stop_connector()
                    raise
                if message:
                    return socket.socket(fileno=fds[0]) if fds else None
                self.stop_connector()
        return None

    def stop_connector(self):
        if self.connector is not None:
            self.channel.close()
            self.connector.kill()
            self.connector.wait()
            self.channel = self.connector = None

    def close(self):
        self.stop_connector()
        if self.watched is not None:
            asyncio.get_running_loop().remove_reader(self.watched)
            os.close(self.watched)


class Preview:
    def __init__(self, world, inner_port, port, tcp, url, listening):
        self.world, self.inner_port, self.port, self.tcp, self.url = world, inner_port, port, tcp, url
        self.listening = listening
        self.local = f"{'tcp' if tcp else 'http'}://127.0.0.1:{port}"
        self.closed = False
        self.carries = set()
        self.tunnel_calls = asyncio.Lock()

    def save(self):
        path = f"{STATE}/{self.port}.json"
        with open(path + ".tmp", "w", encoding="utf-8") as file:
            json.dump({"world": self.world.name, "holder": self.world.holder, "inner_port": self.inner_port,
                       "preview_port": self.port, "url": self.shown(), **({"tcp": True} if self.tcp else {})}, file)
            file.write("\n")
        os.replace(path + ".tmp", path)

    def shown(self):
        return self.url if self.tcp else self.url + "/"


def holder_of(name):
    try:
        with open(f"{WORLDS}/{name}/pid", encoding="utf-8") as file:
            holder = int(file.read())
        watched = os.pidfd_open(holder)
    except (OSError, ValueError):
        return None
    # read after the pidfd is open, so the pidfd names the holder and not a later process with its pid
    try:
        with open(f"/proc/{holder}/cgroup", encoding="utf-8") as file:
            if f"/tourikos-world-{name}.scope/" in file.read():
                return holder, watched
    except OSError:
        pass
    os.close(watched)
    return None


async def tunnel(*words):
    if not os.path.exists(TUNNEL):
        return None
    process = await asyncio.create_subprocess_exec(
        TUNNEL, *words, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE)
    try:
        output, errors = await asyncio.wait_for(process.communicate(), TUNNEL_SECONDS)
    except TimeoutError:
        process.kill()
        await process.wait()
        return 1, "", f"preview-tunnel {words[0]} didn't answer within {TUNNEL_SECONDS} s"
    return process.returncode, output.decode().strip(), (errors.decode().strip().splitlines() or [""])[-1]


def fields(head):
    first, *lines = head.decode("latin-1").split("\r\n")
    return first, [(name, text.strip()) for name, _, text in (line.partition(":") for line in lines)]


def field(headers, name):
    return next((text for key, text in headers if key.lower() == name), "")


def joined(first, headers):
    return "\r\n".join([first, *(f"{name}: {text}" for name, text in headers), "", ""]).encode("latin-1")


# True, False, or None while the bytes so far can still become a request line
def is_request(data):
    if b"\n" in data:
        return bool(REQUEST_LINE.match(data))
    return None if REQUEST_START.fullmatch(data) and len(data) < HEAD_LIMIT else False


class Request:
    def __init__(self, head, preview, inner_port_of):
        first, headers = fields(head)
        self.inner_port_of = inner_port_of
        self.name = HOST_NAME.fullmatch(field(headers, "host")).group(1).lower() or "127.0.0.1"
        self.scheme = "https" if field(headers, "x-forwarded-proto").lower() == "https" else "http"
        self.origin = field(headers, "origin")
        self.server_origin = self.for_server(self.origin)
        self.navigation = (first.startswith("GET ") and "text/html" in field(headers, "accept")
                           and field(headers, "sec-fetch-mode") in ("", "navigate"))
        upgrade = "upgrade" in field(headers, "connection").lower() and field(headers, "upgrade")
        length = field(headers, "content-length")
        self.countable = not length or length.isascii() and length.isdigit()
        self.length = int(length or 0) if self.countable else 0
        if upgrade or field(headers, "transfer-encoding"):
            self.length = None
        kept = [] if field(headers, "host") else [("Host", "")]
        for key, text in headers:
            lower = key.lower()
            if lower.startswith(("x-forwarded-", "tailscale-")) or lower == "forwarded":
                continue
            if lower in HOP_BY_HOP and not upgrade:
                continue
            if lower in ("origin", "referer"):
                text = self.for_server(text)
            kept.append((key, text))
        kept = [(key, f"localhost:{preview.inner_port}" if key.lower() == "host" else text) for key, text in kept]
        self.head = joined(first, kept if upgrade else kept + [("Connection", "close")])

    def for_server(self, url):
        match = URL_START.match(url)
        if match and match.group(2).lower() == self.name and int(match.group(3)) in self.inner_port_of:
            return f"http://localhost:{self.inner_port_of[int(match.group(3))]}{url[match.end():]}"
        return url

    def for_browser(self, url):
        match = URL_START.match(url)
        if match and match.group(1).lower() == "http" and match.group(2).lower() in OWN_NAMES:
            for port, inner_port in self.inner_port_of.items():
                if inner_port == int(match.group(3)):
                    return f"{self.scheme}://{self.name}:{port}{url[match.end():]}"
        return url

    # A redirect to another site keeps its target. The addresses of the world's servers inside it, plain or
    # percent-encoded, become their previews', so that the other site sends the browser back to a preview.
    def redirect(self, url):
        mapped = self.for_browser(url)
        if mapped != url or not url.lower().startswith(("http://", "https://")) or self.for_server(url) != url:
            return mapped
        return OWN_ADDRESS.sub(self.own_address, url)

    def own_address(self, match):
        plain = match.group(1) is not None
        name, port = match.group(1, 2) if plain else match.group(3, 4)
        local = f"http://{urllib.parse.unquote(name)}:{port}"
        public = self.for_browser(local)
        if public == local:
            return match.group(0)
        return public if plain else urllib.parse.quote(public, safe="")

    def answer(self, first, headers):
        kept = []
        for key, text in headers:
            lower = key.lower()
            if lower in HOP_BY_HOP:
                continue
            if lower == "location":
                text = self.redirect(text)
            elif lower == "access-control-allow-origin" and text == self.server_origin:
                text = self.origin
            elif lower == "set-cookie":
                text = COOKIE_DOMAIN.sub("", text)
            kept.append((key, text))
        return joined(first, kept + [("Connection", "close")])

    def no_answer(self, port, why):
        if self.navigation:
            kind, body = "text/html", WAITING_PAGE.format(port=port, why=why)
        else:
            kind, body = "text/plain", f"{why}.\n"
        return refusal("502 Bad Gateway", kind, body)


def refusal(status, kind, body):
    body = body.encode()
    return (f"HTTP/1.1 {status}\r\nContent-Type: {kind}; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n").encode() + body


# Copies all of a stream and then its end, or only its first `limit` bytes
async def copy(already_read, reader, writer, limit=None, started_read=None):
    data, sent = already_read, 0
    while limit is None or sent < limit:
        if not data:
            data = await (started_read or reader.read(CHUNK))
            started_read = None
            if not data:
                writer.write_eof()
                return
        if limit is not None:
            data = data[:limit - sent]
        writer.write(data)
        await writer.drain()
        sent += len(data)
        data = b""


# One connection to a preview port, carried to the preview's inner port
class Carry:
    def __init__(self, preview, inner_port_of, reader, writer):
        self.preview, self.inner_port_of, self.reader, self.writer = preview, inner_port_of, reader, writer
        self.server_reader = self.server_writer = self.from_client = self.from_server = None
        self.sending = self.receiving = None

    async def connect(self):
        connection = await self.preview.world.connect(self.preview.inner_port)
        if connection is not None:
            self.server_reader, self.server_writer = await asyncio.open_connection(sock=connection)
            self.from_server = asyncio.ensure_future(self.server_reader.read(CHUNK))

    def disconnect(self):
        if self.from_server is not None:
            self.from_server.cancel()
        if self.server_writer is not None:
            self.server_writer.transport.abort()
        self.server_reader = self.server_writer = self.from_server = None

    def close(self):
        for started in (self.from_client, self.sending, self.receiving):
            if started is not None:
                started.cancel()
        self.disconnect()
        self.writer.transport.abort()

    async def run(self):
        await self.connect()
        self.from_client = asyncio.ensure_future(self.reader.read(CHUNK))
        data, http = b"", None
        while http is None:
            readings = [reading for reading in (self.from_client, self.from_server) if reading is not None]
            done, _ = await asyncio.wait(readings, timeout=None if self.server_writer else DOWN_SECONDS,
                                         return_when=asyncio.FIRST_COMPLETED)
            if self.from_server in done and not self.from_server.result():
                self.disconnect()
            elif self.from_server in done:
                http = False
            elif self.from_client in done:
                data += self.from_client.result()
                if not self.from_client.result():
                    return
                http = is_request(data)
                self.from_client = asyncio.ensure_future(self.reader.read(CHUNK)) if http is None else None
            else:
                return
        if http:
            await self.exchange(data)
        elif self.server_writer is not None:
            await asyncio.gather(copy(data, self.reader, self.server_writer, started_read=self.from_client),
                                 copy(b"", self.server_reader, self.writer, started_read=self.from_server))
        self.writer.close()
        await self.writer.wait_closed()

    async def exchange(self, data):
        while True:
            head, end, body = data.partition(b"\r\n\r\n")
            if BARE_LINE_FEED.search(head):
                self.writer.write(refusal("400 Bad Request", "text/plain",
                                          "A line of the request's head ends without a carriage return.\n"))
                return
            if end:
                break
            more = await self.reader.read(CHUNK) if len(data) <= HEAD_LIMIT else b""
            if not more:
                if len(data) > HEAD_LIMIT:
                    self.writer.write(refusal("431 Request Header Fields Too Large", "text/plain",
                                              f"The request's head is over {HEAD_LIMIT} bytes.\n"))
                return
            data += more
        request = Request(head, self.preview, self.inner_port_of)
        if not request.countable:
            self.writer.write(refusal("400 Bad Request", "text/plain", "The request's Content-Length is no number.\n"))
            return
        if self.from_server is not None and self.from_server.done():
            self.disconnect()
        if self.server_writer is None:
            await self.connect()
        port = self.preview.inner_port
        if self.server_writer is None:
            self.writer.write(request.no_answer(port, f"Nothing listens on port {port} yet"))
            return
        self.server_writer.write(request.head)
        self.sending = asyncio.ensure_future(self.send(body, request.length))
        self.sending.add_done_callback(lambda sending: sending.cancelled() or sending.exception())
        data, status = b"", 100
        while 100 <= status < 200 and status != 101:
            while b"\r\n\r\n" not in data and len(data) <= HEAD_LIMIT:
                try:
                    more = await (self.from_server or self.server_reader.read(CHUNK))
                except ConnectionError:
                    # a server that was killed resets the connection, which is no answer either
                    more = b""
                self.from_server = None
                if not more:
                    break
                data += more
            if not data:
                why = f"The server on port {port} ended the connection without an answer"
                self.writer.write(request.no_answer(port, why))
                return
            head, end, rest = data.partition(b"\r\n\r\n")
            first, headers = fields(head)
            match = STATUS_LINE.match(first)
            if not end or not match:
                break
            status = int(match.group(1))
            if status >= 200:
                data = request.answer(first, headers) + rest
            elif status != 101:
                self.writer.write(head + end)
                data = rest
        if status == 101:
            await asyncio.gather(self.sending, copy(data, self.server_reader, self.writer))
            return
        self.receiving = asyncio.ensure_future(copy(data, self.server_reader, self.writer))
        watched = [self.receiving] if request.length is None else [self.receiving, self.sending]
        done, _ = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
        if self.receiving not in done and self.sending.exception() is None:
            raise ConnectionAbortedError("the client left before the answer ended")
        await self.receiving

    # What follows a body of known length is a second request. It is read and dropped, so this
    # returns when the client ends the connection.
    async def send(self, body, length):
        await copy(body, self.reader, self.server_writer, length)
        while length is not None and await self.reader.read(CHUNK):
            pass


# Opening or closing a preview and ending a world each change the gateway's state in one step that waits for nothing,
# so they need no lock. Only the tunnel takes time: it is called after that step, one call at a time per preview.
class Gateway:
    def __init__(self):
        self.previews, self.worlds = {}, {}
        self.commands = 0
        self.unpublishing = set()
        self.idle = None

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.stopped = self.loop.create_future()
        os.makedirs(STATE, exist_ok=True)
        for name in os.listdir(STATE):
            if name.endswith(".json"):
                self.restore(f"{STATE}/{name}")
        result = await tunnel("sync", *map(str, sorted(self.previews)))
        if result and result[0]:
            print(f"preview-tunnel sync exited {result[0]}: {result[2]}", file=sys.stderr, flush=True)
        # cleanup_socket would remove the path of systemd's socket when this process ends
        await asyncio.start_unix_server(self.command, sock=socket.socket(fileno=SYSTEMD_SOCKET), cleanup_socket=False)
        self.idle_later()
        await self.stopped

    def idle_later(self, *_):
        if self.idle is not None:
            self.idle.cancel()
        self.idle = self.loop.call_later(IDLE_SECONDS, self.stop_if_idle)

    def stop_if_idle(self):
        if not self.previews and not self.commands and not self.unpublishing and not self.stopped.done():
            self.stopped.set_result(None)

    def world(self, name):
        if name in self.worlds:
            return self.worlds[name]
        holder = watched = None
        if name != "host":
            found = holder_of(name)
            if found is None:
                return None
            holder, watched = found
        world = self.worlds[name] = World(name, holder, watched)
        if watched is not None:
            self.loop.add_reader(watched, self.world_ended, world)
        return world

    def release(self, world):
        if not any(preview.world is world for preview in self.previews.values()):
            del self.worlds[world.name]
            world.close()

    def world_ended(self, world):
        # first, so that nothing that fails below leaves a reader on a pidfd that stays readable for good
        self.loop.remove_reader(world.watched)
        closing = [preview for preview in self.previews.values() if preview.world is world]
        self.close(closing)
        unpublishing = asyncio.ensure_future(self.unpublish(closing))
        self.unpublishing.add(unpublishing)
        unpublishing.add_done_callback(self.unpublishing.discard)
        unpublishing.add_done_callback(self.idle_later)

    def listen(self, preview):
        preview.listening.setblocking(False)
        self.previews[preview.port] = preview
        self.take_connections(preview)

    def take_connections(self, preview):
        if not preview.closed:
            self.loop.add_reader(preview.listening, self.accept, preview)

    def accept(self, preview):
        try:
            connection, _ = preview.listening.accept()
        except (BlockingIOError, InterruptedError, ConnectionAbortedError):
            # the client left before its connection was taken
            return
        except OSError as error:
            # Out of descriptors or memory, the connection stays waiting and the reader would fire without end.
            # asyncio's own server pauses the same way.
            self.loop.remove_reader(preview.listening)
            self.loop.call_later(ACCEPT_PAUSE_SECONDS, self.take_connections, preview)
            print(f"preview port {preview.port} takes no connection for {ACCEPT_PAUSE_SECONDS} s: {error.strerror}",
                  file=sys.stderr, flush=True)
            return
        # asyncio turns Nagle off only for sockets whose proto is IPPROTO_TCP, and create_server's report 0.
        # With Nagle on, a reply in several writes waits for the browser's delayed ACK, 40 ms each time.
        connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        carrying = asyncio.ensure_future(self.carry(preview, connection))
        preview.carries.add(carrying)
        carrying.add_done_callback(preview.carries.discard)

    def restore(self, path):
        listening = world = None
        try:
            with open(path, encoding="utf-8") as file:
                saved = json.load(file)
            inner_port, port, url = saved["inner_port"], saved["preview_port"], saved["url"].rstrip("/")
            tcp = saved.get("tcp", False)
            listening = socket.create_server(("127.0.0.1", port))
            world = self.world(saved["world"])
        except (OSError, ValueError, KeyError):
            pass
        if world is None:
            if listening:
                listening.close()
            os.unlink(path)
            return
        self.listen(Preview(world, inner_port, port, tcp, url, listening))

    def open(self, world_name, inner_port, tcp):
        world = self.world(world_name)
        if world is None:
            raise Failure(f"the world {world_name} has ended")
        try:
            with open(f"{STATE}/last", encoding="utf-8") as file:
                last = int(file.read())
        except (FileNotFoundError, ValueError):
            last = PORTS[-1]
        for step in range(1, len(PORTS) + 1):
            port = PORTS[(last - PORTS[0] + step) % len(PORTS)]
            if port in self.previews:
                continue
            try:
                listening = socket.create_server(("127.0.0.1", port))
            except OSError:
                continue
            with open(f"{STATE}/last", "w", encoding="utf-8") as file:
                file.write(f"{port}\n")
            preview = Preview(world, inner_port, port, tcp, f"{'tcp' if tcp else 'http'}://127.0.0.1:{port}", listening)
            self.listen(preview)
            preview.save()
            return preview
        self.release(world)
        raise Failure(f"every preview port from {PORTS[0]} to {PORTS[-1]} is taken; "
                      "tourikos-preview list shows this world's previews, and tourikos-preview close <port> ends one")

    def close(self, closing):
        for preview in closing:
            preview.closed = True
            del self.previews[preview.port]
            self.loop.remove_reader(preview.listening)
            preview.listening.close()
            for carrying in preview.carries:
                carrying.cancel()
            os.unlink(f"{STATE}/{preview.port}.json")
        for world in {preview.world for preview in closing}:
            self.release(world)

    # The tunnel is asked for every preview, as a failed open may have published one.
    # Returns the published addresses it didn't unpublish, each with its reason.
    async def unpublish(self, closed):
        left = []
        for preview in closed:
            async with preview.tunnel_calls:
                result = await tunnel("close", str(preview.port))
            if result and result[0]:
                print(f"preview-tunnel close {preview.port} exited {result[0]}: {result[2]}",
                      file=sys.stderr, flush=True)
                if preview.url != preview.local:
                    left.append(f"{preview.shown()}: {result[2] or f'preview-tunnel close exited {result[0]}'}")
        return left

    # Asked at every call, also for a published preview: a logout of the tunnel removes its address,
    # and a new login can publish it under another name.
    async def publish(self, preview):
        note = None
        async with preview.tunnel_calls:
            if not preview.closed:
                url = preview.local
                result = await tunnel("open", *(["--tcp"] if preview.tcp else []), str(preview.port))
                if result is None:
                    note = "the box has no tunnel, so this address opens only on the box itself"
                elif result[0] or not re.fullmatch(r"tcp://[^/\s]+" if preview.tcp else r"https?://[^/\s]+", result[1]):
                    note = (f"{result[2] or f'preview-tunnel open exited {result[0]}'}; "
                            "until then this address opens only on the box itself")
                else:
                    url = result[1]
                if url != preview.url and not preview.closed:
                    preview.url = url
                    preview.save()
        if preview.closed:
            raise Failure(f"the preview of port {preview.inner_port} was closed while it opened")
        return note

    async def answer(self, world_name, request):
        mine = {preview.inner_port: preview for preview in self.previews.values() if preview.world.name == world_name}
        if request["op"] == "list":
            return {"previews": [[port, mine[port].shown()] for port in sorted(mine)]}
        preview = mine.get(request["port"])
        if request["op"] == "close":
            closing = [preview] if preview else []
            self.close(closing)
            return {"closed": bool(preview), "left": await self.unpublish(closing)}
        tcp = request.get("tcp", False)
        if preview and preview.tcp != tcp:
            raise Failure(f"port {preview.inner_port} has a preview {'without' if tcp else 'with'} --tcp; "
                          f"tourikos-preview close {preview.inner_port} ends it")
        preview = preview or self.open(world_name, request["port"], tcp)
        note = await self.publish(preview)
        return {"url": preview.url, "local": preview.local, "note": note}

    async def command(self, reader, writer):
        self.commands += 1
        try:
            line = await reader.readline()
            if not line:
                return
            pid = struct.unpack("3i", writer.get_extra_info("socket").getsockopt(
                socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[0]
            with open(f"/proc/{pid}/cgroup", encoding="utf-8") as file:
                world = WORLD_CGROUP.search(file.read())
            try:
                reply = await self.answer(world.group(1) if world else "host", json.loads(line))
            except Failure as failure:
                reply = {"error": str(failure)}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()
            self.commands -= 1
            self.idle_later()

    async def carry(self, preview, connection):
        inner_port_of = {other.port: other.inner_port for other in self.previews.values()
                         if other.world is preview.world}
        carry = Carry(preview, inner_port_of, *await asyncio.open_connection(sock=connection))
        try:
            await carry.run()
        except OSError:
            pass
        finally:
            carry.close()


def ask(request):
    # a gateway that was stopping when the request came closes without an answer; systemd starts the next one
    for _ in range(2):
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.connect(SOCKET)
                connection.sendall(json.dumps(request).encode() + b"\n")
                with connection.makefile(encoding="utf-8") as file:
                    reply = file.readline()
        except OSError as error:
            raise Failure(f"can't reach the preview gateway at {SOCKET}: {error.strerror}; "
                          "systemctl --user status tourikos-previews.socket shows its state")
        if reply:
            reply = json.loads(reply)
            if "error" in reply:
                raise Failure(reply["error"])
            return reply
    raise Failure("the preview gateway closed the connection without an answer; "
                  "journalctl --user -u tourikos-previews shows why")


def port_in(word):
    if not (word.isascii() and word.isdigit()) or not 1 <= int(word) <= 65535:
        raise Usage(f"a port is a number from 1 to 65535: {word}")
    return int(word)


def qr_file(url, port, page):
    folder = os.environ.get("TOURIKOS_EVIDENCE_DIR") or os.path.expanduser(HOST_EVIDENCE)
    name = "-".join([f"preview-{port}", *re.findall(r"[A-Za-z0-9]+", page.split("?")[0])])
    path = os.path.join(folder, f"{name}.png")
    drawn = f"{path}.{os.getpid()}"
    try:
        os.makedirs(folder, exist_ok=True)
        code = os.waitstatus_to_exitcode(os.waitpid(
            os.posix_spawnp("qrencode", ["qrencode", "-s", "8", "-o", drawn, url], os.environ), 0)[1])
        if code:
            raise Failure(f"qrencode exited {code}")
        try:
            with open(path, "rb") as old, open(drawn, "rb") as new:
                same = old.read() == new.read()
        except FileNotFoundError:
            same = False
        # T3 shows an image by its inode, so a file that holds this code already is left alone
        if same:
            os.unlink(drawn)
        else:
            os.replace(drawn, path)
    except OSError as error:
        raise Failure(f"{error.strerror}: {error.filename or 'qrencode'}")
    return path


def preview(args):
    if args == ["list"]:
        previews = ask({"op": "list"})["previews"]
        for port, url in previews:
            print(port, url)
        if not previews:
            print("no previews", file=sys.stderr)
        return 0
    if args[:1] == ["close"] and len(args) == 2:
        port = port_in(args[1])
        reply = ask({"op": "close", "port": port})
        print(f"closed the preview of port {port}" if reply["closed"] else f"port {port} had no preview")
        for left in reply["left"]:
            print(f"note: the tunnel still publishes {left}; nothing answers there, "
                  "and the gateway unpublishes it when it next starts")
        return 0
    draw = args[:1] == ["--qr"]
    words = args[1:] if draw else args
    scheme = None
    if words[:1] == ["--tcp"]:
        if len(words) != 3 or not re.fullmatch(r"[a-z][a-z0-9+.-]*", words[1]):
            raise Usage("")
        scheme, words = words[1], words[2:]
    if not 1 <= len(words) <= (1 if scheme else 2) or words[0].startswith("-"):
        raise Usage("")
    port = port_in(words[0])
    path = "/" + words[1].lstrip("/") if len(words) == 2 else "/"
    reply = ask({"op": "open", "port": port, "tcp": bool(scheme)})
    shown = (lambda address: scheme + address.removeprefix("tcp")) if scheme else (lambda address: address + path)
    url = shown(reply["url"])
    print(url, flush=True)
    if reply["note"]:
        print(f"note: {reply['note']}")
        return 0
    try:
        print(f"qr: {qr_file(url, port, path)}")
    except Failure as failure:
        print(f"note: no QR code: {failure}")
        draw = False
    print(f"local: {shown(reply['local'])}", flush=True)
    if draw:
        os.execvp("qrencode", ["qrencode", "-t", "ANSIUTF8", url])
    return 0


def main():
    mode, args = sys.argv[1], sys.argv[2:]
    if mode == "serve":
        asyncio.run(Gateway().run())
        return 0
    if mode == "connect":
        connector(int(args[0]), int(args[1]))
        return 0
    if args in (["--help"], ["-h"]):
        print(USAGE)
        return 0
    try:
        return preview(args)
    except Usage as error:
        print(f"tourikos-preview: {error}\n{USAGE}" if str(error) else USAGE, file=sys.stderr)
        return 2
    except Failure as error:
        print(f"tourikos-preview: {error}", file=sys.stderr)
        return 1


sys.exit(main())
