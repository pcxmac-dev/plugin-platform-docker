"""Docker: the engines found (Docker inside Liminal-Ubuntu as the WSL plugin offers it, this machine's, a context's, a
host's), each one's version and state, the shown engine's containers, images, volumes and networks as the page draws
them, the engine chosen, the changes once confirmed and the refusals before them, the command line. Every command is a
stand-in's, answering with what docker gives (tests/data): nothing runs here, and a stopped distribution is never
asked (no `wsl -d` at all)."""
from __future__ import annotations

import inspect
import json
import os
import subprocess
import threading
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

import plugin_platform_docker as dk
import plugin_platform_docker.__main__ as cli
from liminal_libs.docker import DockerError, Instance
from liminal_libs.machines.wsl import Wsl, WslDistribution
from plugin_platform_docker import DockerPlugin, Refusal
from plugin_platform_docker import engines as eng

DATA = Path(__file__).parent / "data"
NO_DAEMON = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?"
UTC = timezone.utc


def recorded(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def rows(name: str) -> list[dict]:
    return [json.loads(line) for line in recorded(name).splitlines() if line.strip()]


class FakeEngine:
    """One Docker engine as a stand-in: its containers, images, volumes and networks as docker lists them (tests/data),
    changed by the commands it is given; each command's docker arguments kept."""

    def __init__(self, daemon=True, containers=None, images=None):
        self.daemon = daemon
        self.containers = rows("ps.jsonl") if containers is None else containers
        self.images = rows("images.jsonl") if images is None else images
        self.volumes, self.networks = rows("volumes.jsonl"), rows("networks.jsonl")
        self.search: dict[str, list[dict]] = {}  # what `docker search TERM` lists, by term (0.2.0)
        self.asked: list[list[str]] = []
        # 0.5.2: where the docker command points while it names no context and no host (its current context and that
        # context's endpoint, as `docker context inspect` prints them); None: a command that has no contexts (nerdctl)
        self.context: tuple[str, str] | None = ("default", "npipe:////./pipe/docker_engine")
        self.log: tuple[str, str] | None = None  # a container's log (output, errors) when not the recorded one

    def answer(self, args):
        self.asked.append(args)
        if args[:2] == ["context", "inspect"]:  # the client's own files: answered whether its daemon runs or not
            if self.context is None:
                return 1, "", 'unknown command "context" for "nerdctl"'
            name, end = self.context
            return 0, json.dumps({"Name": name, "Metadata": {}, "Endpoints": {"docker": {"Host": end, "SkipTLSVerify": False}},
                                  "TLSMaterial": {}, "Storage": {"MetadataPath": "<IN MEMORY>", "TLSPath": "<IN MEMORY>"}}) + "\n", ""
        if args[:1] == ["version"]:
            return (0, recorded("version.json"), "") if self.daemon else (1, recorded("version-no-daemon.json"), NO_DAEMON)
        if not self.daemon:
            return 1, "", NO_DAEMON
        if args[0] == "search":  # search --no-trunc --limit N TERM --format {{json .}}
            return 0, "".join(json.dumps(r) + "\n" for r in self.search.get(args[4], [])), ""
        listing = {"ps": self.containers, "images": self.images, "volume": self.volumes, "network": self.networks}
        if args[0] in listing:
            return 0, "".join(json.dumps(r) + "\n" for r in listing[args[0]]), ""
        if args[0] == "logs":
            return (0, *self.log) if self.log is not None else (0, recorded("logs-out.txt"), recorded("logs-err.txt"))
        if args[0] == "pull":
            repo, _, tag = args[1].partition(":")
            self.images.append({**self.images[0], "Repository": repo, "Tag": tag or "latest", "ID": "sha256:" + "5" * 64})
            return 0, recorded("pull.txt"), ""
        if args[0] == "rmi":
            gone = [i for i in self.images if f"{i['Repository']}:{i['Tag']}" == args[-1]]
            for i in gone:
                self.images.remove(i)
            return 0, f"Untagged: {args[-1]}\nDeleted: {gone[0]['ID'] if gone else ''}\n", ""
        name = args[-1]
        c = next((c for c in self.containers if c["Names"] == name), None)
        if c is None:
            return 1, "", f"Error response from daemon: No such container: {name}"
        if args[0] in ("start", "restart"):
            c.update(State="running", Status="Up Less than a second")
        elif args[0] == "stop":
            c.update(State="exited", Status="Exited (0) Less than a second ago")
        elif args[0] == "rm":
            if c["State"] == "running" and "-f" not in args:
                return 1, "", f'Error response from daemon: cannot remove container "/{name}": container is running'
            self.containers.remove(c)
        else:
            return 1, "", f"unknown command: docker {' '.join(args)}"
        return 0, name + "\n", ""


class Docker:
    """The runner the plugin is given: each command to the engine its argv names (WSL's distribution, a context, the
    host, else this machine's), the argv kept whole. A context that is no engine of its own here is the engine the
    command is already at (0.5.2: `local` is sent to the context it was read to point at, by name)."""

    def __init__(self, **engines):
        self.engines = engines
        self.calls: list[list[str]] = []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        at = next(i for i, a in enumerate(argv) if os.path.basename(a) in ("docker", "docker.exe"))
        args, key = list(argv[at + 1:]), "wsl" if argv[0] == "wsl" else "local"
        while args[:1] in (["--context"], ["-H"]):
            named = args[1] if args[0] == "--context" else "host"
            key, args = (named if named in self.engines else key), args[2:]
        return self.engines[key].answer(args)

    def stream(self, argv, timeout, line, stop=None):
        """The streaming runner's stand-in (a pull as a job, 0.2.0): the same answer, its output given line by line."""
        code, out, err = self(argv, timeout)
        for s in out.splitlines():
            if s.strip():
                line(s)
        return code, err


def u16(text: str) -> bytes:
    return text.encode("utf-16-le")


class FakeWsl:
    """The wsl command as a stand-in: the user's own Ubuntu running, Liminal-Ubuntu in `state`; Docker inside answering
    the WSL plugin's own look (docker --version, docker info). Every command kept."""

    def __init__(self, state="Stopped", name="Liminal-Ubuntu"):
        self.state, self.name = state, name
        self.calls: list[list[str]] = []

    def __call__(self, args, timeout):
        self.calls.append(list(args))
        if args[1] == "--status":
            return 0, u16("Default Distribution: Ubuntu\r\nDefault Version: 2\r\n"), b""
        if args[1:3] == ["--list", "--verbose"]:
            return 0, u16(f"  NAME              STATE           VERSION\r\n* Ubuntu            Running         2\r\n"
                          f"  {self.name}    {self.state}         2\r\n"), b""
        if args[1] == "-d":
            command = args[args.index("--exec") + 1:]
            if command[:2] == ["docker", "--version"]:
                return 0, b"Docker version 29.9.3, build 5c0f1a2\n", b""
            if command[:2] == ["docker", "info"]:
                return 0, b"29.9.3\n", b""
        return 1, b"", b"not answered here"


class Ubuntu(WslDistribution):
    """A WSL plugin as wsl-ubuntu is (the library's WslDistribution: its engine offered as `wsl -d NAME --exec docker`)."""

    name = "wsl-ubuntu"
    title = "WSL Ubuntu"
    about = "a stand-in"
    api = "2.1"
    distribution = "Liminal-Ubuntu"
    family = "apt"


def booted(calls) -> list:
    """The commands that would start a distribution: every `wsl -d NAME ...`."""
    return [c for c in calls if c[:1] == ["wsl"] and "-d" in c]


def plugin(state="Stopped", engine=None, distribution="Liminal-Ubuntu", clock=None):
    """The plugin over Liminal-Ubuntu's engine (the WSL plugin's, through the library's docker.instances; no docker on
    this machine's PATH), the stand-ins it asks."""
    wsl = FakeWsl(state=state, name=distribution)
    ubuntu = type("Distro", (Ubuntu,), {"distribution": distribution})(wsl=Wsl(runner=wsl))
    run = Docker(wsl=engine or FakeEngine())
    p = DockerPlugin(machines=[ubuntu], wsl=Wsl(runner=wsl), runner=run, streamer=run.stream, env={},
                     **({"clock": clock} if clock else {}))
    return p, run, wsl


SEARCH_FORMS = ("search", "details", "detail")  # 0.2.0: the image search's, beside the engine's


SERVICE_TABLES = ("Liminal's services", "Waiting for your answer", "Service plugins", "Kept data")  # 0.4.0's, the base's
SERVICE_FORMS = ("approve", "decline", "grant", "revoke", "forget")


def engine_tables(s: dict) -> list[dict]:
    """The tables of the engines (0.2.0: after the image search's, which comes first; 0.4.0: before the services')."""
    assert s["tables"][0]["title"].startswith("Find an image")
    assert [t["title"] for t in s["tables"][-4:]] == list(SERVICE_TABLES)
    return s["tables"][1:-4]


def engine_forms(s: dict) -> list[dict]:
    return [f for f in s["forms"] if f["id"] not in SEARCH_FORMS + SERVICE_FORMS]


def at_local(*when, fmt="%b %d %H:%M") -> str:
    return eng.local_time(datetime(*when, tzinfo=UTC), fmt)


def test_docker_in_a_stopped_distribution_is_never_asked_and_the_plugin_says_why():
    p, run, wsl = plugin("Stopped")
    s = p.status()
    assert s["present"] is True and s["valid"] is False and s["summary"].startswith("no Docker engine answers: wsl-ubuntu: ")
    assert s["why"] == ("no Docker engine can be read: wsl-ubuntu: Liminal-Ubuntu is stopped, and a look never starts it. "
                        "Start the distribution (from its WSL plugin's terminal, say) and Docker in it is read")
    assert run.calls == [] and booted(wsl.calls) == []  # only `wsl --list --verbose`: nothing booted
    engines, containers = engine_tables(s)
    assert engines["rows"] == [[{"text": "wsl-ubuntu", "sub": "the wsl-ubuntu plugin's"}, "Docker in Liminal-Ubuntu under WSL 2", "–",
                                {"text": "stopped", "sub": "Liminal-Ubuntu is stopped, and a look never starts it"}]]
    assert containers["empty"] == "wsl-ubuntu is not read: Liminal-Ubuntu is stopped, and a look never starts it"
    assert engine_forms(s) == [] and "options" not in engines  # one engine: nothing to choose
    with pytest.raises(ValueError, match="wsl-ubuntu is not asked now: Liminal-Ubuntu is stopped"):
        p.ask("container", "wsl-ubuntu", "web", "stop")  # a change does not start it either
    with pytest.raises(ValueError, match="not asked now"):
        p.ask("logs", "wsl-ubuntu", "web", 10)
    assert run.calls == [] and booted(wsl.calls) == []
    json.dumps(s)


def test_the_engines_and_the_shown_ones_containers_images_volumes_and_networks():
    p, run, wsl = plugin("Running")
    s = p.status()
    assert s["valid"] is True and s["why"] == "" and "problem" not in s
    assert s["summary"] == "wsl-ubuntu: Docker 29.9.3 · 2 of 3 containers running · 4 images"
    assert all(c[:5] == ["wsl", "-d", "Liminal-Ubuntu", "--exec", "docker"] for c in run.calls)  # through WSL, as the engine says
    assert sorted(c[5] for c in run.calls) == ["images", "network", "ps", "version", "volume"]
    assert (s["engines"], s["shown"]) == ("wsl-ubuntu: running 29.9.3", "wsl-ubuntu (Docker in Liminal-Ubuntu under WSL 2)")
    assert s["engineVersion"] == "29.9.3 · linux/amd64 · client 29.9.3"
    assert (s["containers"], s["images"], s["volumes"], s["networks"]) == ("2 running of 3", "4", "2", "4")
    assert [t["title"] for t in s["tables"]] == ["Find an image", "Docker engines", "Containers", "Images", "Volumes", "Networks",
                                                 *SERVICE_TABLES]
    engines, containers, images, volumes, networks = engine_tables(s)
    assert engines["rows"][0][2:] == [{"text": "29.9.3", "sub": "client 29.9.3 · linux/amd64"}, "running"]
    assert containers["note"] == "on wsl-ubuntu (Docker in Liminal-Ubuntu under WSL 2)"
    assert [c["title"] for c in containers["columns"]] == ["Container", "Image", "State", "Ports", "Created", "Log", "Change", "Remove"]
    mail, web, job = containers["rows"]  # the running first
    assert web[:5] == [{"text": "web", "sub": "3f2a9c1e5b7d"}, "nginx:1.27", {"text": "running", "sub": "Up 2 hours"},
                       "0.0.0.0:8080->80/tcp", {"text": at_local(2026, 11, 8, 7, 10, 44), "sub": "2 hours ago"}]
    assert web[5:] == [{"form": "logs", "title": "Logs", "values": {"name": "web"}, "label": "Read the last lines of web's log"},
                       {"form": "container", "title": "Stop…", "values": {"name": "web", "action": "stop"}, "label": "Stop web"},
                       {"form": "remove", "title": "Remove…", "values": {"name": "web"}, "label": "Remove web"}]
    assert mail[0] == {"text": "mail-example-com", "sub": "9b8a7c6d5e4f · Liminal's service"}
    assert mail[3] == "127.0.0.1:8025->25/tcp, 0.0.0.0:465->465/tcp"  # the IPv6 twin left out
    assert job[2] == {"text": "exited", "sub": "Exited (0) 5 days ago"} and job[3] == "–" and job[6]["title"] == "Start…"
    assert [a.get("form") for a in containers["actions"]] == ["container", "logs", "remove"]
    assert [r[0] for r in images["rows"]] == [{"text": "ghcr.io/docker-mailserver/docker-mailserver:15.0", "sub": "7d6c5b4a3f2e"},
                                              {"text": "nginx:1.27", "sub": "4e1b2c3d4f5a"}, {"text": "python:3.13-slim", "sub": "a1b2c3d4e5f6"},
                                              {"text": "(untagged)", "sub": "9a8b7c6d5e4f"}]
    assert [r[3] for r in images["rows"]] == ["mail-example-com", "web", "old-job", "–"]  # what each was made into
    assert images["rows"][1][1:3] == ["192MB", {"text": "10 days ago", "sub": at_local(2026, 10, 29, 1, 2, 3)}]
    assert images["rows"][3][4]["values"] == {"image": "9a8b7c6d5e4f"} and images["actions"] == [{"form": "pull", "title": "Pull an image…"}]
    assert volumes["rows"] == [[{"text": "maildata", "sub": "/var/lib/docker/volumes/maildata/_data"}, "local", "local", "mail-example-com"],
                               [{"text": "5e9f2c7b1a3d…", "sub": "anonymous"}, "local", "local", "old-job"]]
    assert networks["rows"] == [[{"text": "bridge", "sub": "0d4b6f8a1c3e"}, "bridge", "local", "2", "–"],
                                [{"text": "host", "sub": "1e5c7a9b2d4f"}, "host", "local", "0", "–"],
                                [{"text": "liminal", "sub": "3a7e9c1d4f6b"}, "bridge", "local", "1", "IPv6"],
                                [{"text": "none", "sub": "2f6d8b0c3e5a"}, "null", "local", "0", "–"]]
    forms = {f["id"]: f for f in engine_forms(s)}
    assert list(forms) == ["container", "remove", "logs", "rmi", "pull"]
    for f in engine_forms(s):  # the fields are the hook's arguments, in order; the engine shown fixed in each (a job's
        # `log`, the platform's panel, is no field: 0.2.0)
        assert [x["name"] for x in f["fields"]] == [n for n in inspect.signature(getattr(p, f["hook"])).parameters if n != "log"]
        assert f["fields"][0] == {"name": "engine", "label": "Engine", "type": "fixed", "value": "wsl-ubuntu"}
    assert [c["value"] for c in forms["container"]["fields"][1]["choices"]] == ["mail-example-com", "web", "old-job"]
    assert forms["remove"]["confirm"]["danger"] is True and forms["remove"]["fields"][2]["type"] == "accept"
    assert forms["rmi"]["confirm"]["danger"] is True and forms["logs"]["confirm"] is False
    assert s["actions"] == [{"hook": "refresh", "args": [], "title": "Read again", "note": "asks every engine again now (what was read is kept 30 s)"}]
    json.dumps(s)


def test_a_container_stopped_started_restarted_and_removed_once_confirmed():
    p, run, wsl = plugin("Running")
    engine = run.engines["wsl"]
    assert p.ask("container", "wsl-ubuntu", "web", "stop") == {"said": "web stopped on wsl-ubuntu", "ok": True,
                                                                "lines": ["now exited: Exited (0) Less than a second ago"]}
    assert ["stop", "-t", "20", "web"] in engine.asked
    assert p.status()["containers"] == "1 running of 3"  # what was read went with the change
    with pytest.raises(ValueError, match="web is not running on wsl-ubuntu"):
        p.ask("container", "wsl-ubuntu", "web", "stop")
    assert p.ask("container", "wsl-ubuntu", "web", "start")["ok"] is True
    with pytest.raises(ValueError, match="web is running already on wsl-ubuntu"):
        p.ask("container", "wsl-ubuntu", "web", "start")
    assert p.ask("container", "wsl-ubuntu", "web", "restart")["said"] == "web restarted on wsl-ubuntu"
    assert ["restart", "-t", "20", "web"] in engine.asked
    with pytest.raises(ValueError, match="started, stopped or restarted, not 'pause'"):
        p.ask("container", "wsl-ubuntu", "web", "pause")
    with pytest.raises(ValueError, match="no container named ghost on wsl-ubuntu"):
        p.ask("container", "wsl-ubuntu", "ghost", "start")
    with pytest.raises(ValueError, match="not a container's name"):
        p.ask("container", "wsl-ubuntu", "--rm", "stop")
    with pytest.raises(ValueError, match="no Docker engine named 'elsewhere' here: wsl-ubuntu"):
        p.ask("container", "elsewhere", "web", "stop")
    with pytest.raises(Refusal) as refused:  # running: the page asks again (its accept field), else nothing is done
        p.ask("remove_container", "wsl-ubuntu", "web", False)
    assert refused.value.accept == "force" and str(refused.value).startswith("web is running on wsl-ubuntu: stop it first")
    assert not any(a[0] == "rm" for a in engine.asked)
    assert p.ask("remove_container", "wsl-ubuntu", "web", True)["said"] == "web removed from wsl-ubuntu"
    assert ["rm", "-f", "web"] in engine.asked
    gone = p.ask("remove_container", "wsl-ubuntu", "old-job", None)
    assert gone["said"] == "old-job removed from wsl-ubuntu" and gone["lines"] == ["it was exited (Exited (0) 5 days ago), made from python:3.13-slim"]
    assert ["rm", "old-job"] in engine.asked and [c["Names"] for c in engine.containers] == ["mail-example-com"]


def test_a_log_read_and_images_pulled_and_removed():
    p, run, wsl = plugin("Running")
    engine = run.engines["wsl"]
    a = p.ask("logs", "wsl-ubuntu", "web", None)
    assert ["logs", "--tail", "100", "--timestamps", "web"] in engine.asked
    assert a["said"] == f"the last 4 lines of web's log on wsl-ubuntu ({at_local(2026, 11, 8, 9, 14, 3)} to {at_local(2026, 11, 8, 9, 20, 12)})"
    from liminal_libs.logs import shown

    # 0.5.4: each stamp in the logs' form, local time with microseconds and its offset (liminal-libs 1.115.0)
    t = lambda h, m, s, f=0: shown(f"2026-11-08T{h:02}:{m:02}:{s:02}.{f:06}Z")  # noqa: E731
    assert a["lines"] == [f"{t(9, 14, 3)} /docker-entrypoint.sh: Configuration complete; ready for start up",
                          f"{t(9, 14, 3, 100000)} 2026/11/08 09:14:03 [notice] 1#1: nginx/1.27.2",  # its errors where they were written
                          f'{t(9, 20, 11, 500000)} 172.17.0.1 - - [08/Nov/2026:09:20:11 +0000] "GET / HTTP/1.1" 200 615 "-" "curl/8.5.0"',
                          f'{t(9, 20, 12)} 2026/11/08 09:20:12 [error] 29#29: *2 open() "/usr/share/nginx/html/favicon.ico" failed (2: No such file or directory)']
    assert p.ask("logs", "wsl-ubuntu", "web", 2)["lines"] == a["lines"][-2:]
    for wrong in (0, 2001, "many"):
        with pytest.raises(ValueError):
            p.ask("logs", "wsl-ubuntu", "web", wrong)
    pulled = p.ask("pull", "wsl-ubuntu", "nginx:1.28")
    assert pulled == {"said": "nginx:1.28 pulled on wsl-ubuntu", "ok": True,
                      "lines": ["Digest: sha256:0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0",
                                "Status: Downloaded newer image for nginx:1.28", "docker.io/library/nginx:1.28"]}
    assert ["pull", "nginx:1.28"] in engine.asked and "nginx:1.28" in [r[0]["text"] for r in engine_tables(p.status())[2]["rows"]]
    for wrong in ("--help", "nginx latest", "", None):
        with pytest.raises(ValueError, match="not an image's name"):
            p.ask("pull", "wsl-ubuntu", wrong)
    with pytest.raises(Refusal) as used:
        p.ask("remove_image", "wsl-ubuntu", "nginx:1.27", False)
    assert used.value.accept == "force" and str(used.value).startswith("nginx:1.27 is what web was made from on wsl-ubuntu")
    assert not any(a[0] == "rmi" for a in engine.asked)
    removed = p.ask("remove_image", "wsl-ubuntu", "nginx:1.28", None)  # no container was made from it
    assert removed["said"] == "nginx:1.28 removed from wsl-ubuntu" and removed["lines"][0] == "Untagged: nginx:1.28"
    assert ["rmi", "nginx:1.28"] in engine.asked
    assert p.ask("remove_image", "wsl-ubuntu", "python:3.13-slim", True)["ok"] and ["rmi", "-f", "python:3.13-slim"] in engine.asked
    with pytest.raises(ValueError, match="no image redis:7 on wsl-ubuntu"):
        p.ask("remove_image", "wsl-ubuntu", "redis:7")


def test_several_engines_one_shown_and_chosen_on_the_page():
    found = [Instance("local", "this machine", command="docker", source="the docker command"),
             Instance("context:vps", "ssh://liminal@vps.example.net", command="docker", context="vps", source="a docker context"),
             Instance("host", "tcp://10.0.0.5:2376", command="docker", host="tcp://10.0.0.5:2376", source="LIMINAL_DOCKER_HOST")]
    run = Docker(local=FakeEngine(daemon=False), vps=FakeEngine(containers=[], images=[]), host=FakeEngine())
    wsl = FakeWsl()
    p = DockerPlugin(find=lambda: found, runner=run, wsl=Wsl(runner=wsl))
    s = p.status()
    assert wsl.calls == []  # no engine through WSL: WSL is not asked
    engines = engine_tables(s)[0]
    assert [r[0] for r in engines["rows"]] == [{"text": "local", "sub": "the docker command"}, {"text": "context:vps", "sub": "a docker context"},
                                               {"text": "host", "sub": "LIMINAL_DOCKER_HOST"}]
    assert engines["rows"][0][3] == {"text": "not answering", "sub": "its engine is not running (the docker command answers, its daemon does not)"}
    [group] = engines["options"]
    assert group["hook"] == "choose_engine" and group["value"] == "context:vps"  # the first that answers
    assert [c["value"] for c in group["choices"]] == ["local", "context:vps", "host"]
    assert ["docker", "--context", "vps", "version", "--format", "{{json .}}"] in run.calls
    assert ["docker", "-H", "tcp://10.0.0.5:2376", "ps", "-a", "--no-trunc", "--format", "{{json .}}"] not in run.calls  # not shown
    containers, images = engine_tables(s)[1], engine_tables(s)[2]
    assert containers["rows"] == [] and containers["empty"] == "No container on context:vps." and "actions" not in containers
    assert images["empty"] == "No image on context:vps." and [f["id"] for f in engine_forms(s)] == ["pull"]
    assert s["engines"] == ("local: its engine is not running (the docker command answers, its daemon does not); "
                            "context:vps: running 29.9.3; host: running 29.9.3")
    chosen = p.ask("choose_engine", "host")
    assert chosen["said"] == "showing host's containers, images, volumes and networks" and chosen["ok"]
    s = p.status()
    assert s["shown"] == "host (tcp://10.0.0.5:2376)" and len(engine_tables(s)[1]["rows"]) == 3 and engine_tables(s)[0]["options"][0]["value"] == "host"
    assert ["docker", "-H", "tcp://10.0.0.5:2376", "ps", "-a", "--no-trunc", "--format", "{{json .}}"] in run.calls
    with pytest.raises(ValueError, match="no Docker engine named 'nope' here: local, context:vps, host"):
        p.ask("choose_engine", "nope")
    p.ask("choose_engine", "local")
    s = p.status()
    assert s["valid"] is True and s["problem"] == "local is not read: its engine is not running (the docker command answers, its daemon does not)"
    assert engine_tables(s)[1]["empty"].startswith("local is not read: ")
    # the shown one does not answer: a found image's Pull goes to the first that does (0.2.0), the shown one's forms none
    assert [(f["id"], f["fields"][0]["value"]) for f in engine_forms(s)] == [("pull", "context:vps")]
    p.detach()
    assert p.status()["shown"].startswith("local")  # kept until the platform restarts


def test_no_engine_at_all_is_not_valid_and_says_how_to_have_one():
    p = DockerPlugin(find=lambda: [], runner=Docker(), wsl=Wsl(runner=FakeWsl()))
    s = p.status()
    assert (s["present"], s["valid"], s["why"], s["summary"]) == (False, False, dk.NO_ENGINE, "no Docker engine here")
    assert [t["title"] for t in s["tables"]] == ["Find an image", "Docker engines", *SERVICE_TABLES]
    assert engine_tables(s)[0]["rows"] == []
    assert engine_forms(s) == [] and not p.present()  # the search is still offered: Quay, Artifact Hub, the picks
    assert dk.NO_ENGINE == "no Docker engine here: install Docker Desktop, or Docker inside a WSL distribution through the WSL plugins"
    q = DockerPlugin(machines=[], runner=Docker(), wsl=Wsl(runner=FakeWsl()), env={})  # the library's docker.instances itself
    assert q.status()["why"] == dk.NO_ENGINE  # no docker on PATH, no host, no plugin's engine


def test_a_distribution_not_liminals_and_a_plugin_that_fails_are_not_asked():
    p, run, wsl = plugin("Running", distribution="Ubuntu")  # a WSL plugin pointed at the user's own Ubuntu
    s = p.status()
    assert s["valid"] is False and engine_tables(s)[0]["rows"][0][3] == {"text": "not asked", "sub": "Ubuntu is not Liminal's: nothing is asked inside it"}
    assert run.calls == []

    class Failing(Ubuntu):
        name = "wsl-fedora"

        def instances(self):
            raise RuntimeError("wsl is broken")
    q = DockerPlugin(machines=[Failing(wsl=Wsl(runner=FakeWsl()))], runner=Docker(), wsl=Wsl(runner=FakeWsl()), env={})
    s = q.status()
    assert engine_tables(s)[0]["rows"][0][3] == {"text": "not asked", "sub": "wsl-fedora: RuntimeError: wsl is broken"}


def test_what_was_read_is_kept_nothing_runs_on_its_own_and_detached_it_is_forgotten():
    t = [1000.0]
    p, run, wsl = plugin("Running", clock=lambda: t[0])

    class App:
        NAME = "platform"
    before = threading.active_count()
    interface = p.attach(App(), None)
    assert threading.active_count() == before and run.calls == []  # attached: nothing asked yet, no thread of its own
    assert set(interface["hooks"]) == {"present", "status", "choose_engine", "refresh", "container", "remove_container", "logs",
                                       "pull", "remove_image", "search", "details", "clear_search",
                                       # 0.4.0: the one "run a service" interface (liminal-libs 1.93.0's ContainerHost)
                                       "hosting", "hosted", "hosted_logs", "exposures", "plan_words", "service_work",
                                       "service_plan", "approve_plan", "decline_plan", "apply_plan", "service_cancel",
                                       "hosted_file", "release_owned", "grant_service", "revoke_service", "forget_volume",
                                       "segments",
                                       "hosted_run"}  # 0.5.0: liminal-libs 1.97.0's RUN_HOOKS, opted into
    p.status()
    n = len(run.calls)
    t[0] += 29
    p.status()
    assert len(run.calls) == n and threading.active_count() == before  # kept READ_S: the page's refreshes ask nothing again
    t[0] += 2
    p.status()
    assert len(run.calls) == 2 * n
    refreshed = p.ask("refresh")
    assert refreshed == {"said": "read 1 engine now: 1 answering", "ok": True, "lines": ["wsl-ubuntu: running 29.9.3"]}
    assert len(run.calls) == 3 * n
    p.detach()
    assert p._rt.reading is None and p.app is None and threading.active_count() == before


def test_every_command_runs_windowless_its_output_read_whatever_the_code_page(monkeypatch):
    seen = {}

    def recording(args, **kw):
        seen.update(args=args, **kw)
        return subprocess.CompletedProcess(args, 3, "h\u00e9llo".encode() + b" \xff", u16("There is no distribution with the supplied name."))
    monkeypatch.setattr(subprocess, "run", recording)
    assert eng.run(["docker", "version"], 5) == (3, "h\u00e9llo \ufffd", "There is no distribution with the supplied name.")
    assert seen["stdin"] is subprocess.DEVNULL and seen["capture_output"] and seen["timeout"] == 5 and seen["env"]["WSL_UTF8"] == "1"
    if os.name == "nt":
        assert seen["creationflags"] == 0x08000000  # CREATE_NO_WINDOW: no Windows Terminal window for a console child
    else:
        assert "creationflags" not in seen
    e = eng.Engine.for_instance(Instance("local", "this machine", command="docker"))  # no runner given: the windowless one
    with pytest.raises(DockerError, match="There is no distribution"):
        e.version()
    assert seen["args"][1:] == ["version", "--format", "{{json .}}"] and seen.get("creationflags", 0x08000000) == 0x08000000

    def slow(args, **kw):
        raise subprocess.TimeoutExpired(args, kw["timeout"])
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(DockerError, match="docker ps took more than 7 s"):
        eng.run(["docker", "ps"], 7)

    def missing(args, **kw):
        raise FileNotFoundError(2, "The system cannot find the file specified")
    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(DockerError, match="docker could not run"):
        eng.run(["C:/bin/docker", "ps"], 7)


def test_the_engines_words_and_what_their_listings_say():
    assert eng.wsl_target("wsl -d Liminal-Ubuntu --exec docker") == (True, "Liminal-Ubuntu")
    assert eng.wsl_target("C:/Windows/System32/wsl.exe --distribution Liminal-Fedora -- docker") == (True, "Liminal-Fedora")
    assert eng.wsl_target("wsl docker") == (True, "") and eng.wsl_target("docker") == (False, "") and eng.wsl_target("") == (False, "")
    assert eng.wsl_target("wsl --exec docker -d x") == (True, "")  # after --exec it is docker's own
    assert eng.words(DockerError(NO_DAEMON)) == "its engine is not running (the docker command answers, its daemon does not)"
    assert eng.words(DockerError("<3>WSL (2451) ERROR: CreateProcessCommon:640: execvpe(docker) failed: No such file or directory")) \
        == "Docker is not installed there"
    assert eng.words(DockerError("error during connect: Get \"http://%2F%2F.%2Fpipe%2FdockerDesktopLinuxEngine/v1.52/version\": open "
                                 "//./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.")) == "Docker Desktop is not running"
    assert eng.words(DockerError("permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock")) \
        == "permission denied: the user is not in the docker group"
    assert eng.words(DockerError("first\nError response from daemon: something else")) == "Error response from daemon: something else"
    assert eng.ports("0.0.0.0:8080->80/tcp, [::]:8080->80/tcp, [::]:9000->9000/tcp") == "0.0.0.0:8080->80/tcp, [::]:9000->9000/tcp"
    assert eng.short("sha256:4e1b2c3d4f5a6b7c8d9e") == "4e1b2c3d4f5a" and eng.short(None) == ""
    assert eng.created("2026-11-08 07:10:44 +0000 UTC") == at_local(2026, 11, 8, 7, 10, 44)
    assert eng.created("") == "–" and eng.created("yesterday") == "yesterday"
    assert eng.names("a,b") == ["a", "b"] and eng.names(["a"]) == ["a"] and eng.names(None) == []
    assert eng.liminal_service({"Labels": "a=b,liminal=service"}) and not eng.liminal_service({"Labels": "liminal=services"})
    assert eng.image_ref({"Repository": "<none>", "Tag": "<none>", "ID": "sha256:" + "ab" * 32}) == "ab" * 6
    assert eng.text(u16("The")) == "The" and eng.text(b"caf\xc3\xa9") == "caf\u00e9" and eng.text("as is") == "as is"
    assert eng.broken(Instance("wsl-gentoo", "wsl-gentoo: WslError: no", source="wsl-gentoo"))
    assert not eng.broken(Instance("wsl-gentoo", "Docker in Liminal-Gentoo under WSL 2", source="wsl-gentoo"))
    assert eng.log_lines("no stamp here\n", "") == ["no stamp here"] and eng.span("", "") == ""
    import plugin_platform_docker.engines as engines_mod

    real = sys.modules.get("liminal_libs.logs")
    sys.modules["liminal_libs.logs"] = None  # an older library, without logs.shown: the time of day, as before
    try:
        assert engines_mod.log_stamp("2026-11-08T09:14:03", "5") == at_local(2026, 11, 8, 9, 14, 3, fmt="%H:%M:%S")
    finally:
        sys.modules["liminal_libs.logs"] = real


def test_the_command_line(monkeypatch, capsys):
    p, run, wsl = plugin("Running")
    monkeypatch.setattr(cli, "MACHINE", p)
    assert cli.main(["status"]) == 0 and json.loads(capsys.readouterr().out)["valid"] is True
    assert cli.main(["engines"]) == 0 and capsys.readouterr().out == "wsl-ubuntu: running 29.9.3  (Docker in Liminal-Ubuntu under WSL 2)\n"
    assert cli.main(["containers"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "Containers on wsl-ubuntu (Docker in Liminal-Ubuntu under WSL 2)" and len(out) == 4
    assert out[2].startswith("  web (3f2a9c1e5b7d)  nginx:1.27  running (Up 2 hours)  0.0.0.0:8080->80/tcp")
    assert cli.main(["networks", "wsl-ubuntu"]) == 0 and "  liminal (3a7e9c1d4f6b)  bridge  local  1  IPv6" in capsys.readouterr().out
    assert cli.main(["logs", "wsl-ubuntu", "web", "1"]) == 0 and capsys.readouterr().out.startswith("the last 1 line of web's log")
    assert cli.main(["stop", "wsl-ubuntu", "web"]) == 0 and capsys.readouterr().out.startswith("web stopped on wsl-ubuntu")
    assert cli.main(["remove", "wsl-ubuntu", "mail-example-com"]) == 1
    assert capsys.readouterr().err.strip().endswith("(--force does it anyway)")
    assert cli.main(["remove", "wsl-ubuntu", "mail-example-com", "--force"]) == 0 and "removed" in capsys.readouterr().out
    assert cli.main(["pull", "wsl-ubuntu", "nginx:1.28"]) == 0 and cli.main(["rmi", "wsl-ubuntu", "nginx:1.28"]) == 0
    capsys.readouterr()
    assert cli.main(["start", "wsl-ubuntu", "ghost"]) == 1 and "refused: no container named ghost" in capsys.readouterr().err
    assert cli.main(["dance"]) == 2 and cli.main(["logs", "wsl-ubuntu"]) == 2
    assert capsys.readouterr().err.count("python -m plugin_platform_docker status | engines") == 2
    q, run, wsl = plugin("Stopped")
    monkeypatch.setattr(cli, "MACHINE", q)
    assert cli.main(["status"]) == 1 and cli.main(["engines"]) == 1 and cli.main(["images"]) == 1
    capsys.readouterr()
    assert cli.main(["stop", "wsl-ubuntu", "web"]) == 1 and "refused: wsl-ubuntu is not asked now" in capsys.readouterr().err
    assert run.calls == [] and booted(wsl.calls) == []


class Blocking:
    """A streamer that blocks as a long docker pull would, until it is asked to stop (its `stop`) or killed (`kill`):
    whether it was, and how. Nothing runs."""

    def __init__(self):
        self.started = threading.Event()
        self.killed = threading.Event()
        self.stopped = threading.Event()

    def kill(self) -> None:
        self.killed.set()

    def __call__(self, argv, timeout, line, stop=None):
        line("Pulling from library/postgres")
        self.started.set()
        while not self.killed.wait(0.05):
            if stop is not None and stop():
                self.stopped.set()
                raise eng.Cancelled("docker pull was asked to stop: stopped")
        return 137, "killed"


def pulling(log=None):
    p, run, wsl = plugin("Running")
    blocking = Blocking()
    p._streamer = blocking
    got = {}
    t = threading.Thread(target=lambda: got.update(answer=p.pull("wsl-ubuntu", "postgres:17", log=log)), daemon=True)
    t.start()
    assert blocking.started.wait(5)
    return p, blocking, t, got


def test_a_pull_under_way_ends_when_the_plugin_is_turned_off():
    # the review of 2026-11-21, item 26 (finding 17): detach left docker pull running for up to PULL_S
    p, blocking, t, got = pulling()
    try:
        p.detach()
        t.join(5)
        assert not t.is_alive() and blocking.stopped.is_set()
        assert got["answer"]["ok"] is False and "cancelled" in got["answer"]["said"] and p._rt.pulls == set()
    finally:
        blocking.kill()


def test_a_pull_is_cancellable_from_its_job_and_by_the_platforms_stop():
    assert "pull" in DockerPlugin.CANCEL_HOOKS and "pull" in DockerPlugin.JOB_HOOKS

    class Panel(list):
        cancelled = False

        def __call__(self, s):
            self.append(s)
    panel = Panel()
    p, blocking, t, got = pulling(panel)
    try:
        panel.cancelled = True  # the page's Cancel (liminal-platform's Output.cancel)
        t.join(5)
        assert not t.is_alive() and blocking.stopped.is_set() and got["answer"]["ok"] is False
        assert panel[-1] == "postgres:17 was not pulled on wsl-ubuntu: cancelled (docker keeps the layers that came)"
    finally:
        blocking.kill()
    p, blocking, t, got = pulling()
    try:
        p.app_stopping()
        t.join(5)
        assert not t.is_alive() and blocking.stopped.is_set()
    finally:
        blocking.kill()


def test_the_streamed_command_is_killed_once_it_is_asked_to_stop(monkeypatch):
    class Pipe:
        def __init__(self, proc):
            self.proc = proc

        def readline(self):
            self.proc.dead.wait(5)
            return b""

        def read(self):
            self.proc.dead.wait(5)
            return b""

    class Proc:
        returncode = -9

        def __init__(self, args, **kw):
            self.dead = threading.Event()
            self.stdout, self.stderr = Pipe(self), Pipe(self)

        def kill(self):
            self.dead.set()

        def wait(self):
            self.dead.wait(5)
            return self.returncode
    made = []
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: made.append(Proc(args, **kw)) or made[-1])
    asked = threading.Event()
    threading.Timer(0.3, asked.set).start()
    with pytest.raises(eng.Cancelled, match="asked to stop"):
        eng.stream(["docker", "pull", "postgres:17"], 60, lambda s: None, asked.is_set)
    assert made[0].dead.is_set()


# -- 0.5.2: `local` is this machine's engine, or it is not asked (the review of 2026-11-26, F3) --------------------------
LOCAL = Instance("local", "this machine", command="docker", source="the docker command")
VPS = Instance("context:vps", "ssh://liminal@vps.example.net", command="docker", context="vps", source="a docker context")
INSPECT = ["docker", "context", "inspect", "--format", "{{json .}}"]


def local_plugin(local, **others):
    """The plugin over this machine's docker command (`local`) and, when given, the context vps beside it."""
    run = Docker(local=local, **others)
    found = [LOCAL, *([VPS] if "vps" in others else [])]
    return DockerPlugin(find=lambda: found, runner=run, streamer=run.stream, wsl=Wsl(runner=FakeWsl())), run


def test_local_whose_docker_command_points_at_another_machine_is_not_asked():
    """`docker context use vps`: the engine named local was the VPS, shown as "this machine", and a service's plan put
    its data there. Where the command points is read first (docker context inspect: the client's own files, no engine
    asked), and then nothing else is asked of it: not its version, not a listing, not a change, and it hosts nothing."""
    local, vps = FakeEngine(), FakeEngine(containers=[], images=[])
    local.context = ("vps", "ssh://liminal@vps.example.net")
    p, run = local_plugin(local, vps=vps)
    s = p.status()
    why = ("its docker command points at the context vps (ssh://liminal@vps.example.net): another machine's engine, which "
           "local never means (docker context use, or DOCKER_CONTEXT, chose it; that engine is listed here as context:vps)")
    row = engine_tables(s)[0]["rows"][0]
    assert row[1] == {"text": "this machine", "sub": "the context vps (ssh://liminal@vps.example.net)"}
    assert row[3] == {"text": "not asked", "sub": why}
    assert s["shown"].startswith("context:vps") and s["engines"].startswith(f"local: {why}; context:vps: running")
    # of the docker command that names no context, only where it points was asked
    assert [c for c in run.calls if "--context" not in c] == [INSPECT] and local.asked == [INSPECT[1:]]
    targets = {t.id: t for t in p.runtime_targets()}
    assert (targets["local"].here, targets["local"].state, targets["local"].why) == (False, "not here", why)
    assert targets["context:vps"].state == "not here"  # as before: a service's data stays on this machine
    with pytest.raises(Refusal, match="local does not answer now: its docker command points at the context vps"):
        p.runtime_of(targets["local"])
    asked = len(vps.asked)
    for change in (lambda: p.ask("container", "local", "web", "stop"), lambda: p.ask("remove_container", "local", "web", True),
                   lambda: p.ask("logs", "local", "web", None), lambda: p.ask("pull", "local", "nginx:1.28"),
                   lambda: p.ask("remove_image", "local", "nginx:1.27", True)):
        with pytest.raises(ValueError, match="local is not asked now: its docker command points at the context vps"):
            change()
    assert all(a == INSPECT[1:] for a in local.asked) and len(vps.asked) == asked  # each asked where it points, no more


def test_local_under_a_docker_host_elsewhere_says_docker_host_and_one_on_loopback_is_this_machines():
    local = FakeEngine()
    local.context = ("default", "ssh://liminal@vps.example.net")  # DOCKER_HOST: the default context's endpoint
    p, run = local_plugin(local)
    s = p.status()
    assert s["valid"] is False and s["why"] == (
        "no Docker engine can be read: local: its docker command points at the context default (ssh://liminal@vps.example.net): "
        "another machine's engine, which local never means (DOCKER_HOST sets that)")
    assert run.calls == [INSPECT]
    local.context = ("default", "unix:///run/user/1000/docker.sock")  # rootless Docker's DOCKER_HOST: this machine's
    assert p.ask("refresh")["lines"] == ["local: running 29.9.3"]
    since = run.calls[1:]
    assert since[0] == INSPECT and len(since) == 6 and all(c[:3] == ["docker", "--context", "default"] for c in since[1:])
    assert p.runtime_targets()[0].here is True


def test_local_on_this_machine_is_sent_to_the_context_read_by_name_whatever_is_chosen_after():
    """The docker command points at this machine's engine (Docker Desktop's context, a named pipe): local is asked, and
    every command of it names that context, so a `docker context use` made after the read moves none of them. By its
    order: read, then the context changed, then a change asked, then a service's commands built from what was kept."""
    local, vps = FakeEngine(), FakeEngine(containers=[], images=[])
    local.context = ("desktop-linux", "npipe:////./pipe/dockerDesktopLinuxEngine")
    p, run = local_plugin(local, vps=vps)
    s = p.status()
    assert engine_tables(s)[0]["rows"][0][1] == {"text": "this machine",
                                                 "sub": "the context desktop-linux (npipe:////./pipe/dockerDesktopLinuxEngine)"}
    assert s["shown"] == "local (this machine)" and s["containers"] == "2 running of 3"
    mine = [c for c in run.calls if c[1:3] != ["--context", "vps"]]
    # where it points first; then its version, its listings and the services' reads, each naming the context read
    assert mine[0] == INSPECT and len(mine) > 6 and all(c[:3] == ["docker", "--context", "desktop-linux"] for c in mine[1:])
    assert any("label=liminal=service" in c for c in mine)  # the library's DockerRuntime among them: its prefix carries it
    t = next(t for t in p.runtime_targets() if t.id == "local")
    assert (t.here, t.state, t.why) == (True, "ready", "")
    assert p.runtime_of(t).prefix == ["docker", "--context", "desktop-linux"]  # a service's commands too
    local.context = ("vps", "ssh://liminal@vps.example.net")  # `docker context use vps`, inside what the read keeps
    asked = len(vps.asked)
    with pytest.raises(ValueError, match="local is not asked now: its docker command points at the context vps"):
        p.ask("container", "local", "web", "stop")  # read anew before the change: refused, nothing stopped anywhere
    assert len(vps.asked) == asked and not any(a[0] == "stop" for a in local.asked + vps.asked)
    assert p.runtime_of(t).prefix == ["docker", "--context", "desktop-linux"]  # what was kept still names this machine's
    assert p.ask("refresh")["lines"][0].startswith("local: its docker command points at the context vps")
    local.context = ("desktop-linux", "npipe:////./pipe/dockerDesktopLinuxEngine")
    done = p.ask("container", "local", "web", "stop")
    assert done["ok"] and ["docker", "--context", "desktop-linux", "stop", "-t", "20", "web"] in run.calls


def test_a_docker_command_that_cannot_say_where_it_points_is_read_as_before_and_hosts_no_service():
    local = FakeEngine()
    local.context = None  # nerdctl (LIMINAL_DOCKER_COMMAND): it has no contexts
    p, run = local_plugin(local)
    s = p.status()
    note = ('where its docker command points could not be read (unknown command "context" for "nerdctl"), so it is not shown '
            "to be this machine's engine and hosts no service (a service's data stays on this machine: decision 13)")
    row = engine_tables(s)[0]["rows"][0]
    assert row[1] == "this machine" and row[3] == {"text": "running", "sub": note} and s["valid"] is True
    assert ["docker", "version", "--format", "{{json .}}"] in run.calls and not any("--context" in c for c in run.calls)
    t = p.runtime_targets()[0]
    assert (t.here, t.state, t.why) == (False, "not here", note)
    with pytest.raises(Refusal, match="local hosts no service: where its docker command points could not be read"):
        p.runtime_of(t)
    assert p.ask("container", "local", "web", "stop")["ok"]  # its page's own changes, as before


def test_an_endpoint_of_this_machine_and_a_context_as_docker_prints_it():
    for end in ("npipe:////./pipe/docker_engine", "unix:///var/run/docker.sock", "UNIX:///run/user/1000/docker.sock",
                "tcp://127.0.0.1:2375", "tcp://localhost:2376/", "tcp://[::1]:2375"):
        assert eng.here_endpoint(end), end
    for end in ("ssh://liminal@vps.example.net", "tcp://10.0.0.5:2376", "tcp://127.0.0.1.example.net:2375",
                "tcp://localhost.example.net", "https://127.0.0.1:2376", "this machine", "", None):
        assert not eng.here_endpoint(end), end
    one = {"Name": "vps", "Endpoints": {"docker": {"Host": "ssh://me@vps"}}}
    assert eng.current_context(json.dumps(one)) == eng.current_context(json.dumps([one], indent=4)) == ("vps", "ssh://me@vps")
    for wrong in ("", "[]", "{}", "not json", json.dumps({"Name": "vps"}),
                  json.dumps({"Name": "--host=ssh://x", "Endpoints": {"docker": {"Host": "unix:///var/run/docker.sock"}}}),
                  json.dumps({"Name": "vps", "Endpoints": {"kubernetes": {"Host": "https://x"}}})):
        with pytest.raises(DockerError, match="docker context inspect named no context"):
            eng.current_context(wrong)
    assert eng.follows(LOCAL) and not eng.follows(VPS)
    assert not eng.follows(Instance("local", "this machine", command="wsl -d Liminal-Ubuntu --exec docker"))
    assert not eng.follows(Instance("host", "tcp://10.0.0.5:2376", host="tcp://10.0.0.5:2376"))
    e = eng.Engine.for_instance(LOCAL, runner=lambda argv, timeout: (0, "", ""))
    with pytest.raises(DockerError, match="is not a docker context's name"):
        e.pinned("--host=ssh://x")
    assert e.pinned("default").line("ps") == [e.command, "--context", "default", "ps"] and e.where == "this machine"


# -- 0.5.2: a container's log is read from the page alone (the review of 2026-11-26, F2) -------------------------------
UNLOCK = "5f0a1c9e7b3d4e2f8a6b0c1d2e3f4a5b"


def test_a_containers_log_is_read_only_from_the_page():
    """Jenkins prints its unlock password into its container's log. As a read (until 0.5.1), any plugin and any program
    on this machine, through the platform, had those lines. Another plugin's ask and an ask that names no one are
    refused before the engine is asked anything; the page's own ask reads them as before. Asked through the library's
    own App, whose ask names who asks as the platform's does."""
    asking = pytest.importorskip("liminal_libs.apps.asking", reason="no hook is asked only from its page before liminal-libs 1.66.0")
    from liminal_libs import internal
    from liminal_libs.apps import App
    from liminal_libs.machines.plugin import MachinePlugin

    class Neighbour(MachinePlugin):
        name, title = "neighbour", "Neighbour"

        def wants(self, hook, *args):
            """Not a hook: one of Docker's asked through the app."""
            return self.app.ask("docker", hook, *args)

    class Platform(App):
        NAME, TITLE, ICON = "platform", "Platform", "chip"

        def from_page(self, hook, *args):
            with asking.asking(asking.PAGE):
                return self.ask("docker", hook, *args)

    name = "liminal-jenkins-ci-controller"
    engine = FakeEngine(containers=[{**rows("ps.jsonl")[0], "Names": name, "Labels": "liminal=service,liminal.service=jenkins/ci"}])
    engine.log = ("2026-11-08T09:14:03.000000000Z Please use the following password to proceed to installation:\n"
                  f"2026-11-08T09:14:03.100000000Z {UNLOCK}\n", "")
    p, run, wsl = plugin("Running", engine=engine)
    assert "logs" in internal.page_only(p) and "logs" not in internal.declared(p, "READ_HOOKS")
    audience = getattr(internal, "audience", None)  # liminal-libs 1.107.0: what the platform asks its login for
    assert audience is None or audience(p, "logs") == "page"
    assert asking.refusal(p, "logs", asking.PAGE) == ""
    assert asking.refusal(p, "logs", "neighbour") == ("docker's logs is asked only from its page, never by another plugin: "
                                                      "neighbour asked it.")
    assert asking.refusal(p, "logs", None) == ("docker's logs is asked only from its page. This ask names no asker: neither "
                                               "the page nor a plugin.")
    app, neighbour = Platform(log=lambda m: None, login=None), Neighbour()
    app.attach(p)
    app.attach(neighbour)
    try:
        args = ("wsl-ubuntu", name, 200)
        for ask in (lambda: neighbour.wants("logs", *args), lambda: app.ask("docker", "logs", *args)):
            with pytest.raises(asking.AskRefused, match="docker's logs is asked only from its page") as refused:
                ask()
            assert refused.value.status == 403 and refused.value.hook == "logs" and UNLOCK not in str(refused.value)
        assert run.calls == [] and engine.asked == []  # refused before the engine, or WSL, is asked anything
        got = app.from_page("logs", *args)
        assert got["ok"] and any(line.endswith(UNLOCK) for line in got["lines"])
        assert ["logs", "--tail", "200", "--timestamps", name] in engine.asked
        assert neighbour.wants("refresh")["ok"]  # a read, as before
    finally:
        app.detach(neighbour.name)
        app.detach(p.name)



def test_an_odd_or_early_stamp_never_loses_the_logs_read():
    """The log-timestamps review (L4): a stamp before 1970 (Windows' Python 3.12 raises there) or of year 1 is shown,
    never raised, so the rest of the log is still read."""
    from plugin_platform_docker.engines import log_stamp

    for seconds, fraction in (("1960-06-01T12:00:00", "5"), ("0001-01-01T00:00:00", None), ("2026-11-08T09:30:01", "123456789")):
        assert isinstance(log_stamp(seconds, fraction), str) and log_stamp(seconds, fraction)


def test_its_library_floor_is_the_one_that_reads_two_pipes_as_it_counts_them():
    """The T37d review's m3: its runner takes `err=`, which liminal-libs 1.116.4 asks for too, but only 1.116.5 counts
    the turns two pipes take in the room it asks and masks docker's words before it cuts them; so 1.116.5 is its
    floor. Undone (the floor it had), an install beside 1.116.4 is let through."""
    import re
    import tomllib
    from pathlib import Path

    project = tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    (floor,) = [d for d in project["project"]["dependencies"] if d.startswith("liminal-libs")]
    got = tuple(int(x) for x in re.search(r">=\s*([\d.]+)", floor).group(1).split("."))
    assert got >= (1, 116, 5), floor
