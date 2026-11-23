import base64
import http.client
import os
import socket
import ssl
import statistics
import struct
import sys
import time

USAGE = """usage: check-gate.py tcp <host> <port>               what a new connection gives, and after how many ms
       check-gate.py udp <host> <port>               the same for two datagrams
       check-gate.py udp-echo <port>                 a listener on every address that sends each datagram back
       check-gate.py icmp <host>                     the same for one echo request
       check-gate.py dns [--tcp] [--from <port>] <server> <name> <type number>
       check-gate.py hold <host> <port> <count>      that many silent connections, open together for 1 s
       check-gate.py pipeline <url> <second host>    two requests on one connection, the second with that Host: how
                                                     many answers come back
       check-gate.py half-close <host> <count>       that many plain-HTTP requests by a client that then ends its
                                                     sending side: how many answers come back whole
       check-gate.py chunks <host>                   a chunked upload, once well formed and once with a chunk that
                                                     doesn't end with CRLF: the first line of each answer, and whether
                                                     it is a page of the gate
       check-gate.py websocket <host> [early]        an upgrade, then bytes both ways; with early, the client sends
                                                     its bytes right after the request, before the answer
       check-gate.py late <host> <placeholder> <handshaken file> <go file>
                                                     a TLS handshake, then a request with that placeholder once the go
                                                     file exists: the answer's body
       check-gate.py reset-in-body <host>            an upload that the client resets after 1 s, in the middle of
                                                     its body
       check-gate.py distrust <host> <ca file>       a TLS handshake by a client that trusts only that CA
       check-gate.py times <url> <count>             the median time of a request on a new connection, in ms"""
WAIT_SECONDS = 5


def family_of(host):
    return socket.AF_INET6 if ":" in host else socket.AF_INET


def elapsed(start):
    return f"{1000 * (time.perf_counter() - start):.1f} ms"


def tcp(host, port):
    start = time.perf_counter()
    try:
        connection = socket.create_connection((host, port), timeout=WAIT_SECONDS)
    except ConnectionRefusedError:
        return f"refused after {elapsed(start)}"
    except ConnectionResetError:
        return f"reset after {elapsed(start)}"
    except TimeoutError:
        return f"no answer after {elapsed(start)}"
    except OSError as error:
        return f"failed ({error.strerror}) after {elapsed(start)}"
    with connection:
        try:
            data = connection.recv(100)
        except ConnectionResetError:
            return f"reset after {elapsed(start)}"
        except TimeoutError:
            return f"connected and silent after {elapsed(start)}"
    if not data:
        return f"closed after {elapsed(start)}"
    return f"first bytes {data.strip().decode('latin-1')!r} after {elapsed(start)}"


def udp(host, port):
    start = time.perf_counter()
    with socket.socket(family_of(host), socket.SOCK_DGRAM) as sender:
        sender.settimeout(WAIT_SECONDS)
        try:
            sender.connect((host, port))
            sender.send(b"x" * 1200)
            # the kernel reports the first datagram's error on the next call
            time.sleep(0.05)
            sender.send(b"x" * 1200)
            sender.recv(100)
        except ConnectionRefusedError:
            return f"refused after {elapsed(start)}"
        except TimeoutError:
            return f"no answer after {elapsed(start)}"
        except OSError as error:
            return f"failed ({error.strerror}) after {elapsed(start)}"
    return f"answered after {elapsed(start)}"


def udp_echo(port):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
        listener.bind(("0.0.0.0", port))
        while True:
            data, peer = listener.recvfrom(65535)
            # the table refuses an answer to a peer it doesn't allow, and the listener has to outlive that
            try:
                listener.sendto(data, peer)
            except OSError:
                pass


def icmp(host):
    start = time.perf_counter()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP) as sender:
            sender.settimeout(WAIT_SECONDS)
            sender.sendto(b"\x08\0\xf7\xff\0\0\0\0", (host, 0))
            sender.recv(100)
    except PermissionError:
        return f"refused after {elapsed(start)}"
    except TimeoutError:
        return f"no answer after {elapsed(start)}"
    return f"answered after {elapsed(start)}"


def dns(server, name, kind, over_tcp, source=None):
    query = os.urandom(2) + struct.pack("!HHHHH", 0x0100, 1, 0, 0, 0)
    query += b"".join(bytes([len(label)]) + label.encode() for label in name.split(".")) + b"\0"
    query += struct.pack("!HH", kind, 1)
    start = time.perf_counter()
    try:
        with socket.socket(family_of(server), socket.SOCK_STREAM if over_tcp else socket.SOCK_DGRAM) as asker:
            asker.settimeout(WAIT_SECONDS)
            if source:
                asker.bind(("127.0.0.1", source))
            asker.connect((server, 53))
            if over_tcp:
                asker.sendall(struct.pack("!H", len(query)) + query)
                size, = struct.unpack("!H", asker.recv(2, socket.MSG_WAITALL))
                answer = asker.recv(size, socket.MSG_WAITALL)
            else:
                asker.send(query)
                answer = asker.recv(65535)
    except (ConnectionRefusedError, PermissionError):
        return f"refused after {elapsed(start)}"
    except TimeoutError:
        return f"no answer after {elapsed(start)}"
    count, = struct.unpack_from("!H", answer, 6)
    at = 12
    while answer[at]:
        at += 1 + answer[at]
    at += 5
    found = []
    for _ in range(count):
        while 0 < answer[at] < 192:
            at += 1 + answer[at]
        at += 2 if answer[at] >= 192 else 1
        record, _, _, size = struct.unpack_from("!HHIH", answer, at)
        at += 10
        if record == 1:
            found.append(socket.inet_ntoa(answer[at:at + 4]))
        elif record == 28:
            found.append(socket.inet_ntop(socket.AF_INET6, answer[at:at + 16]))
        else:
            found.append(f"type{record}")
        at += size
    return f"rcode {answer[3] & 15}: {' '.join(found) or 'empty'}"


def hold(host, port, count):
    held = [socket.create_connection((host, port), timeout=WAIT_SECONDS) for _ in range(count)]
    time.sleep(1)
    for connection in held:
        connection.close()
    return f"held {count} connections for 1 s"


def over_tls(host):
    context = ssl.create_default_context()
    return context.wrap_socket(socket.create_connection((host, 443), timeout=WAIT_SECONDS), server_hostname=host)


def pipeline(url, second_host):
    scheme, _, host = url.partition("://")
    with over_tls(host) if scheme == "https" else socket.create_connection((host, 80), WAIT_SECONDS) as connection:
        connection.sendall(f"GET /echo?request=first HTTP/1.1\r\nHost: {host}\r\n\r\n"
                           f"GET /echo?request=second HTTP/1.1\r\nHost: {second_host}\r\n\r\n".encode())
        answer = b""
        try:
            while data := connection.recv(65536):
                answer += data
        except (TimeoutError, ssl.SSLError, ConnectionResetError):
            pass
    answers = answer.count(b"HTTP/1.1 200")
    return f"{answers} answer{'' if answers == 1 else 's'}, the second request {'arrived' if b'request=second' in answer else 'did not arrive'}"


def half_close(host, count):
    whole = 0
    for _ in range(count):
        with socket.create_connection((host, 80), WAIT_SECONDS) as connection:
            connection.sendall(f"GET /bytes/100000 HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            connection.shutdown(socket.SHUT_WR)
            answer = b""
            try:
                while data := connection.recv(65536):
                    answer += data
            except (TimeoutError, ConnectionResetError):
                pass
        whole += len(answer.partition(b"\r\n\r\n")[2]) == 100000
    return f"{whole} of {count} answers came back whole"


def chunks(host):
    said = []
    for chunk_end in (b"\r\n", b"X\n"):
        with over_tls(host) as connection:
            connection.settimeout(2)
            connection.sendall(f"POST /sink HTTP/1.1\r\nHost: {host}\r\nTransfer-Encoding: chunked\r\n\r\n".encode()
                               + b"5\r\nhello" + chunk_end + b"0\r\n\r\n")
            try:
                answer = connection.recv(4096)
            except (TimeoutError, ssl.SSLError, ConnectionResetError):
                answer = b""
        said.append((answer.split(b"\r\n")[0].decode() or "no answer")
                    + (", a page of the gate" if b"\r\nX-Tourikos-Gate: refused\r\n" in answer else ""))
    return f"well formed: {said[0]}; a chunk without CRLF: {said[1]}"


def websocket(host, early):
    with over_tls(host) as connection:
        key = base64.b64encode(os.urandom(16)).decode()
        sent = os.urandom(3000)
        connection.sendall(f"GET /upgrade HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode()
                           + (sent if early else b""))
        head = b""
        while b"\r\n\r\n" not in head:
            data = connection.recv(4096)
            if not data:
                return f"closed after {head[:40]!r}"
            head += data
        status = head.split(b"\r\n")[0].decode()
        if " 101 " not in status:
            return status
        if not early:
            connection.sendall(sent)
        back = head.partition(b"\r\n\r\n")[2]
        try:
            while len(back) < len(sent):
                data = connection.recv(65536)
                if not data:
                    break
                back += data
        except TimeoutError:
            pass
    return f"101, and {'the bytes came back whole' if back == sent else f'{len(back)} of {len(sent)} bytes came back'}"


def late(host, placeholder, handshaken, go):
    with over_tls(host) as connection:
        open(handshaken, "w").close()
        while not os.path.exists(go):
            time.sleep(0.1)
        connection.sendall(f"GET /echo HTTP/1.1\r\nHost: {host}\r\nX-Api-Key: {placeholder}\r\n"
                           "Connection: close\r\n\r\n".encode())
        answer = b""
        while data := connection.recv(65536):
            answer += data
    return answer.partition(b"\r\n\r\n")[2].decode()


def reset_in_body(host):
    with over_tls(host) as connection:
        connection.sendall(f"POST /sink HTTP/1.1\r\nHost: {host}\r\nContent-Length: 1000000\r\n\r\n".encode()
                           + b"x" * 1000)
        time.sleep(1)
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    return "reset after 1,000 of 1,000,000 bytes"


def distrust(host, authority):
    context = ssl.create_default_context(cafile=authority)
    try:
        with context.wrap_socket(socket.create_connection((host, 443), timeout=WAIT_SECONDS), server_hostname=host):
            return "accepted the certificate"
    except ssl.SSLCertVerificationError as error:
        return f"refused the certificate ({error.verify_message})"


def times(url, count):
    scheme, _, rest = url.partition("://")
    host, _, path = rest.partition("/")
    context = ssl.create_default_context()
    taken = []
    for _ in range(count):
        start = time.perf_counter()
        if scheme == "https":
            connection = http.client.HTTPSConnection(host, timeout=WAIT_SECONDS, context=context)
        else:
            connection = http.client.HTTPConnection(host, timeout=WAIT_SECONDS)
        connection.request("GET", "/" + path, headers={"Connection": "close"})
        answer = connection.getresponse()
        answer.read()
        connection.close()
        if answer.status != 200:
            sys.exit(f"{url} answered {answer.status}")
        taken.append(1000 * (time.perf_counter() - start))
    return f"{statistics.median(taken):.2f}"


def main():
    args = sys.argv[1:]
    over_tcp = "--tcp" in args
    source = int(args.pop(args.index("--from") + 1)) if "--from" in args else None
    args = [arg for arg in args if arg not in ("--tcp", "--from")]
    if args[:1] == ["tcp"] and len(args) == 3:
        print(tcp(args[1], int(args[2])))
    elif args[:1] == ["udp"] and len(args) == 3:
        print(udp(args[1], int(args[2])))
    elif args[:1] == ["udp-echo"] and len(args) == 2:
        udp_echo(int(args[1]))
    elif args[:1] == ["icmp"] and len(args) == 2:
        print(icmp(args[1]))
    elif args[:1] == ["dns"] and len(args) == 4:
        print(dns(args[1], args[2], int(args[3]), over_tcp, source))
    elif args[:1] == ["hold"] and len(args) == 4:
        print(hold(args[1], int(args[2]), int(args[3])))
    elif args[:1] == ["pipeline"] and len(args) == 3:
        print(pipeline(args[1], args[2]))
    elif args[:1] == ["half-close"] and len(args) == 3:
        print(half_close(args[1], int(args[2])))
    elif args[:1] == ["chunks"] and len(args) == 2:
        print(chunks(args[1]))
    elif args[:1] == ["websocket"] and (len(args) == 2 or args[2:] == ["early"]):
        print(websocket(args[1], len(args) == 3))
    elif args[:1] == ["late"] and len(args) == 5:
        print(late(*args[1:]))
    elif args[:1] == ["reset-in-body"] and len(args) == 2:
        print(reset_in_body(args[1]))
    elif args[:1] == ["distrust"] and len(args) == 3:
        print(distrust(args[1], args[2]))
    elif args[:1] == ["times"] and len(args) == 3:
        print(times(args[1], int(args[2])))
    else:
        sys.exit(USAGE)


if __name__ == "__main__":
    main()
