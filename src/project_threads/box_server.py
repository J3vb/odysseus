"""Runs the commands of threads, closed off from Odysseus and from each other.

This is the only program in a container of its own, see docker-compose.override.yml. The container
has no data of Odysseus in it, and the one for normal commands has no network. In there, Landlock
gives every command only its own copy of the code, its own home folder and a temporary folder that goes
away with it, so it cannot touch another thread. Without Landlock nothing runs.

The third one, for commands that may reach devices at home, has the network of home_gate.py. It runs
nothing as long as that network still has a way out to the internet.

It uses only the standard library and is never imported by the rest of Odysseus, except by tests.

    python -I box_server.py <threads folder> <folder for the socket> [home]
"""
from __future__ import annotations

import codecs
import ctypes
import hmac
import json
import os
import re
import resource
import secrets
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

SOCKET, KEY = "box.sock", "key"
MAX_SECONDS = 30 * 60
MIN_FREE_BYTES = 3 * 1024**3
MAX_FILE_BYTES = 4 * 1024**3
MAX_OUTPUT_BYTES = 50 * 1024**2
MAX_REQUEST_BYTES = 200_000
_STOP_S = 10
_FOLDER = re.compile(r"[A-Za-z0-9]+/[A-Za-z0-9]+")
# The threads folder once more, under a short name. The address of a socket has room for 107 characters, and the path of a
# copy alone takes that already. Programs may start here, just as in the copy itself; in /tmp they may not.
SHORT = "/t"
_TEMPORARY = "tmp"
_LEFT_BEHIND_S = MAX_SECONDS + 5 * 60

# Landlock, see https://docs.kernel.org/userspace-api/landlock.html
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446
_NEEDED_VERSION = 3
_EXECUTE, _WRITE, _READ, _LIST, _TRUNCATE = 1, 2, 4, 8, 1 << 14
_EVERYTHING = (1 << 15) - 1
_ON_FILES = _EXECUTE | _WRITE | _READ | _TRUNCATE
_LOOK = _EXECUTE | _READ | _LIST
SYSTEM_FOLDERS = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/opt", "/proc", "/sys", "/var/lib", "/var/cache")
_NO_NEW_PRIVILEGES, _CHILD_SUBREAPER = 38, 36
_KEYS = "BOX_KEYS"
_KEY_NAME = re.compile(r"[A-Z][A-Z0-9_]{1,63}")


class _Ruleset(ctypes.Structure):
    _fields_ = [("files", ctypes.c_uint64), ("network", ctypes.c_uint64), ("scoped", ctypes.c_uint64)]


class _PathRule(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"
    _fields_ = [("allowed", ctypes.c_uint64), ("folder", ctypes.c_int32)]


_libc = ctypes.CDLL(None, use_errno=True)
_libc.syscall.restype = ctypes.c_long


def _kernel(*arguments) -> int:
    result = _libc.syscall(*(ctypes.c_long(value) if isinstance(value, int) else value for value in arguments))
    if result < 0:
        number = ctypes.get_errno()
        raise OSError(number, os.strerror(number))
    return result


def _process_setting(option: int) -> None:
    if _libc.prctl(option, ctypes.c_ulong(1), ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0)):
        raise OSError(ctypes.get_errno(), "prctl")


def landlock_version() -> int:
    try:
        return _kernel(_CREATE_RULESET, None, 0, 1)
    except OSError:
        return 0


def close_off(own: list[str]) -> None:
    """From here on this process and its children reach only these folders and the programs of the system."""
    version = landlock_version()
    if version < _NEEDED_VERSION:
        raise RuntimeError("This computer cannot close off commands (Landlock is missing)")
    rules = _Ruleset(_EVERYTHING, 0, 3 if version >= 6 else 0)
    size = 24 if version >= 6 else 16 if version >= 4 else 8
    ruleset = _kernel(_CREATE_RULESET, ctypes.byref(rules), size, 0)
    allowed = [(folder, _EVERYTHING) for folder in (*own, "/tmp", "/dev/shm")]
    allowed += [(folder, _LOOK) for folder in SYSTEM_FOLDERS]
    allowed.append(("/dev", _READ | _LIST | _WRITE | _TRUNCATE))
    for path, access in allowed:
        try:
            folder = os.open(path, os.O_PATH | os.O_CLOEXEC)
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(os.fstat(folder).st_mode):
            access &= _ON_FILES
        _kernel(_ADD_RULE, ruleset, 1, ctypes.byref(_PathRule(access, folder)), 0)
        os.close(folder)
    _process_setting(_NO_NEW_PRIVILEGES)
    _kernel(_RESTRICT_SELF, ruleset, 0)
    os.close(ruleset)


def _environment(home: str, temporary: str) -> dict[str, str]:
    tools = [f"{home}/.local/bin", f"{home}/.npm-global/bin"]
    system = ["/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"]
    # Where node lives when it is not in one of the folders above.
    node = shutil.which("node")
    return {
        "PATH": ":".join(dict.fromkeys([*tools, *system, *([os.path.dirname(node)] if node else [])])),
        "HOME": home, "TMPDIR": temporary, "USER": "odysseus", "LOGNAME": "odysseus",
        "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1", "CI": "true",
        "PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "NPM_CONFIG_PREFIX": f"{home}/.npm-global", "NPM_CONFIG_UPDATE_NOTIFIER": "false", "NPM_CONFIG_FUND": "false",
        "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "Odysseus", "GIT_AUTHOR_EMAIL": "odysseus@localhost",
        "GIT_COMMITTER_NAME": "Odysseus", "GIT_COMMITTER_EMAIL": "odysseus@localhost",
    }


# Inside one command

def _children() -> list[int]:
    me, found = os.getpid(), []
    if not os.path.isdir("/proc"):
        return found
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as handle:
                    parent = handle.read().rpartition(")")[2].split()[1]
            except (OSError, IndexError):
                continue
            if int(parent) == me:
                found.append(int(name))
    return found


def _kill(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def supervise(repo: str, home: str, temporary: str, command: str, keys: dict[str, str]) -> int:
    """Run one command and end everything it started, also what it left behind in the background."""
    _process_setting(_CHILD_SUBREAPER)
    ready_to_stop = {signal.SIGTERM, signal.SIGCHLD}
    signal.pthread_sigmask(signal.SIG_BLOCK, ready_to_stop)
    child = os.fork()
    if not child:
        try:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, ready_to_stop)
            os.setsid()
            # Python ignores this signal, and programs would take that over. With pipefail, cat | head would then fail.
            signal.signal(signal.SIGPIPE, signal.SIG_DFL)
            os.nice(5)
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_FILE_BYTES, MAX_FILE_BYTES))
            os.chdir(repo)
            close_off([repo, home, temporary])
            os.execve("/bin/bash", ["bash", "-o", "pipefail", "-c", command], {**keys, **_environment(home, temporary)})
        except BaseException as exc:
            os.write(2, f"The command did not start: {exc}\n".encode())
            os._exit(126)
    code = 128 + signal.SIGTERM
    while signal.sigwait(ready_to_stop) == signal.SIGCHLD:
        done, status = 0, 0
        while True:
            try:
                pid, value = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                break
            if not pid:
                break
            if pid == child:
                done, status = pid, value
        if done:
            result = os.waitstatus_to_exitcode(status)
            code = result if result >= 0 else 128 - result
            break
    while True:
        for pid in _children():
            _kill(pid)
        try:
            os.waitpid(-1, 0)
        except ChildProcessError:
            return code


# The network at home

def has_way_out(routes: str, routes_v6: str) -> bool:
    """If this container can reach the internet, by its own tables in /proc/net."""
    if any(line.split()[1] == line.split()[7] == "00000000" for line in routes.splitlines()[1:]):
        return True
    # Every system has an entry on "lo" that refuses everything. That is not a way out.
    return any(line.split()[1] == "00" and line.split()[-1] != "lo" for line in routes_v6.splitlines())


# The addresses of a home network, those of Tailscale, and those that a device gives itself. See online_gate.py.
_NOT_FOR_INTERNET = (("10.0.0.0", "255.0.0.0"), ("172.16.0.0", "255.240.0.0"), ("192.168.0.0", "255.255.0.0"),
                     ("100.64.0.0", "255.192.0.0"), ("169.254.0.0", "255.255.0.0"))
_REFUSES = 0x0200


def is_kept_away(routes: str, routes_v6: str) -> bool:
    """If this container cannot reach the home network or the computer it runs on, by its own tables in /proc/net."""
    def address(value: str) -> str:
        return socket.inet_ntoa(int(value, 16).to_bytes(4, sys.byteorder))

    refused, out = set(), set()
    for line in routes.splitlines()[1:]:
        _, target, via, flags, _, _, _, mask = line.split()[:8]
        if int(flags, 16) & _REFUSES:
            refused.add((address(target), address(mask)))
        elif target == mask == "00000000":
            out.add((address(via), "255.255.255.255"))
    # With IPv6 a device gives itself an address, and with that the computer next to it can be reached.
    return {*_NOT_FOR_INTERNET, *out} <= refused and not any(line.split()[-1] != "lo" for line in routes_v6.splitlines())


def _table(name: str) -> str:
    try:
        with open(f"/proc/net/{name}", encoding="ascii") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _follow_the_gate() -> None:
    """When the container of the gate starts again it has a new network, and this one still the old one."""
    def is_there() -> bool:
        return any(name != "lo" for _, name in socket.if_nameindex())

    while not is_there():
        time.sleep(1)
    while is_there():
        time.sleep(2)
    print("The network is gone, starting again", flush=True)
    os._exit(1)


# The server

def _remove(folder: str) -> None:
    """Remove a temporary folder, also when the command took its own rights away. It never follows a link."""
    try:
        os.chmod(folder, 0o700, follow_symlinks=False)
    except (OSError, NotImplementedError):
        pass
    for place, folders, _ in os.walk(folder):
        for name in folders:
            path = os.path.join(place, name)
            if not os.path.islink(path):
                try:
                    os.chmod(path, 0o700)
                except OSError:
                    pass
    shutil.rmtree(folder, ignore_errors=True)


class Box:
    def __init__(self, threads: str, folder: str, kind: str = "", short: str = SHORT) -> None:
        self.at_home, self.online = kind == "home", kind == "online"
        self.threads = os.path.realpath(threads)
        self.folder = folder
        self.short = short
        self.key = secrets.token_hex(32)
        self._running: set[int] = set()
        self._starting = threading.Lock()
        self._listener: socket.socket | None = None

    def listen(self) -> None:
        if landlock_version() < _NEEDED_VERSION:
            raise SystemExit("This computer cannot close off commands (Landlock is missing)")
        _process_setting(_CHILD_SUBREAPER)
        address = os.path.join(self.folder, SOCKET)
        os.umask(0o077)
        # Commands of threads can reach this socket too, but Landlock keeps the key away from them.
        with open(os.path.join(self.folder, f"{KEY}.new"), "w", encoding="ascii") as handle:
            handle.write(self.key)
        os.replace(handle.name, os.path.join(self.folder, KEY))
        try:
            os.unlink(address)
        except FileNotFoundError:
            pass
        self._listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._listener.bind(address)
        self._listener.listen(32)
        os.umask(0o022)

    def serve(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            threading.Thread(target=self._answer, args=(connection,), daemon=True).start()

    def close(self) -> None:
        self._listener.close()
        for pid in list(self._running):
            _kill(pid)
        self._kill_strays()

    def _answer(self, connection: socket.socket) -> None:
        with connection:
            try:
                connection.settimeout(30)
                request = self._read(connection)
                if not hmac.compare_digest(str(request.get("key", "")).encode(), self.key.encode()):
                    self._send(connection, {"error": "wrong key"})
                elif self.at_home and has_way_out(_table("route"), _table("ipv6_route")):
                    self._send(connection, {"error": "the network at home is not closed off yet"})
                elif self.online and not is_kept_away(_table("route"), _table("ipv6_route")):
                    self._send(connection, {"error": "the home network is not closed off yet for a command with internet"})
                elif "command" not in request:
                    self._send(connection, {"ready": True})
                else:
                    self._run(connection, request)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                try:
                    self._send(connection, {"error": str(exc) or exc.__class__.__name__})
                except OSError:
                    pass

    @staticmethod
    def _read(connection: socket.socket) -> dict:
        data = b""
        while not data.endswith(b"\n"):
            part = connection.recv(65536)
            if not part or len(data) > MAX_REQUEST_BYTES:
                raise ValueError("The request is not complete")
            data += part
        request = json.loads(data)
        if not isinstance(request, dict):
            raise ValueError("The request is not valid")
        return request

    @staticmethod
    def _send(connection: socket.socket, message: dict) -> None:
        connection.sendall(json.dumps(message).encode() + b"\n")

    def _places(self, folder: str) -> tuple[str, str]:
        if not _FOLDER.fullmatch(folder):
            raise ValueError("The folder is not valid")
        place = os.path.join(self.threads, folder)
        repo, home = os.path.join(place, "repo"), os.path.join(place, "home")
        if os.path.realpath(repo) != repo or not os.path.isdir(repo):
            raise ValueError("The copy of the code was not found")
        os.makedirs(home, exist_ok=True)
        if os.path.realpath(home) != home:
            raise ValueError("The home folder is not valid")
        return repo, home

    def _temporary(self, home: str) -> str:
        """A new empty folder with a short path, for one command. Without the short name it is in the home folder."""
        place = os.path.join(self.short if os.path.isdir(self.short) else home, _TEMPORARY)
        os.makedirs(place, mode=0o700, exist_ok=True)
        if os.path.realpath(place) != place:
            raise ValueError("The temporary folder is not valid")
        for name in os.listdir(place):
            # From a container that was stopped halfway. No command takes this long.
            old = os.path.join(place, name)
            try:
                if time.time() - os.lstat(old).st_mtime > _LEFT_BEHIND_S:
                    _remove(old)
            except OSError:
                pass
        folder = os.path.join(place, secrets.token_hex(4))
        os.mkdir(folder, 0o700)
        return folder

    def _free(self) -> int:
        return shutil.disk_usage(self.threads).free

    def _run(self, connection: socket.socket, request: dict) -> None:
        repo, home = self._places(str(request["folder"]))
        keys = request.get("keys") or {}
        if not all(_KEY_NAME.fullmatch(name) and isinstance(value, str) for name, value in keys.items()):
            raise ValueError("The keys are not valid")
        if self._free() < MIN_FREE_BYTES:
            self._send(connection, {"code": None, "why": "space"})
            return
        temporary = self._temporary(home)
        try:
            code, why, connected = self._follow(connection, request, repo, home, temporary, keys)
        finally:
            _remove(temporary)
        if connected:
            self._send(connection, {"code": code, "why": why})

    def _follow(self, connection: socket.socket, request: dict, repo: str, home: str, temporary: str,
                keys: dict[str, str]) -> tuple[int | None, str, bool]:
        """Run it and pass on what it prints. Returns the exit code, why it was stopped, and if anyone still listens."""
        deadline = time.monotonic() + max(1, min(int(request["seconds"]), MAX_SECONDS))
        with self._starting:
            process = subprocess.Popen(
                [sys.executable, "-I", os.path.abspath(__file__), "--inside", repo, home, temporary, str(request["command"])],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                start_new_session=True, env={"PATH": os.environ.get("PATH", os.defpath), _KEYS: json.dumps(keys)})
            self._running.add(process.pid)
        why, asked_to_stop, seen, looked = "", 0.0, 0, 0.0
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        connected = True
        try:
            while True:
                watched = [process.stdout, connection] if connected and not why else [process.stdout]
                ready, _, _ = select.select(watched, [], [], 0.5)
                if process.stdout in ready:
                    data = os.read(process.stdout.fileno(), 32768)
                    if not data:
                        break
                    seen += len(data)
                    text = decoder.decode(data)
                    if text and connected and seen <= MAX_OUTPUT_BYTES:
                        try:
                            self._send(connection, {"out": text})
                        except OSError:
                            connected = False
                now, reason = time.monotonic(), ""
                if connection in ready and not connection.recv(4096):
                    reason = "stopped"
                elif not connected:
                    reason = "stopped"
                elif now > deadline:
                    reason = "time"
                elif seen > MAX_OUTPUT_BYTES:
                    reason = "output"
                elif now - looked > 2:
                    looked = now
                    if self._free() < MIN_FREE_BYTES:
                        reason = "space"
                if reason and not why:
                    why, asked_to_stop = reason, now
                    process.terminate()
                if why and now - asked_to_stop > _STOP_S:
                    break
        finally:
            if process.poll() is None:
                try:
                    process.wait(2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stdout.close()
            with self._starting:
                self._running.discard(process.pid)
            self._kill_strays()
        return None if why else process.returncode, why, connected

    def _kill_strays(self) -> None:
        """What is left when a command ended its own supervisor."""
        with self._starting:
            while strays := [pid for pid in _children() if pid not in self._running]:
                for pid in strays:
                    _kill(pid)
                    try:
                        os.waitpid(pid, 0)
                    except ChildProcessError:
                        pass


def main(arguments: list[str]) -> int:
    if arguments[:1] == ["--inside"]:
        return supervise(*arguments[1:], json.loads(os.environ.pop(_KEYS)))
    box = Box(*arguments)
    box.listen()

    def stop(*_) -> None:
        os._exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if box.at_home or box.online:
        threading.Thread(target=_follow_the_gate, daemon=True).start()
    print("Ready for commands", flush=True)
    box.serve()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
