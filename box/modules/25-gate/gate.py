import collections
import glob
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import time

if sys.argv[1:2] == ["serve"]:
    import asyncio
    import base64
    import datetime
    import errno
    import functools
    import gc
    import itertools
    import signal
    import ssl
    import struct

    from asyncio import staggered
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CONFIG = "/etc/tourikos/gate"
LISTS = f"{CONFIG}/allow.d"
LOCAL_LIST = f"{LISTS}/50-local.conf"
MODE = f"{CONFIG}/mode"
SECRETS = f"{CONFIG}/secrets.d"
VALUES = "/var/lib/tourikos-gate/secrets"
CA_KEY = "/var/lib/tourikos-gate/ca/key.pem"
CA_CERTIFICATE = "/usr/local/share/ca-certificates/tourikos-gate.crt"
LOG = "/var/log/tourikos-gate/gate.log"
RUN = "/run/tourikos-gate"
FALLBACK_MARK = "/run/tourikos-gate-fallback"
TABLE = f"{os.path.dirname(os.path.realpath(__file__))}/table.nft"
UNITS = ("tourikos-gate.service", "tourikos-gate-table.service")
PORT = 15001
DNS_PORT = 15053
RESOLVER = ("127.0.0.53", 53)
RESOLV_CONF = "/etc/resolv.conf"
SINKHOLE = "198.18.0.1"
LOOPBACKS = ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1"))
SO_ORIGINAL_DST = 80
DNS_A = 1
DNS_AAAA = 28
DNS_HIDING_TYPES = (64, 65)
CHUNK = 65536
HEAD_LIMIT = 65536
PEEK_SECONDS = 10
AUDIT_PEEK_SECONDS = 0.5
HEAD_SECONDS = 30
CONNECT_SECONDS = 10
NEXT_ADDRESS_SECONDS = 0.25
RESOLVER_SECONDS = 5
LINGER_SECONDS = 2
ACCEPT_AGAIN_SECONDS = 0.1
TCP_NAME_SECONDS = 60
HANDED_SECONDS = 3600
MINTED_SECONDS = 30 * 86400
MINTED_LIMIT = 1024
STREAMS_PER_COLLECTION = 16
HOP_BY_HOP = ("connection", "keep-alive", "proxy-connection", "upgrade", "http2-settings")
NO_CREDENTIAL_USERS = ("", "x-access-token", "x-oauth-basic", "oauth2", "git", "token", "__token__")
LABEL = r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?"
NAME = re.compile(rf"(?:{LABEL}\.)*{LABEL}")
HOST_RULE = re.compile(rf"(\*\.)?((?:{LABEL}\.)*{LABEL})(?::(\d+))?")
TCP_RULE = re.compile(r"tcp (\S+):(\d+)")
LISTEN_RULE = re.compile(r"listen (\d+)")
PLACEHOLDER = re.compile(r"[A-Za-z0-9._~-]{8,}")
REQUEST_LINE = re.compile(r"([A-Z]+) (\S+) (HTTP/1\.[01])")
REQUEST_START = re.compile(rb"[A-Z]{1,16}( [^\r\n]*\r?)?")
HEADER = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+):[ \t]*(.*?)[ \t]*")
STATUS_LINE = re.compile(rb"HTTP/1\.[01] (\d{3})[ \r]")
CHUNK_SIZE = re.compile(rb"([0-9A-Fa-f]{1,8})\r\n")
PRIVATE = tuple(map(ipaddress.ip_network, (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16",
    "198.18.0.0/15", "224.0.0.0/4", "::/128", "::1/128", "fc00::/7", "fe80::/10", "ff00::/8")))
FALLBACK_TABLE = """table inet tourikos_gate
delete table inet tourikos_gate
table inet tourikos_gate {
  chain filter_output {
    type filter hook output priority filter; policy accept;
    meta skuid >= @UID@ jump gated_filter
  }

  chain gated_filter {
    tcp dport 53 reject with tcp reset
    udp dport 53 reject
    ip daddr 127.0.0.0/8 accept
    ip6 daddr ::1 accept
    meta l4proto tcp reject with tcp reset
    reject with icmpx admin-prohibited
  }
}
"""
USAGE = """usage: tourikos-gate status                          the mode, and whether the gate and its table are up
       tourikos-gate check <host>[:<port>]            what the gate does with a connection to that name
       tourikos-gate check tcp <host>:<port>          the same for a tcp rule
       tourikos-gate log [--refused] [-n <lines>]     the last connections
with sudo:
       tourikos-gate allow <rule>                     add a rule to 50-local.conf and apply it
       tourikos-gate forget <rule>                    remove one
       tourikos-gate mode audit|enforce               audit lets through what enforce would refuse, and logs it; on a
                                                      host with a secret it still refuses a request it can't read, and
                                                      one whose Host header names another host
       tourikos-gate reload                           read the rules, the mode, and the secrets again
rules: example.com   *.example.com   example.com:8443   tcp example.com:22   tcp 10.0.0.0/8:22   listen 3773
exit codes: 0 up, pass, or decrypt; 1 down or refuse; 2 usage error"""

Rule = collections.namedtuple("Rule", "kind text source name wildcard port network")
Secret = collections.namedtuple("Secret", "name placeholder hosts value")


class Usage(Exception):
    pass


class Malformed(Exception):
    pass


def port_of(text):
    port = int(text)
    if not 0 < port < 65536:
        raise ValueError(f"{text} is no port")
    return port


def is_address(text):
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def private_reason(name, addresses):
    for text in addresses:
        address = ipaddress.ip_address(text)
        if any((getattr(address, "ipv4_mapped", None) or address) in network for network in PRIVATE):
            return f"{name} resolves to a private address, {text}"
    return ""


def rule_of(line, source=""):
    text = " ".join(line.lower().split())
    if match := LISTEN_RULE.fullmatch(text):
        return Rule("listen", text, source, None, False, port_of(match.group(1)), None)
    if match := TCP_RULE.fullmatch(text):
        host, port = match.group(1), port_of(match.group(2))
        try:
            return Rule("tcp", text, source, None, False, port, ipaddress.ip_network(host.strip("[]"), strict=False))
        except ValueError:
            pass
        if not NAME.fullmatch(host):
            raise ValueError(f"{host} is no name, address, or range")
        return Rule("tcp", text, source, host, False, port, None)
    if match := HOST_RULE.fullmatch(text):
        if is_address(match.group(2)):
            raise ValueError(f"an address needs a tcp rule, such as: tcp {match.group(2)}:{match.group(3) or 443}")
        return Rule("host", text, source, match.group(2), bool(match.group(1)),
                    port_of(match.group(3)) if match.group(3) else None, None)
    raise ValueError(f"'{line.strip()}' is no rule")


def secret_host(text):
    rule = rule_of(text)
    if rule.kind != "host" or rule.port is not None:
        raise ValueError(f"'{text}' is no host: give a name or *.name, with no port")
    return rule


def checked_value(value):
    if len(value) < 8 or any(byte in value for byte in b"\r\n\0"):
        raise ValueError("the value has fewer than 8 characters or holds a line break")
    return value


def names(name, wildcard, asked):
    return asked.endswith("." + name) if wildcard else asked == name


class State:
    def __init__(self, with_values):
        self.problems = []
        self.rules = []
        for path in sorted(glob.glob(f"{LISTS}/*.conf")):
            try:
                with open(path, encoding="utf-8") as file:
                    lines = file.read().splitlines()
            except (OSError, ValueError) as error:
                self.problems.append((os.path.basename(path), f"can't be read: {error}"))
                continue
            for line in lines:
                line = line.partition("#")[0].strip()
                if not line:
                    continue
                try:
                    self.rules.append(rule_of(line, os.path.basename(path)))
                except ValueError as error:
                    self.problems.append((os.path.basename(path), str(error)))
        try:
            with open(MODE, encoding="utf-8") as file:
                self.mode = "audit" if file.read().strip() == "audit" else "enforce"
        except (OSError, ValueError):
            self.mode = "enforce"
        self.refusal = "would-refuse" if self.mode == "audit" else "refuse"
        self.secrets = []
        for path in sorted(glob.glob(f"{SECRETS}/*.json")):
            name = os.path.basename(path)[:-5]
            try:
                self.secrets.append(self.secret(name, path, with_values))
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.problems.append((name, f"the secret is skipped: {error!r}"))

    def secret(self, name, path, with_values):
        with open(path, encoding="utf-8") as file:
            fields = json.load(file)
        placeholder, hosts = fields["placeholder"], []
        if not isinstance(placeholder, str) or not PLACEHOLDER.fullmatch(placeholder):
            raise ValueError("the placeholder needs at least 8 characters of A-Z a-z 0-9 . _ ~ -")
        if not isinstance(fields["hosts"], list) or not fields["hosts"] or \
                not all(isinstance(host, str) for host in fields["hosts"]):
            raise ValueError("hosts is no list of names")
        for host in fields["hosts"]:
            rule = secret_host(host)
            hosts.append((rule.name, rule.wildcard))
        value = ""
        if with_values:
            with open(f"{VALUES}/{name}", "rb") as file:
                value = checked_value(file.read()).decode("latin-1")
        return Secret(name, placeholder, hosts, value)

    def host_rule(self, name, port):
        for rule in self.rules:
            if rule.kind == "host" and names(rule.name, rule.wildcard, name) and \
                    (rule.port == port or rule.port is None and port in (80, 443)):
                return rule
        return None

    def name_port(self, port):
        return port in (80, 443) or any(rule.kind == "host" and rule.port == port for rule in self.rules)

    def resolves(self, name):
        own = socket.gethostname().lower()
        return name in ("localhost", own, own.partition(".")[0]) or name.endswith(".localhost") or any(
            rule.kind == "host" and names(rule.name, rule.wildcard, name) or
            rule.kind == "tcp" and rule.name == name for rule in self.rules)

    def secrets_of(self, name):
        return [secret for secret in self.secrets
                if any(names(host, wildcard, name) for host, wildcard in secret.hosts)]

    def verdict(self, name, port):
        rule = self.host_rule(name, port)
        if rule is None:
            return self.refusal, None, "not on the allowlist"
        return ("decrypt" if self.secrets_of(name) else "pass"), rule, ""

    def tcp_rule(self, address, port, addresses_of):
        target = ipaddress.ip_address(address)
        for rule in self.rules:
            if rule.kind != "tcp" or rule.port != port:
                continue
            if rule.network is not None and target in rule.network or \
                    rule.network is None and address in addresses_of(rule.name):
                return rule
        return None


def allow_command(port, name=None, address=None):
    if name is None:
        return f"sudo tourikos-gate allow tcp {f'[{address}]' if ':' in address else address}:{port}"
    return f"sudo tourikos-gate allow {name}" + ("" if port in (80, 443) else f":{port}")


def gated_uids(user):
    import pwd
    uid = pwd.getpwnam(user).pw_uid
    uids = [str(uid)]
    try:
        file = open("/etc/subuid", encoding="utf-8")
    except FileNotFoundError:
        return uids
    with file:
        for line in file:
            owner, _, span = line.strip().partition(":")
            start, _, count = span.partition(":")
            if owner in (user, str(uid)) and start.isdigit() and count.isdigit():
                uids.append(f"{start}-{int(start) + int(count) - 1}")
    return uids


def load_table(user):
    import pwd
    uid = pwd.getpwnam(user).pw_uid
    try:
        state = State(False)
        ports = sorted({rule.port for rule in state.rules if rule.kind == "listen"})
        with open(TABLE, encoding="utf-8") as file:
            table = file.read()
        table = table.replace("@UIDS@", ", ".join(gated_uids(user)))
        table = table.replace("@LISTEN@", f"elements = {{ {', '.join(map(str, ports))} }}" if ports else "")
        table = table.replace("@UDP@", "meta l4proto udp accept" if state.mode == "audit" else "")
        subprocess.run(["nft", "-f", "-"], input=table, text=True, check=True)
    except Exception as error:
        subprocess.run(["nft", "-f", "-"], input=FALLBACK_TABLE.replace("@UID@", str(uid)), text=True, check=True)
        open(FALLBACK_MARK, "w").close()
        sys.exit(f"tourikos-gate: the table can't be loaded ({error}). The fallback table is in its place: every "
                 f"packet of {user}'s uid and of every uid above it is rejected, unless it goes to loopback and is "
                 "no DNS query.")
    if os.path.exists(FALLBACK_MARK):
        os.remove(FALLBACK_MARK)


def host_and_port(text, default=None):
    host, colon, port = text.rpartition(":")
    if not colon or "]" in port:
        host, port = text, default
    try:
        return host.strip("[]").lower(), port_of(port)
    except (TypeError, ValueError):
        raise Usage(f"tourikos-gate: {text} needs a port, as in example.com:443")


def resolved_now(name):
    try:
        return {info[4][0] for info in socket.getaddrinfo(name, None, type=socket.SOCK_STREAM)}
    except OSError:
        return set()


def check(args):
    state = State(False)
    if args[:1] == ["tcp"] and len(args) == 2:
        host, port = host_and_port(args[1])
        rule = None
        for address in ([host] if is_address(host) else sorted(resolved_now(host))):
            rule = rule or state.tcp_rule(address, port, resolved_now)
        rule = rule or next((one for one in state.rules if one.kind == "tcp" and one.port == port
                             and one.name == host), None)
        verdict, reason = ("pass", "") if rule else (state.refusal, "no tcp rule")
    elif len(args) == 1:
        host, port = host_and_port(args[0], 443)
        if is_address(host) or not NAME.fullmatch(host):
            raise Usage(f"tourikos-gate: {host} is no host name; for an address: tourikos-gate check tcp "
                        f"{f'[{host}]' if ':' in host else host}:{port}")
        verdict, rule, reason = state.verdict(host, port)
        if verdict in ("pass", "decrypt") and (private := private_reason(host, sorted(resolved_now(host)))):
            verdict, reason = state.refusal, private
    else:
        raise Usage(USAGE)
    why = reason or f"rule '{rule.text}' in {rule.source}"
    print(f"{verdict} {host}:{port} ({why})")
    return 0 if verdict in ("pass", "decrypt") else 1


def log_lines(args):
    refused, count = False, 20
    while args:
        word = args.pop(0)
        if word == "--refused":
            refused = True
        elif word == "-n" and args and args[0].isdigit():
            count = int(args.pop(0))
        else:
            raise Usage(USAGE)
    lines = collections.deque(maxlen=count)
    try:
        file = open(LOG, encoding="utf-8")
    except FileNotFoundError:
        return 0
    with file:
        for line in file:
            try:
                entry = json.loads(line)
                parts = [entry["time"], entry["verdict"], entry["name"] or entry["address"] or "-"]
                if entry["port"]:
                    parts[2] += f":{entry['port']}"
                if refused and entry["verdict"] not in ("refuse", "would-refuse"):
                    continue
                if entry["rule"]:
                    parts.append(f"rule='{entry['rule']}'")
                if entry["secrets"]:
                    parts.append(f"secrets={','.join(entry['secrets'])}")
                if entry["reason"]:
                    parts.append(f"({entry['reason']})")
            except (ValueError, KeyError, TypeError):
                continue
            lines.append(" ".join(parts))
    for line in lines:
        print(line)
    return 0


def local_rules():
    try:
        with open(LOCAL_LIST, encoding="utf-8") as file:
            return file.read().splitlines()
    except FileNotFoundError:
        return []


def write_local_rules(lines):
    with open(LOCAL_LIST + ".new", "w", encoding="utf-8") as file:
        file.writelines(line + "\n" for line in lines)
    os.chmod(LOCAL_LIST + ".new", 0o644)
    os.replace(LOCAL_LIST + ".new", LOCAL_LIST)


def reload(table=False):
    subprocess.run(["systemctl", "try-reload-or-restart", UNITS[0]], check=True)
    if table:
        subprocess.run(["systemctl", "reload-or-restart", UNITS[1]], check=True)


def change(args):
    table = args == ["reload"]
    if os.geteuid():
        print(f"tourikos-gate: {args[0]} changes the box's rules: run it with sudo", file=sys.stderr)
        return 1
    if args[0] in ("allow", "forget") and len(args) > 1:
        try:
            rule = rule_of(" ".join(args[1:]))
        except ValueError as error:
            raise Usage(f"tourikos-gate: {error}")
        lines = local_rules()
        held = [line for line in lines if " ".join(line.partition("#")[0].lower().split()) == rule.text]
        if args[0] == "allow" and not held:
            write_local_rules(lines + [rule.text])
            table = rule.kind == "listen"
        elif args[0] == "forget" and not held:
            print(f"tourikos-gate: {LOCAL_LIST} holds no rule '{rule.text}'", file=sys.stderr)
            return 1
        elif args[0] == "forget":
            write_local_rules([line for line in lines if line not in held])
            table = rule.kind == "listen"
    elif args[0] == "mode" and args[1:] in (["audit"], ["enforce"]):
        with open(MODE, "w", encoding="utf-8") as file:
            file.write(args[1] + "\n")
        table = True
    elif args != ["reload"]:
        raise Usage(USAGE)
    try:
        reload(table)
    except subprocess.CalledProcessError:
        print("tourikos-gate: the change is stored, but the gate or its table did not take it. See: systemctl status "
              + " ".join(UNITS), file=sys.stderr)
        return 1
    return 0


def status():
    state = State(False)
    up = [subprocess.run(["systemctl", "is-active", "--quiet", unit]).returncode == 0 for unit in UNITS]
    fallback = os.path.exists(FALLBACK_MARK)
    print(f"mode: {state.mode}")
    print(f"gate: {'up' if up[0] else 'down'}")
    if fallback:
        print("table: the fallback, which rejects everything of the box user (the table could not be loaded)")
    else:
        print(f"table: {'loaded' if up[1] else 'not loaded'}")
    print(f"rules: {len(state.rules)}")
    print(f"secrets: {len(state.secrets)}")
    return 0 if all(up) and not fallback else 1


def command(args):
    if args == ["status"]:
        return status()
    if args[:1] == ["check"]:
        return check(args[1:])
    if args[:1] == ["log"]:
        return log_lines(args[1:])
    if args[:1] and args[0] in ("allow", "forget", "mode", "reload"):
        return change(args)
    raise Usage(USAGE)


def notify(message):
    path = os.environ.get("NOTIFY_SOCKET")
    if not path:
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
        channel.sendto(message.encode(), "\0" + path[1:] if path.startswith("@") else path)


class Mint:
    def __init__(self):
        with open(CA_KEY, "rb") as file:
            self.ca_key = serialization.load_pem_private_key(file.read(), None)
        with open(CA_CERTIFICATE, "rb") as file:
            self.ca = x509.load_pem_x509_certificate(file.read())
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.contexts = {}
        with open(os.open(f"{RUN}/minted.key", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as file:
            file.write(self.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()))

    def context(self, name):
        now = time.time()
        expires, context = self.contexts.get(name, (0, None))
        if expires > now:
            return context
        if len(self.contexts) >= MINTED_LIMIT:
            self.contexts.clear()
        started = datetime.datetime.fromtimestamp(now - 3600, datetime.timezone.utc)
        alternative = x509.IPAddress(ipaddress.ip_address(name)) if is_address(name) else x509.DNSName(name)
        certificate = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name[:64])]))
            .issuer_name(self.ca.subject)
            .public_key(self.key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(started)
            .not_valid_after(started + datetime.timedelta(seconds=MINTED_SECONDS))
            .add_extension(x509.SubjectAlternativeName([alternative]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(self.ca_key.public_key()), critical=False)
            .sign(self.ca_key, hashes.SHA256()))
        # ssl loads a certificate only from a file; nothing awaits between the write and the load
        with open(f"{RUN}/minted.crt", "wb") as file:
            file.write(certificate.public_bytes(serialization.Encoding.PEM))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(f"{RUN}/minted.crt", f"{RUN}/minted.key")
        context.set_alpn_protocols(["http/1.1"])
        self.contexts[name] = (now + MINTED_SECONDS / 2, context)
        return context


class Request:
    def __init__(self, head):
        text = head[:-4].decode("latin-1")
        first, *lines = text.split("\r\n")
        if re.search(r"[\r\n\0]", text.replace("\r\n", "")):
            raise Malformed("a line of the request's head doesn't end with a carriage return and a line feed")
        match = REQUEST_LINE.fullmatch(first)
        if not match or not (match.group(2).startswith("/") or match.group(2) == "*"):
            raise Malformed("the request's first line is no method, path, and HTTP/1.1")
        self.method, self.target, self.version = match.groups()
        self.headers = []
        for line in lines:
            match = HEADER.fullmatch(line)
            if not match:
                raise Malformed("a line of the request's head is no header")
            self.headers.append(match.groups())
        hosts = self.all("host")
        if len(hosts) != 1:
            raise Malformed("the request needs exactly one Host header")
        self.host = hosts[0].rpartition(":")[0] if re.search(r":\d*$", hosts[0]) else hosts[0]
        self.host = self.host.strip("[]").lower().removesuffix(".")
        lengths, codings = set(self.all("content-length")), self.all("transfer-encoding")
        self.chunked = bool(codings)
        self.length = 0
        if codings and (lengths or [coding.lower() for coding in codings] != ["chunked"]):
            raise Malformed("the request's Transfer-Encoding is not chunked alone")
        if lengths:
            if len(lengths) != 1 or not re.fullmatch(r"\d{1,18}", min(lengths)):
                raise Malformed("the request's Content-Length is no single number")
            self.length = int(min(lengths))
        tokens = [token.strip().lower() for value in self.all("connection") for token in value.split(",")]
        self.websocket = "upgrade" in tokens and [value.lower() for value in self.all("upgrade")] == ["websocket"]

    def all(self, name):
        return [value for key, value in self.headers if key.lower() == name]

    def basic(self, encoded):
        try:
            return base64.b64decode(encoded.strip(), validate=True).decode("latin-1")
        except ValueError:
            return None

    def own(self, credential, placeholders):
        scheme, space, rest = credential.partition(" ")
        if not space:
            return credential in placeholders
        if scheme.lower() != "basic":
            return rest.strip() in placeholders
        user, _, password = (self.basic(rest) or "").partition(":")
        if password in placeholders:
            return user in placeholders or user in NO_CREDENTIAL_USERS
        return user in placeholders and password in ("", "x-oauth-basic")

    def foreign(self, secrets):
        placeholders = {secret.placeholder for secret in secrets}
        return any(not self.own(credential, placeholders) for credential in self.all("authorization"))

    def swap(self, secrets):
        swapped = set()
        fill = replacer({secret.placeholder: secret.value for secret in secrets})
        names = {secret.placeholder: secret.name for secret in secrets}

        def filled(text):
            return fill(text, lambda placeholder: swapped.add(names[placeholder]))

        headers = []
        for key, value in self.headers:
            scheme, _, encoded = value.partition(" ")
            decoded = self.basic(encoded) if key.lower() == "authorization" and scheme.lower() == "basic" else None
            if decoded is None:
                value = filled(value)
            else:
                value = f"{scheme} {base64.b64encode(filled(decoded).encode('latin-1')).decode()}"
            headers.append((key, value))
        self.headers = headers
        return sorted(swapped)

    def head(self):
        kept = self.headers
        if not self.websocket:
            kept = [(key, value) for key, value in kept if key.lower() not in HOP_BY_HOP] + [("Connection", "close")]
        lines = [f"{self.method} {self.target} {self.version}", *(f"{key}: {value}" for key, value in kept), "", ""]
        return "\r\n".join(lines).encode("latin-1")


def replacer(table):
    if not table:
        return lambda text, found=None: text
    pattern = re.compile("|".join(map(re.escape, sorted(table, key=len, reverse=True))))

    def replace(text, found=None):
        def one(match):
            if found:
                found(match.group())
            return table[match.group()]
        return pattern.sub(one, text)
    return replace


def page(status, text, kind="refused"):
    body = f"tourikos-gate: {text}\n".encode()
    return (f"HTTP/1.1 {status}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {len(body)}\r\n"
            f"X-Tourikos-Gate: {kind}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n").encode() + body


def not_allowed(port, name, address):
    return page("403 Forbidden", f"{name or address} is not on this box's allowlist, so the request was not sent. "
                "Retrying won't help. If the task needs this host, ask the user to run: "
                + allow_command(port, name, address))


def without_values(head, secrets):
    scrub = replacer({secret.value: secret.placeholder for secret in secrets})
    return scrub(head.decode("latin-1")).encode("latin-1")


def closing(head):
    first, *lines = head[:-4].split(b"\r\n")
    kept = [line for line in lines if line.partition(b":")[0].strip().lower().decode("latin-1") not in HOP_BY_HOP]
    return b"\r\n".join([first, *kept, b"Connection: close", b"", b""])


def original_destination(client):
    if client.family == socket.AF_INET6:
        raw = client.getsockopt(socket.IPPROTO_IPV6, SO_ORIGINAL_DST, 28)
        return socket.inet_ntop(socket.AF_INET6, raw[8:24]), struct.unpack_from("!H", raw, 2)[0]
    raw = client.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    return socket.inet_ntoa(raw[4:8]), struct.unpack_from("!H", raw, 2)[0]


def server_name(hello):
    try:
        at = 5 + 4 + 2 + 32
        at += 1 + hello[at]
        at += 2 + int.from_bytes(hello[at:at + 2], "big")
        at += 1 + hello[at]
        end = at + 2 + int.from_bytes(hello[at:at + 2], "big")
        at += 2
        while at + 4 <= end:
            kind = int.from_bytes(hello[at:at + 2], "big")
            size = int.from_bytes(hello[at + 2:at + 4], "big")
            if kind == 0:
                length = int.from_bytes(hello[at + 7:at + 9], "big")
                return hello[at + 9:at + 9 + length].decode("ascii").lower()
            at += 4 + size
    except (IndexError, ValueError):
        pass
    return None


def first_bytes(data):
    if data[:1] == b"\x16":
        if len(data) < 5:
            return None
        size = 5 + int.from_bytes(data[3:5], "big")
        if data[1] != 3 or size > HEAD_LIMIT:
            return "other", b""
        return ("tls", data[:size]) if len(data) >= size else None
    line, end, _ = data.partition(b"\r\n")
    if not (REQUEST_LINE.fullmatch(line.decode("latin-1")) if end else REQUEST_START.fullmatch(line)):
        return "other", b""
    head, end, _ = data.partition(b"\r\n\r\n")
    if not end:
        return None if len(data) < HEAD_LIMIT else ("other", b"")
    return "http", head + end


async def readable(loop, connection):
    ready = loop.create_future()

    def wake():
        loop.remove_reader(connection)
        ready.set_result(None)

    loop.add_reader(connection, wake)
    try:
        await ready
    finally:
        loop.remove_reader(connection)


async def peeked(loop, client, seconds):
    seen = 0
    try:
        async with asyncio.timeout(seconds):
            while True:
                client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVLOWAT, seen + 1)
                await readable(loop, client)
                data = client.recv(HEAD_LIMIT, socket.MSG_PEEK)
                if len(data) <= seen:
                    return "other", b""
                seen = len(data)
                if first := first_bytes(data):
                    return first
    except TimeoutError:
        return "silent", b""
    finally:
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVLOWAT, 1)


async def looked_up(loop, name, port):
    try:
        async with asyncio.timeout(RESOLVER_SECONDS):
            infos = await loop.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    except OSError:
        return []
    found = list(dict.fromkeys(info[4][0] for info in infos))
    first = [address for address in found if (":" in address) == (":" in found[0])]
    other = [address for address in found if address not in first]
    return [address for pair in itertools.zip_longest(first, other) for address in pair if address]


async def attempt(loop, address, port):
    upstream = socket.socket(socket.AF_INET6 if ":" in address else socket.AF_INET, socket.SOCK_STREAM)
    try:
        upstream.setblocking(False)
        upstream.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        await loop.sock_connect(upstream, (address, port))
    except BaseException:
        upstream.close()
        raise
    return upstream


# asyncio's own Happy Eyeballs, as create_connection runs it, but over the addresses the gate judged: create_connection
# would look the name up again, and the name could answer another address the second time
async def connected(loop, addresses, port):
    upstream, _, errors = await staggered.staggered_race(
        [functools.partial(attempt, loop, address, port) for address in addresses], NEXT_ADDRESS_SECONDS)
    if upstream is None:
        raise OSError(", ".join(map(str, errors)) or "the name has no address")
    return upstream


async def pump(loop, source, sink):
    buffer = memoryview(bytearray(CHUNK))
    try:
        while size := await loop.sock_recv_into(source, buffer):
            await loop.sock_sendall(sink, buffer[:size])
        sink.shutdown(socket.SHUT_WR)
    except OSError:
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


async def relayed(loop, client, addresses, port):
    async with asyncio.timeout(CONNECT_SECONDS):
        upstream = await connected(loop, addresses, port)
    try:
        await asyncio.gather(pump(loop, client, upstream), pump(loop, upstream, client))
    finally:
        upstream.close()


def reset(client):
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    client.close()


async def streams(loop, client, context):
    reader = asyncio.StreamReader(limit=HEAD_LIMIT, loop=loop)
    protocol = asyncio.StreamReaderProtocol(reader, loop=loop)
    transport, _ = await loop.connect_accepted_socket(
        lambda: protocol, client, ssl=context, ssl_handshake_timeout=HEAD_SECONDS if context else None,
        ssl_shutdown_timeout=LINGER_SECONDS if context else None)
    return reader, asyncio.StreamWriter(transport, protocol, reader, loop)


async def tls_streams(loop, client, name, port, address, rule):
    try:
        return await streams(loop, client, MINT.context(name or address))
    except OSError:
        log("error", name, port, address, rule,
            reason="the client didn't accept the box CA's certificate, or ended the TLS handshake")
        raise


# asyncio's streams die in reference cycles, and each cycle holds a TLS transport's 256 KiB buffer until the collector
# runs. The collector counts objects, not bytes: 500 decrypted connections held 200 MB before this.
def streams_ended():
    global ENDED_STREAMS
    ENDED_STREAMS += 1
    if ENDED_STREAMS % STREAMS_PER_COLLECTION == 0:
        gc.collect()


async def head_of(reader):
    try:
        async with asyncio.timeout(HEAD_SECONDS):
            return await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, OSError):
        return None


async def answered(reader, writer, response):
    writer.write(response)
    try:
        # a client may still be sending its body, and closing over unread bytes resets the connection before it
        # read the page
        async with asyncio.timeout(LINGER_SECONDS):
            await writer.drain()
            while await reader.read(CHUNK):
                pass
            writer.close()
            await writer.wait_closed()
    except (TimeoutError, OSError):
        pass


async def refused(reader, writer, response):
    try:
        if await head_of(reader) is not None:
            await answered(reader, writer, response)
    finally:
        writer.transport.abort()
        streams_ended()


async def copy(reader, writer, limit=None):
    while limit is None or limit:
        data = await reader.read(CHUNK if limit is None else min(CHUNK, limit))
        if not data:
            return
        writer.write(data)
        await writer.drain()
        if limit is not None:
            limit -= len(data)


async def copy_chunks(reader, writer):
    while True:
        line = await reader.readline()
        match = CHUNK_SIZE.fullmatch(line)
        if not match:
            raise Malformed("a chunk of the request's body has no plain size")
        writer.write(line)
        size = int(match.group(1), 16)
        if not size:
            while (line := await reader.readline()) not in (b"\r\n", b""):
                writer.write(line)
            writer.write(b"\r\n")
            await writer.drain()
            return
        await copy(reader, writer, size)
        if await reader.readexactly(2) != b"\r\n":
            raise Malformed("a chunk of the request's body doesn't end with a carriage return and a line feed")
        writer.write(b"\r\n")


# What follows the body is a second request, read and dropped until the client ends. A plain client that ends only its
# sending side still gets the answer. A TLS client doesn't: asyncio's TLS transport closes on the client's close_notify.
# What follows a WebSocket request stays unread, and reaches the real host only after a 101.
async def send_body(request, reader, writer, upstream_writer):
    try:
        if request.chunked:
            await copy_chunks(reader, upstream_writer)
        else:
            await copy(reader, upstream_writer, request.length)
        while not request.websocket and await reader.read(CHUNK):
            pass
    except OSError:
        # a real host that stops taking the body may still answer; only a client that is gone ends the exchange
        if writer.is_closing():
            raise


async def answer_head(request, secrets, upstream_reader, writer):
    while True:
        try:
            head = await upstream_reader.readuntil(b"\r\n\r\n")
            status = int(STATUS_LINE.match(head).group(1))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, AttributeError, OSError):
            return None
        head = without_values(head, secrets)
        if not 100 <= status < 200 or status == 101 and request.websocket:
            return status, head
        writer.write(head)
        await writer.drain()


def started(coroutine):
    task = asyncio.ensure_future(coroutine)
    task.add_done_callback(lambda done: done.cancelled() or done.exception())
    return task


async def while_sending(sending, task):
    await asyncio.wait([sending, task], return_when=asyncio.FIRST_COMPLETED)
    if sending.done():
        await sending
    return await task


async def exchange(loop, request, secrets, context, addresses, reader, writer, entry):
    name = entry["name"]
    try:
        async with asyncio.timeout(CONNECT_SECONDS):
            upstream_reader, upstream_writer = await asyncio.open_connection(
                sock=await connected(loop, addresses, entry["port"]), ssl=context,
                server_hostname=name if context else None, ssl_handshake_timeout=CONNECT_SECONDS if context else None,
                limit=HEAD_LIMIT)
    except OSError as error:
        await answered(reader, writer, page("502 Bad Gateway", f"the gate can't reach {name}: {error}", "error"))
        return
    upstream_writer.write(request.head())
    tasks = [sending := started(send_body(request, reader, writer, upstream_writer)),
             answering := started(answer_head(request, secrets, upstream_reader, writer))]
    answer_begun = False
    try:
        answer = await while_sending(sending, answering)
        if answer is None:
            sending.cancel()
            await asyncio.wait([sending])
            await answered(reader, writer, page(
                "502 Bad Gateway", f"{name} ended the connection without an answer the gate can read.", "error"))
            return
        status, head = answer
        answer_begun = True
        if status == 101:
            writer.write(head)
            await sending
            tasks += [started(copy(reader, upstream_writer)), started(copy(upstream_reader, writer))]
            await asyncio.wait(tasks[2:], return_when=asyncio.FIRST_COMPLETED)
            return
        writer.write(closing(head))
        tasks.append(receiving := started(copy(upstream_reader, writer)))
        await while_sending(sending, receiving)
        writer.close()
        await writer.wait_closed()
    except Malformed as error:
        log("refuse", reason=str(error), **entry)
        if not answer_begun:
            answering.cancel()
            await answered(reader, writer, page("400 Bad Request", f"{error}, so the request was not sent."))
    except (OSError, asyncio.IncompleteReadError):
        # the client or the real host went away
        pass
    finally:
        for task in tasks:
            task.cancel()
        upstream_writer.transport.abort()


async def decrypted(loop, client, addresses, reason, name, port, address, rule):
    entry = {"name": name, "port": port, "address": address, "rule": rule}
    reader, writer = await tls_streams(loop, client, **entry)
    try:
        head = await head_of(reader)
        if head is None:
            log("refuse", reason="no request the gate can read", **entry)
            return
        try:
            request = Request(head)
        except Malformed as error:
            log("refuse", reason=str(error), **entry)
            await answered(reader, writer, page("400 Bad Request", f"{error}, so the request was not sent."))
            return
        if request.host != name:
            log("refuse", reason=f"the Host header names {request.host!r}", **entry)
            await answered(reader, writer, page(
                "403 Forbidden", f"the Host header must name {name}, the host this connection is for, so the request "
                "was not sent."))
            return
        state = STATE
        secrets = state.secrets_of(name)
        if request.foreign(secrets) and state.mode == "enforce":
            log("refuse", reason="a credential that is not the box's", **entry)
            await answered(reader, writer, page(
                "403 Forbidden", f"{name} takes only the box's own credentials, so the request was not sent. "
                "Retrying with this token won't help. Use the placeholder that 'tourikos-secret list' shows for "
                "this host."))
            return
        if request.foreign(secrets):
            reason = "a credential that is not the box's"
        log("would-refuse" if reason else "decrypt", secrets=request.swap(secrets), reason=reason, **entry)
        await exchange(loop, request, secrets, UPSTREAM_TLS, addresses, reader, writer, entry)
    finally:
        writer.transport.abort()
        streams_ended()


async def plain(loop, client, request, addresses, name, port, address, rule):
    reader, writer = await streams(loop, client, None)
    try:
        # carried() read the request from the bytes it peeked, and this takes them off the stream
        await reader.readuntil(b"\r\n\r\n")
        await exchange(loop, request, [], None, addresses, reader, writer,
                       {"name": name, "port": port, "address": address, "rule": rule})
    finally:
        writer.transport.abort()
        streams_ended()


RESOLVED = {}
HANDED = {}
ENDED_STREAMS = 0


async def resolve_tcp_names(loop, state, port):
    now = time.monotonic()
    for rule in state.rules:
        if rule.kind == "tcp" and rule.port == port and rule.name and RESOLVED.get(rule.name, (0, None))[0] < now:
            try:
                found = {info[4][0] for info in await loop.getaddrinfo(rule.name, None, type=socket.SOCK_STREAM)}
            except OSError:
                found = RESOLVED.get(rule.name, (0, set()))[1]
            RESOLVED[rule.name] = (now + TCP_NAME_SECONDS, found)


def addresses_of(name):
    now = time.monotonic()
    return RESOLVED[name][1] | {address for address, expires in HANDED.get(name, {}).items() if expires > now}


async def carried(loop, client):
    state = STATE
    try:
        address, port = original_destination(client)
    except OSError:
        return
    if (address, port) == client.getsockname()[:2]:
        return
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    await resolve_tcp_names(loop, state, port)
    if rule := state.tcp_rule(address, port, addresses_of):
        log("pass", port=port, address=address, rule=rule)
        await relayed(loop, client, [address], port)
        return
    if not state.name_port(port):
        log(state.refusal, port=port, address=address, reason="no rule for this address and port")
        if state.mode == "audit":
            await relayed(loop, client, [address], port)
        else:
            reset(client)
        return
    kind, first = await peeked(loop, client, AUDIT_PEEK_SECONDS if state.mode == "audit" else PEEK_SECONDS)
    try:
        request = Request(first) if kind == "http" else None
    except Malformed as error:
        log(state.refusal, port=port, address=address, reason=str(error))
        if state.mode == "audit":
            await relayed(loop, client, [address], port)
        else:
            await refused(*await streams(loop, client, None),
                          page("400 Bad Request", f"{error}, so the request was not sent."))
        return
    name = request.host if request else server_name(first) if kind == "tls" else None
    name = (name or "").rstrip(".")
    response = None
    if not name or is_address(name):
        name, verdict, rule, reason = None, state.refusal, None, f"no name in the first bytes ({kind})"
        if address == SINKHOLE:
            response = page("403 Forbidden", "this connection names no host, so the request was not sent.")
    elif not NAME.fullmatch(name):
        name, verdict, rule, reason = None, state.refusal, None, f"the name in the first bytes is no host name ({kind})"
        response = page("403 Forbidden", "the name this connection asks for is no host name, so the request was not "
                        "sent.")
    else:
        verdict, rule, reason = state.verdict(name, port)
    if verdict == "decrypt" and kind != "tls":
        verdict, reason = state.refusal, "plain HTTP to a host with a secret"
        response = page("403 Forbidden", f"{name} takes HTTPS only on this box, so the request was not sent. Send it "
                        "over https:// instead.")
    addresses = [address]
    if name and verdict != "refuse":
        addresses = await looked_up(loop, name, port)
        if verdict in ("pass", "decrypt") and (private := private_reason(name, addresses)):
            reason = private
            response = page("403 Forbidden", f"{private}, so the request was not sent. Retrying won't help. If the "
                            f"task needs this host, ask the user to run: sudo tourikos-gate allow tcp {name}:{port}")
            if verdict == "pass" or state.mode == "enforce":
                verdict = state.refusal
    if verdict == "decrypt":
        await decrypted(loop, client, addresses, reason, name, port, address, rule)
        return
    log(verdict, name, port, address, rule, reason=reason)
    if request and name and verdict in ("pass", "would-refuse"):
        await plain(loop, client, request, addresses, name, port, address, rule)
    elif verdict in ("pass", "would-refuse"):
        await relayed(loop, client, addresses, port)
    elif kind == "tls":
        await refused(*await tls_streams(loop, client, name, port, address, rule),
                      response or not_allowed(port, name, address))
    elif kind == "http":
        await refused(*await streams(loop, client, None), response or not_allowed(port, name, address))
    else:
        reset(client)


async def handle(loop, client):
    try:
        await carried(loop, client)
    except Exception as error:
        print(f"a connection ended on {error!r}", file=sys.stderr, flush=True)
    finally:
        client.close()


async def accept(loop, listener):
    tasks = set()
    while True:
        try:
            client, _ = await loop.sock_accept(listener)
        except OSError as error:
            print(f"a connection was not accepted: {error!r}", file=sys.stderr, flush=True)
            await asyncio.sleep(ACCEPT_AGAIN_SECONDS)
            continue
        task = loop.create_task(handle(loop, client))
        tasks.add(task)
        task.add_done_callback(tasks.discard)


def question(data):
    if len(data) < 12 or data[2] & 0x80 or data[4:6] != b"\0\1":
        raise ValueError("no query with one question")
    at, labels = 12, []
    while size := data[at]:
        if size > 63:
            raise ValueError("a compressed name")
        labels.append(data[at + 1:at + 1 + size].decode("ascii").lower())
        at += 1 + size
    return ".".join(labels), struct.unpack_from("!H", data, at + 1)[0], at + 5


def own_answer(data, end, address=None):
    record = b"\xc0\x0c" + struct.pack("!HHIH", DNS_A, 1, 0, 4) + socket.inet_aton(address) if address else b""
    flags = 0x8080 | (data[2] & 0x01) << 8
    return data[:2] + struct.pack("!HHHHH", flags, 1, 1 if record else 0, 0, 0) + data[12:end] + record


def answered_addresses(data, at):
    found = set()
    for _ in range(struct.unpack_from("!H", data, 6)[0]):
        while 0 < data[at] < 192:
            at += 1 + data[at]
        at += 2 if data[at] else 1
        kind, group, _, size = struct.unpack_from("!HHIH", data, at)
        at += 10
        if (kind, group, size) == (DNS_A, 1, 4):
            found.add(socket.inet_ntoa(data[at:at + 4]))
        elif (kind, group, size) == (DNS_AAAA, 1, 16):
            found.add(socket.inet_ntop(socket.AF_INET6, data[at:at + 16]))
        at += size
    return found


# Not for the record's own lifetime: a client may connect long after it asked, from a runtime or a pool that keeps
# the address. An hour covers those, and bounds how long an address the name gave up stays open on the rule's port.
def remember_handed(name, answer, end):
    now = time.monotonic()
    kept = {address: expires for address, expires in HANDED.get(name, {}).items() if expires > now}
    # an answer the gate can't read is still the resolver's: the client gets it, and no address is remembered
    try:
        kept.update(dict.fromkeys(answered_addresses(answer, end), now + HANDED_SECONDS))
    except (IndexError, struct.error, OSError):
        pass
    HANDED[name] = kept


async def asked_resolver(loop, data, tcp):
    async with asyncio.timeout(RESOLVER_SECONDS):
        if tcp:
            reader, writer = await asyncio.open_connection(*RESOLVER)
            try:
                writer.write(struct.pack("!H", len(data)) + data)
                size, = struct.unpack("!H", await reader.readexactly(2))
                return await reader.readexactly(size)
            finally:
                writer.close()
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as resolver:
            resolver.setblocking(False)
            await loop.sock_connect(resolver, RESOLVER)
            await loop.sock_sendall(resolver, data)
            return await loop.sock_recv(resolver, 65535)


def search_domains():
    try:
        with open(RESOLV_CONF) as file:
            lines = [line.split() for line in file]
    except OSError:
        return set()
    return {domain.lower().rstrip(".") for words in lines if words[:1] in (["search"], ["domain"])
            for domain in words[1:]}


def own_name_searched(name):
    head, _, domain = name.partition(".")
    return head == socket.gethostname().lower().partition(".")[0] and domain in search_domains()


async def dns_answer(loop, data, tcp):
    state = STATE
    name, kind, end = question(data)
    if state.mode != "audit" and not state.resolves(name):
        # a lookup of the bare host name asks it under each search domain first; an empty answer, not the sinkhole,
        # sends the lookup on to the bare name, which systemd-resolved answers with the box's own addresses
        sinkhole = kind == DNS_A and not own_name_searched(name)
        return own_answer(data, end, SINKHOLE if sinkhole else None)
    if kind in DNS_HIDING_TYPES:
        return own_answer(data, end)
    answer = await asked_resolver(loop, data, tcp)
    if any(rule.kind == "tcp" and rule.name == name for rule in state.rules):
        remember_handed(name, answer, end)
    return answer


class DnsOverUdp:
    def connection_made(self, transport):
        self.transport = transport
        self.answering = set()

    def connection_lost(self, error):
        pass

    def error_received(self, error):
        pass

    def datagram_received(self, data, peer):
        task = asyncio.ensure_future(self.answer(data, peer))
        self.answering.add(task)
        task.add_done_callback(self.answering.discard)

    async def answer(self, data, peer):
        # a query the gate can't read or can't get answered gets no answer, as from a resolver that is down
        try:
            self.transport.sendto(await dns_answer(asyncio.get_running_loop(), data, False), peer)
        except (ValueError, IndexError, struct.error, OSError, TimeoutError):
            pass


async def dns_over_tcp(reader, writer):
    try:
        while True:
            size, = struct.unpack("!H", await reader.readexactly(2))
            answer = await dns_answer(asyncio.get_running_loop(), await reader.readexactly(size), True)
            writer.write(struct.pack("!H", len(answer)) + answer)
            await writer.drain()
    except (asyncio.IncompleteReadError, ValueError, IndexError, struct.error, OSError, TimeoutError):
        pass
    finally:
        writer.close()


def log(verdict, name=None, port=None, address=None, rule=None, secrets=(), reason=""):
    now = datetime.datetime.now(datetime.timezone.utc)
    LOG_FILE.write(json.dumps({
        "time": now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z", "verdict": verdict,
        "name": name, "port": port, "address": address, "rule": rule.text if rule else None,
        "secrets": list(secrets), "reason": reason}) + "\n")


def read_state():
    global STATE, UPSTREAM_TLS
    UPSTREAM_TLS = ssl.create_default_context()
    UPSTREAM_TLS.set_alpn_protocols(["http/1.1"])
    STATE = State(True)
    for name, problem in STATE.problems:
        log("skip", name, reason=problem)


def reloaded():
    notify(f"RELOADING=1\nMONOTONIC_USEC={time.monotonic_ns() // 1000}")
    read_state()
    notify("READY=1")


async def serve():
    global LOG_FILE, MINT
    loop = asyncio.get_running_loop()
    LOG_FILE = open(LOG, "a", buffering=1, encoding="utf-8")
    MINT = Mint()
    read_state()
    gc.freeze()
    loop.add_signal_handler(signal.SIGHUP, reloaded)
    accepting = []
    for family, address in LOOPBACKS:
        # a box without IPv6 can't create that family's socket
        try:
            listener = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            continue
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        # with IPv6 switched off by sysctl the socket can be created, and its loopback address doesn't exist
        try:
            listener.bind((address, PORT))
        except OSError as error:
            if error.errno != errno.EADDRNOTAVAIL:
                raise
            listener.close()
            continue
        listener.listen(1024)
        listener.setblocking(False)
        accepting.append(accept(loop, listener))
        await loop.create_datagram_endpoint(DnsOverUdp, local_addr=(address, DNS_PORT), family=family)
        await asyncio.start_server(dns_over_tcp, address, DNS_PORT, family=family)
    if not accepting:
        sys.exit("tourikos-gate: neither 127.0.0.1 nor ::1 can be bound")
    notify("READY=1")
    await asyncio.gather(*accepting)


def main():
    args = sys.argv[1:]
    try:
        if args == ["serve"]:
            asyncio.run(serve())
        elif args[:1] == ["table"] and len(args) == 2:
            load_table(args[1])
        else:
            sys.exit(command(args))
    except Usage as error:
        print(error, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
