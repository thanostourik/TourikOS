import contextlib
import os
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

RUNS = int(sys.argv[1])
SETTLE_SECONDS = 0.3
FOLDER = tempfile.TemporaryDirectory()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def new_path():
    handle, path = tempfile.mkstemp(dir=FOLDER.name)
    os.close(handle)
    os.unlink(path)
    return path


def write(path, text):
    with open(path, "a", encoding="utf-8") as file:
        file.write(text)
    return time.monotonic()


def start_job(stack):
    started = subprocess.run(["tourikos-job", "start", "--", "sleep", "1000"], check=True, capture_output=True,
                             text=True)
    number, pid = re.match(r"job (\d+): pid (\d+),", started.stdout).groups()
    stack.callback(subprocess.run, ["tourikos-job", "stop", number], capture_output=True)
    return number, int(pid)


def kill_job(pid):
    os.killpg(pid, signal.SIGKILL)
    return time.monotonic()


def port(stack):
    number = free_port()
    listener = stack.enter_context(socket.socket())
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    def hold():
        listener.bind(("127.0.0.1", number))
        listener.listen()
        return time.monotonic()

    return ["port", str(number)], hold, 0


def url(stack):
    number = free_port()

    def hold():
        server = HTTPServer(("127.0.0.1", number), Handler)
        stack.callback(server.server_close)
        stack.callback(server.shutdown)
        held = time.monotonic()
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return held

    return ["url", f"http://127.0.0.1:{number}/"], hold, 0


def file(stack):
    path = new_path()
    return ["file", path], lambda: write(path, ""), 0


def text(stack):
    path = new_path()
    write(path, "starting\nready soon\n")
    return ["text", r"ready on port \d+", path], lambda: write(path, "ready on port 3000\n"), 0


def exit(stack):
    child = subprocess.Popen(["sleep", "1000"])
    stack.callback(child.wait)

    def hold():
        child.kill()
        return time.monotonic()

    return ["exit", str(child.pid)], hold, 0


def job(stack):
    number, pid = start_job(stack)
    return ["job", number], lambda: kill_job(pid), 0


def command(stack):
    path = new_path()
    return ["--", "test", "-e", path], lambda: write(path, ""), 0


def job_died(stack):
    number, pid = start_job(stack)
    return ["--job", number, "port", str(free_port())], lambda: kill_job(pid), 1


failed = False
for case in (port, url, file, text, exit, job, command, job_died):
    reactions = []
    for _ in range(RUNS):
        with contextlib.ExitStack() as stack:
            args, hold, wanted = case(stack)
            waiter = subprocess.Popen(["tourikos-wait", "--timeout", "30", *args], stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True)
            time.sleep(SETTLE_SECONDS)
            early = waiter.poll()
            held = hold()
            output = waiter.communicate()[0]
            reactions.append((time.monotonic() - held) * 1000)
            if early is not None or waiter.returncode != wanted:
                failed = True
                print(f"{case.__name__}: exit {waiter.returncode}, wanted {wanted}, early {early}: {output.strip()}")
    print(f"{case.__name__} {max(reactions):.1f} {statistics.median(reactions):.1f}")
sys.exit(failed)
