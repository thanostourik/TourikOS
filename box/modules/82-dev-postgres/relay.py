import asyncio
import os
import socket
import struct
import subprocess
import sys

DEV_POSTGRES = sys.argv[1]
IPV4_MAPPED = "0000000000000000FFFF0000"
servers = {}


def over_ipv4(address):
    return len(address) == 13 or address.startswith(IPV4_MAPPED)


def socket_inode(port, family):
    local, remote = f":{port:04X}", ":1538"
    # a client on 127.0.0.1 may hold an IPv6 socket, as Java does: its row is in tcp6, at an IPv4-mapped address
    for table in filter(os.path.exists, ("/proc/self/net/tcp", "/proc/self/net/tcp6")):
        with open(table) as file:
            for row in (line.split() for line in file.readlines()[1:]):
                if (row[1].endswith(local) and row[2].endswith(remote)
                        and over_ipv4(row[1]) == (family == socket.AF_INET)):
                    return row[9]
    return None


def candidate_pids():
    with open("/proc/self/cgroup") as file:
        group = "/sys/fs/cgroup" + file.read().strip().partition("::")[2]
    for folder, _, _ in os.walk(group):
        try:
            with open(os.path.join(folder, "cgroup.procs")) as file:
                yield from file.read().split()
        except OSError:
            pass
    yield from (name for name in os.listdir("/proc") if name.isdigit())


def client_folder(port, family):
    inode = socket_inode(port, family)
    if inode:
        target = f"socket:[{inode}]"
        for pid in candidate_pids():
            try:
                if any(os.readlink(f"/proc/{pid}/fd/{fd}") == target for fd in os.listdir(f"/proc/{pid}/fd")):
                    return os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                continue
    raise RuntimeError("can't find the process that connected")


def git_dir(folder):
    try:
        result = subprocess.run(["git", "rev-parse", "--absolute-git-dir"], cwd=folder, capture_output=True, text=True)
    except OSError:
        result = None
    if not result or result.returncode:
        raise RuntimeError(f"{folder} is not in a git worktree, so it has no dev Postgres")
    return result.stdout.strip()


async def start(folder):
    process = await asyncio.create_subprocess_exec(DEV_POSTGRES, "start", cwd=folder, stdin=asyncio.subprocess.DEVNULL,
                                                   stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    output, errors = await process.communicate()
    if process.returncode:
        lines = errors.decode(errors="replace").splitlines() or [f"dev-postgres start exited {process.returncode}"]
        raise RuntimeError(lines[-1].removeprefix("tourikos: "))
    return output.decode().strip()


async def upstream(port, family):
    folder = await asyncio.to_thread(client_folder, port, family)
    worktree = await asyncio.to_thread(git_dir, folder)
    if worktree in servers:
        try:
            return await asyncio.open_unix_connection(servers[worktree])
        except (FileNotFoundError, ConnectionRefusedError):
            pass
    servers[worktree] = await start(folder)
    return await asyncio.open_unix_connection(servers[worktree])


async def pump(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()
    except OSError:
        writer.transport.abort()


def error_response(message):
    fields = b"SFATAL\0VFATAL\0C08006\0M" + message.encode() + b"\0\0"
    return b"E" + struct.pack("!i", len(fields) + 4) + fields


async def refuse(reader, writer, message):
    try:
        while True:
            length, code = struct.unpack("!ii", await reader.readexactly(8))
            await reader.readexactly(length - 8)
            if code not in (80877103, 80877104):
                break
            writer.write(b"N")
        writer.write(error_response(message))
        await writer.drain()
    except (asyncio.IncompleteReadError, OSError):
        pass
    writer.close()


async def handle(client_reader, client_writer):
    try:
        server_reader, server_writer = await upstream(client_writer.get_extra_info("peername")[1],
                                                      client_writer.get_extra_info("socket").family)
    except Exception as error:
        print(f"relay: {error}", file=sys.stderr, flush=True)
        await refuse(client_reader, client_writer, f"tourikos: {error}")
        return
    await asyncio.gather(pump(client_reader, server_writer), pump(server_reader, client_writer))
    server_writer.close()
    client_writer.close()


async def main():
    fds = range(3, 3 + int(os.environ["LISTEN_FDS"]))
    servers = [await asyncio.start_server(handle, sock=socket.socket(fileno=fd)) for fd in fds]
    await asyncio.gather(*(server.serve_forever() for server in servers))


asyncio.run(main())
