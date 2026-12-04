"""The Docker plugin's commands and what they answer, beside the library's docker.py: the windowless runner every
docker command goes through (CREATE_NO_WINDOW on Windows, its output read as UTF-8 whatever this machine's code page
is), `Engine` (the library's Docker with the listings and the changes the page needs besides its own), whether an
engine is reached through WSL and in which distribution, where the docker command of the engine that names no context
and no host points (0.5.2: `follows`, `Engine.reaches`, `here_endpoint`), and the engines' answers in words."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import threading
from datetime import datetime, timezone

from liminal_libs.docker import Docker, DockerError, Instance
from liminal_libs.proc import no_window

READ_TIMEOUT_S = 60.0  # a listing's command at most
PULL_S = 1800.0  # a pull at most (a large image over a slow line), its lines shown as they come
STOP_S = 20  # seconds a container is given to end on its own before it is killed
LINE_CHARS = 2000  # a log line longer than this is cut
UTF8_WSL = {"WSL_UTF8": "1"}  # wsl's own words in UTF-8 (UTF-16 otherwise)
WATCH_S = 0.25  # how often a streamed command's `stop` is looked at (a pull's Cancel, the plugin turned off)
LISTINGS = {  # what each listing asks (docker ... --format "{{json .}}": one JSON object a line)
    "containers": ("ps", "-a", "--no-trunc"),
    "images": ("images", "--no-trunc"),
    "volumes": ("volume", "ls"),
    "networks": ("network", "ls", "--no-trunc"),
}
STAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?Z ?(.*)$")  # docker logs --timestamps
REACH_S = 30.0  # `docker context inspect` at most: it reads the client's own files and asks no engine
ENDPOINT_CHARS = 200  # an endpoint said in words is cut here
LOOPBACK = re.compile(r"^tcp://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?/?$")  # an endpoint on this machine's loopback
CONTEXT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,127}$")  # a docker context's name, as docker takes one


def text(raw) -> str:
    """A command's output as text: UTF-8 (a container's log may hold any bytes: replaced, never raised), or UTF-16 for
    wsl's own words when it does not honor WSL_UTF8 (a NUL after every letter)."""
    if isinstance(raw, str):
        return raw
    raw = raw or b""
    if len(raw) >= 2 and raw[1:2] == b"\x00" and raw.count(b"\x00") * 3 >= len(raw):
        return raw.decode("utf-16-le", "replace").replace("﻿", "")
    return raw.decode("utf-8", "replace")


def _dropped(env: dict) -> dict:
    """A child's environment without Liminal's own variables (LIMINAL_*) and without the pairs the installed plugins
    declare (their keys: on Windows kept as user variables every process inherits), as machines/ai.py's dropped()."""
    try:
        from liminal_libs.sources.registry import variables

        declared = set(variables() or ())
    except Exception:  # noqa: BLE001 - a registry that cannot say: Liminal's own names still go
        declared = set()
    return {k: v for k, v in env.items() if not k.upper().startswith("LIMINAL_") and k not in declared}


def takes(fn, word: str) -> bool:
    """0.5.6: whether `fn` names `word` among its own arguments (a test's service runner may not take `err`)."""
    import inspect

    try:
        got = inspect.signature(fn).parameters.get(word)
    except (TypeError, ValueError):
        return False
    return got is not None and got.kind in (got.POSITIONAL_OR_KEYWORD, got.KEYWORD_ONLY)


def errors_into(err: str, done: tuple) -> tuple:
    """0.5.6: a runner's answer whose errors it gave back, those errors written to the file `err` instead (as a runner
    that takes `err=` writes them): (exit code, output, "")."""
    code, got, said = done
    with open(err, "wb") as sink:
        sink.write(said if isinstance(said, bytes) else str(said or "").encode("utf-8"))
    return code, got, ""


def service_run(args, timeout: float, stdin: bytes | None = None, env: dict | None = None, binary: bool = False,
                out: str | None = None, err: str | None = None):
    """A service command (the library's DockerRuntime runner), windowless: `stdin` given to it, `env` laid over its
    environment (a secret's value travels there alone; through WSL its name in WSLENV), its output as bytes (`binary`)
    or written to the file `out` (a backup), never this process's standard input. Liminal's own variables and every
    plugin's declared pairs are left out of its environment, but for the values `env` hands it. (exit code, output,
    errors). 0.5.6 (T37d; the T37c review's M2): `err`, with `out`, a file its errors are written to as they come (a
    container's log: its standard error streamed a line at a time by the library, never held whole here); then its
    errors answer ""."""
    args = [str(a) for a in args]
    given = dict(env or {})
    environment = {**_dropped({**os.environ, **UTF8_WSL}), **given}
    if "WSLENV" in given and os.environ.get("WSLENV"):
        environment["WSLENV"] = f"{os.environ['WSLENV']}:{given['WSLENV']}"
    feed = {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
    try:
        if out and err:
            with open(out, "wb") as sink, open(err, "wb") as errors:
                done = subprocess.run(args, stdout=sink, stderr=errors, timeout=timeout, env=environment, **feed,
                                      **no_window())
            return done.returncode, b"", ""
        if out:
            with open(out, "wb") as sink:
                done = subprocess.run(args, stdout=sink, stderr=subprocess.PIPE, timeout=timeout, env=environment,
                                      **feed, **no_window())
            return done.returncode, b"", text(done.stderr)
        done = subprocess.run(args, capture_output=True, timeout=timeout, env=environment, **feed, **no_window())
    except subprocess.TimeoutExpired:
        raise DockerError(f"{said(args)} took more than {timeout:g} s") from None
    except OSError as e:
        raise DockerError(f"{program(args[0]) if args else 'the command'} could not run: {e}") from None
    return done.returncode, (done.stdout or b"") if binary else text(done.stdout), text(done.stderr)


def run(args, timeout: float) -> tuple[int, str, str]:
    """`args` run without a window of its own (the platform has no console: a console child would open a Windows
    Terminal window that stays) and without this process's standard input: (exit code, output, errors). A command that
    cannot run or runs too long is a DockerError, as the library's own runner says it."""
    args = [str(a) for a in args]
    try:
        done = subprocess.run(args, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                              env={**os.environ, **UTF8_WSL}, **no_window())
    except subprocess.TimeoutExpired:
        raise DockerError(f"{said(args)} took more than {timeout:g} s") from None
    except OSError as e:
        raise DockerError(f"{program(args[0]) if args else 'the command'} could not run: {e}") from None
    return done.returncode, text(done.stdout), text(done.stderr)


class Cancelled(DockerError):
    """A streamed command killed because it was asked to stop (its job's Cancel, the plugin turned off, the platform
    stopping): what it had done is docker's to keep (a pull keeps the layers that came)."""


def stream(args, timeout: float, line, stop=None) -> tuple[int, str]:
    """`args` run as `run` runs them (windowless, no standard input), each line it prints given to `line` as it comes (a
    pull's progress, followed on the platform's page): (exit code, what it wrote to its errors). Running past `timeout`,
    it is killed: a DockerError. `stop` (() -> bool), looked at every WATCH_S while it runs: once true, it is killed,
    Cancelled (the review of 2026-11-21, item 26, finding 17: a pull ran on for up to PULL_S after its plugin was turned
    off, and its job had no Cancel)."""
    args = [str(a) for a in args]
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                env={**os.environ, **UTF8_WSL}, **no_window())
    except OSError as e:
        raise DockerError(f"{program(args[0]) if args else 'the command'} could not run: {e}") from None
    errors: list[bytes] = []
    reader = threading.Thread(target=lambda: errors.append(proc.stderr.read()), name="docker-stream-errors", daemon=True)
    reader.start()
    killed = threading.Event()

    def kill() -> None:
        killed.set()
        proc.kill()

    timer = threading.Timer(timeout, kill)
    timer.daemon = True
    timer.start()
    asked = threading.Event()
    ended = threading.Event()

    def watch() -> None:
        while not ended.wait(WATCH_S):
            try:
                if stop():
                    asked.set()
                    proc.kill()
                    return
            except Exception:  # noqa: BLE001 - a stop that cannot say is not asked
                pass
    watcher = threading.Thread(target=watch, name="docker-stream-stop", daemon=True) if stop is not None else None
    if watcher is not None:
        watcher.start()
    try:
        for raw in iter(proc.stdout.readline, b""):
            got = text(raw).rstrip("\r\n")
            if got.strip():
                line(got[:LINE_CHARS])
        proc.wait()
    finally:
        timer.cancel()
        ended.set()
        reader.join(5)
    if asked.is_set():
        raise Cancelled(f"{said(args)} was asked to stop: stopped")
    if killed.is_set():
        raise DockerError(f"{said(args)} took more than {timeout:g} s: stopped")
    return proc.returncode, text(b"".join(errors))


def program(path) -> str:
    """A program by its name: C:/Windows/System32/wsl.exe as wsl."""
    name = os.path.basename(str(path))
    return name[:-4] if name.lower().endswith(".exe") else name


def said(args) -> str:
    """A command line in words, its program by name (wsl -d Liminal-Ubuntu --exec docker ps)."""
    args = [str(a) for a in args]
    return " ".join([program(args[0]), *args[1:6]]) if args else ""


class Engine(Docker):
    """The library's Docker, through the plugin's runner (`runner(args, timeout) -> (code, out, err)`: `run` unless a
    test's stand-in is given), with what the page reads and changes besides the library's own: the listings (every
    field docker ps, images, volume ls and network ls give: when a container was made, its mounts and networks), a
    container restarted, an image removed, a container's last log lines with what it wrote to its errors (docker logs
    gives those on its own standard error)."""

    def __init__(self, *args, runner=None, streamer=None, **kw):
        self.last: tuple[int, str, str] = (0, "", "")  # the last command's exit code, output and errors
        self._said = ""  # where it is said to be once its commands are sent to a context by name (`pinned`)
        given = runner if runner is not None else run
        self._stream = streamer if streamer is not None else stream  # (args, timeout, line, stop) -> (code, errors)

        def recorded(argv, timeout):
            self.last = given(argv, timeout)
            return self.last
        super().__init__(*args, runner=recorded, **kw)

    def line(self, *args: str) -> list[str]:
        """The command line the library's `_run` gives `args` (its prefix through WSL, its context or its host)."""
        return [self.command, *self.argv[1:], *(("--context", self.context) if self.context else ()),
                *(("-H", self.host) if self.host else ()), *args]

    @property
    def where(self) -> str:
        return self._said or super().where

    def reaches(self) -> tuple[str, str]:
        """Where this command sends what it is given while it names no context and no host: its current context's name
        and that context's Docker endpoint, as the command itself resolves them (`docker context use`, DOCKER_CONTEXT,
        DOCKER_HOST): `docker context inspect`, which reads the client's own files and asks no engine. DockerError when
        it cannot say (a command that has no contexts, an answer that names none)."""
        return current_context(self._run("context", "inspect", "--format", "{{json .}}", timeout=REACH_S))

    def pinned(self, context: str) -> "Engine":
        """This engine, every command of it sent to `context` by name (0.5.2): the context `reaches` read and the plugin
        found to be this machine's, so that a `docker context use` made since moves nothing of it. It is said to be
        where it was (`where`: "this machine")."""
        if not CONTEXT.match(str(context)):
            raise DockerError(f"{str(context)[:40]!r} is not a docker context's name")
        self._said, self.context = self.where, str(context)
        return self

    def pull_streaming(self, ref: str, log, timeout: float = PULL_S, stop=None) -> str:
        """`docker pull ref`, each line it prints given to `log` as it comes (a job's panel); what it printed. Refused,
        or failed: a DockerError in docker's own words; asked to stop (`stop`, as `stream` takes it): Cancelled."""
        self.log(f"docker: pulling {ref} on {self.where}")
        printed: list[str] = []

        def each(s: str) -> None:
            printed.append(s)
            log(s)
        code, errors = self._stream(self.line("pull", ref), timeout, each, stop)
        if code != 0:
            raise DockerError((errors or "\n".join(printed[-3:]) or f"docker pull {ref} failed ({code})").strip())
        return "\n".join(printed)

    def rows(self, *args: str, timeout: float = READ_TIMEOUT_S) -> list[dict]:
        """A listing's rows: docker's JSON objects, one a line (a line that is not one is left out)."""
        raw = self._run(*args, "--format", "{{json .}}", timeout=timeout)
        out = []
        for line in raw.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    out.append(row)
        return out

    def listing(self, kind: str) -> list[dict]:
        """The containers (all, stopped too), the images, the volumes or the networks."""
        return self.rows(*LISTINGS[kind])

    def restart(self, name: str, seconds: int = STOP_S) -> None:
        self.log(f"docker: restarting {name}")
        self._run("restart", "-t", str(seconds), name)

    def remove_image(self, ref: str, force: bool = False) -> str:
        self.log(f"docker: removing the image {ref}")
        return self._run("rmi", *(("-f",) if force else ()), ref)

    def tail(self, name: str, lines: int) -> list[str]:
        """A container's last `lines` lines, what it wrote to its output and to its errors in the order written (each
        stamped by docker: --timestamps), each at this machine's local time. DockerError when docker refuses."""
        out = self._run("logs", "--tail", str(int(lines)), "--timestamps", name, check=False, timeout=READ_TIMEOUT_S)
        code, _, err = self.last
        if code != 0:
            raise DockerError((err or out or f"docker logs {name} failed ({code})").strip())
        return log_lines(out, err)[-int(lines):]


def wsl_target(command: str) -> tuple[bool, str]:
    """Whether an engine's command reaches it through WSL (`wsl -d Liminal-Ubuntu --exec docker`), and the distribution
    it names ("" for WSL's default one)."""
    try:
        argv = shlex.split(str(command or ""))
    except ValueError:
        return False, ""
    if not argv:
        return False, ""
    if argv[0].replace("\\", "/").rsplit("/", 1)[-1].lower() not in ("wsl", "wsl.exe"):
        return False, ""
    for i, a in enumerate(argv[1:], 1):
        if a in ("--exec", "-e", "--"):
            break
        if a in ("-d", "--distribution") and i + 1 < len(argv):
            return True, argv[i + 1]
    return True, ""


def follows(i: Instance) -> bool:
    """Whether an engine is wherever this machine's docker command points: the library's `local` (docker.instances),
    which names no context and no host, so that the command's current context decides (`docker context use`,
    DOCKER_CONTEXT, DOCKER_HOST). One reached through WSL is its distribution's own."""
    return i.name == "local" and not i.context and not i.host and not wsl_target(i.command)[0]


def here_endpoint(end) -> bool:
    """Whether a Docker endpoint is this machine's: a named pipe, a unix socket, or tcp to its loopback."""
    end = str(end or "").strip().lower()
    return end.startswith(("npipe:", "unix:")) or bool(LOOPBACK.match(end))


def current_context(raw) -> tuple[str, str]:
    """`docker context inspect`'s answer as (the context's name, its Docker endpoint): one JSON object (--format
    "{{json .}}"), or a list of them (a command that prints its own way: the first). DockerError when it names none."""
    raw = str(raw or "")
    found = None
    try:
        found = json.loads(raw)
    except ValueError:
        for line in raw.splitlines():
            if line.strip().startswith("{"):
                try:
                    found = json.loads(line)
                except ValueError:
                    continue
                break
    if isinstance(found, list):
        found = found[0] if found else None
    if not isinstance(found, dict):
        raise DockerError("docker context inspect named no context")
    name = str(found.get("Name") or "").strip()
    endpoints = found.get("Endpoints")
    end = endpoints.get("docker") if isinstance(endpoints, dict) else None
    host = str(end.get("Host") or "").strip() if isinstance(end, dict) else ""
    if not CONTEXT.match(name) or not host:
        raise DockerError("docker context inspect named no context with a Docker endpoint")
    return name, host


def pointed(context: str, endpoint: str) -> str:
    """Where a docker command points, in words: its current context and that context's endpoint."""
    end = "".join(c for c in str(endpoint) if c.isprintable())[:ENDPOINT_CHARS]
    return f"the context {context} ({end})"


def broken(i: Instance) -> bool:
    """An entry docker.instances made for a machine plugin whose instances() failed (its `where` holds the error)."""
    return bool(i.source) and i.source == i.name and str(i.where).startswith(f"{i.name}: ")


def words(e: Exception) -> str:
    """An engine's refusal or failure in words: docker's own last line, said plainly where it is a known one."""
    s = str(e).strip()
    last = s.splitlines()[-1].strip() if s else type(e).__name__
    low = s.lower()
    if "execvpe(docker)" in low or "docker: not found" in low or "docker: command not found" in low:
        return "Docker is not installed there"
    if "cannot connect to the docker daemon" in low or "is the docker daemon running" in low:
        return "its engine is not running (the docker command answers, its daemon does not)"
    if "dockerdesktoplinuxengine" in low or ("docker_engine" in low and "cannot find the file" in low):
        return "Docker Desktop is not running"
    if "permission denied" in low and "docker.sock" in low:
        return "permission denied: the user is not in the docker group"
    return last


def short(identifier) -> str:
    """An image's, a container's or a network's id as docker shows it: 12 hexadecimal digits."""
    s = str(identifier or "")
    return (s.split(":", 1)[1] if s.startswith("sha256:") else s)[:12]


def anonymous(name: str) -> bool:
    """A volume docker named itself (64 hexadecimal digits): one a container made without a name."""
    return bool(re.fullmatch(r"[0-9a-f]{64}", str(name or "")))


def log_stamp(seconds: str, fraction: str | None) -> str:
    """A log line's UTC stamp (its seconds and their fraction) in the logs' form: local time with microseconds and
    its offset (liminal-libs 1.115.0's logs.shown); with an older library, the local time of day as before."""
    try:
        from liminal_libs.logs import shown
    except ImportError:
        shown = None
    if shown is not None:
        try:  # (a library whose shown raised on a stamp before 1970 or of year 1: the time of day instead)
            return shown(f"{seconds}.{(fraction or '').ljust(9, '0')}Z")
        except (OSError, OverflowError, ValueError):
            pass
    try:
        return local_time(datetime.strptime(seconds, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc), "%H:%M:%S")
    except (OSError, OverflowError, ValueError):  # never a whole read lost for one odd stamp: shown as it came
        return f"{seconds}Z"


def local_time(moment: datetime, fmt: str = "%b %d %H:%M") -> str:
    """An aware time at this machine's local time (in UTC where Windows cannot take it there: a time near 1970)."""
    try:
        return moment.astimezone().strftime(fmt)
    except (OSError, OverflowError, ValueError):
        return moment.astimezone(timezone.utc).strftime(fmt) + " UTC"


def created(value) -> str:
    """docker's "2026-11-08 09:14:02 +0000 UTC" at this machine's local time; as it is when it is not one."""
    m = re.match(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})(?:\.\d+)? ([+-]\d{4})", str(value or ""))
    if not m:
        return str(value or "") or "–"
    return local_time(datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", "%Y-%m-%d %H:%M:%S %z"))


def ports(value) -> str:
    """A container's published ports as docker lists them, the IPv6 twin of an IPv4 binding on every address left out
    (0.0.0.0:8080->80/tcp, [::]:8080->80/tcp: the first)."""
    parts = [p.strip() for p in str(value or "").split(",") if p.strip()]
    v4 = {p.split(":", 1)[1] for p in parts if p.startswith("0.0.0.0:")}
    return ", ".join(p for p in parts if not (p.startswith("[::]:") and p[5:] in v4))


def names(value) -> list[str]:
    """A comma separated field (a container's Names, Mounts, Networks) as a list (podman gives lists already)."""
    if isinstance(value, list):
        return [str(v) for v in value if str(v)]
    return [p.strip() for p in str(value or "").split(",") if p.strip()]


def liminal_service(row: dict) -> bool:
    """A container the framework runs as one of its services (docker.Service labels it liminal=service)."""
    labels = row.get("Labels")
    if isinstance(labels, dict):
        return labels.get("liminal") == "service"
    return bool(re.search(r"(^|,)liminal=service(,|$)", str(labels or "")))


def image_ref(row: dict) -> str:
    """An image's reference: repository:tag, else its id (an image without a tag)."""
    repo, tag = str(row.get("Repository") or ""), str(row.get("Tag") or "")
    if repo and repo != "<none>":
        return f"{repo}:{tag}" if tag and tag != "<none>" else repo
    return short(row.get("ID"))


def users_of(image: dict, containers: list[dict]) -> list[str]:
    """The containers made from an image (their Image is its reference, its repository when tagged latest, or its id)."""
    ref, repo, tag = image_ref(image), str(image.get("Repository") or ""), str(image.get("Tag") or "")
    refs = {ref, *([repo] if tag == "latest" else [])}
    ident = short(image.get("ID"))
    return [n for c in containers for n in names(c.get("Names"))[:1]
            if str(c.get("Image") or "") in refs or (ident and short(c.get("Image")) == ident)]


def log_lines(out: str, err: str) -> list[str]:
    """docker logs --timestamps' two streams as one, in the order written, each line at this machine's local time (the
    logs' form: microseconds and the offset) and cut at LINE_CHARS; a line without a stamp kept where its stream had it."""
    rows = []
    for n, stream in enumerate((out or "", err or "")):
        for i, line in enumerate(stream.splitlines()):
            m = STAMP.match(line)
            if m:
                rows.append((f"{m.group(1)}.{(m.group(2) or '').ljust(9, '0')}", n, i, (m.group(1), m.group(2)), m.group(3)))
            elif line.strip():
                rows.append(("", n, i, None, line))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    shown = []
    for _, _, _, stamp, body in rows:
        when = log_stamp(*stamp) + " " if stamp else ""  # the logs' form (0.5.4): local, microseconds, offset
        shown.append((when + body)[:LINE_CHARS])
    return shown


def span(out: str, err: str) -> str:
    """The first and the last stamp of a log, at this machine's local time ("" when it has none)."""
    stamps = sorted(m.group(1) for line in (out or "").splitlines() + (err or "").splitlines() for m in [STAMP.match(line)] if m)
    if not stamps:
        return ""
    first, last = (datetime.strptime(s, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc) for s in (stamps[0], stamps[-1]))
    return local_time(first) if stamps[0][:16] == stamps[-1][:16] else f"{local_time(first)} to {local_time(last)}"
