"""0.4.0: the one "run a service" interface (liminal-libs 1.93.0's ContainerHost) on Docker inside Liminal-Ubuntu, its
first engine (decision 4). The plugin is attached to a real apps.App beside the library's stand-in firewall, a stand-in
WSL plugin that holds the distribution, and stand-in service plugins, so the asker's gates are the real ones. Every
docker command goes through the plugin's own runner to the library's FakeDocker; WSL's own command is FakeWsl's: nothing
runs, nothing is pulled, no port is opened, no distribution is booted."""
from __future__ import annotations

import itertools
import json

import pytest

from liminal_libs.apps import App, asking
from liminal_libs.apps.asking import AskRefused
from liminal_libs.instances import Refusal
from liminal_libs.machines import containers as C
from liminal_libs.machines import standins
from liminal_libs.machines.standins import FakeDocker, ServiceOwner, StandInNetworkHost, StandInWsl
from liminal_libs.machines.wsl import Wsl
from plugin_platform_docker import DockerPlugin
from plugin_platform_docker import Refusal as DockerRefusal
from test_plugin import FakeWsl, Ubuntu, booted

DIG = "sha256:" + "a" * 64
SECRET = "canary-Qz71-never-shown"
# liminal-libs 1.111.0 (the user, 2026-11-30: "Label with its backup"): a container names the backup its update made,
# and a Roll back… puts back that one (it took the newest whole backup until then)
LABELLED = hasattr(C, "BACKUP_LABEL")
CONTROLLER, HOME = "liminal-jenkins-ci-controller", "liminal-jenkins-ci-home"
# liminal-libs 1.111.1 (the user, 2026-11-30: "Keep it until answered"): the older …-previous stays until the update's
# new container has answered (Docker keeps the one set aside under …-before)
KEPT_UNTIL_ANSWERED = hasattr(C, "PREVIOUS_KEPT_UNTIL_ANSWERED")


class Frame(App):
    NAME = "frame"

    def __init__(self, login):
        super().__init__(log=lambda m: None, login=login)
        self.off: set[str] = set()

    def disabled(self):
        return set(self.off)

    def known_plugins(self):
        return list(self._plugins.values())


def spec(owner="jenkins", name="ci", host=8080, lan=True, secrets=()):
    return {"owner": owner, "name": name, "title": owner.capitalize(), "system": "linux", "parts": [{
        "name": "controller",
        "image": {"ref": "docker.io/jenkins/jenkins:2.528.2-lts-jdk21", "digest": DIG, "system": "linux",
                  "platforms": ["linux/amd64"], "size": 300_000_000, "licence": "MIT"},
        "ports": [{"name": "web", "container": 8080, "host": host, "lan": lan}],
        "volumes": [{"name": "home", "path": "/var/jenkins_home", "holds": "its jobs and history", "owner": 1000}],
        "env": {"JAVA_OPTS": "-Dhudson.model.UsageStatistics.disabled=true"}, "secrets": list(secrets),
        "readable": [{"name": "unlock", "volume": "home", "path": "secrets/initialAdminPassword"}],
        "memory": 2 << 30, "health": {"port": "web", "path": "/login", "ready_s": 30}}]}


class OwnDocker:
    """The library's FakeDocker as this machine's own docker command (0.5.2): `docker context inspect` answered from
    `context` (its current context and that context's endpoint: the client's own files, no engine asked), and the
    context each other command is sent to by name kept (`named`) and taken off before the stand-in reads it."""

    def __init__(self, fake, context=("default", "npipe:////./pipe/docker_engine")):
        self.fake, self.context = fake, context
        self.named: list[str] = []
        self.inspected = 0

    def _own(self, argv) -> tuple[list[str], list[str]]:
        argv = [str(a) for a in argv]
        at = next(k for k, a in enumerate(argv) if a.rsplit("/", 1)[-1].lower() in ("docker", "docker.exe"))
        if argv[at + 1:at + 2] == ["--context"]:
            self.named.append(argv[at + 2])
            argv = argv[:at + 1] + argv[at + 3:]
        return argv, argv[at + 1:]

    def __call__(self, argv, timeout, **kw):
        argv, words = self._own(argv)
        if words[:2] == ["context", "inspect"]:
            self.inspected += 1
            name, end = self.context
            return 0, json.dumps({"Name": name, "Endpoints": {"docker": {"Host": end}}}), ""
        return self.fake(argv, timeout, **kw)

    def stream(self, argv, timeout, line, stop=None):
        return self.fake.stream(self._own(argv)[0], timeout, line, stop)


LOCAL = "local"


class World:
    def __init__(self, tmp_path, state="Running", holds=True, local=None):
        self.fake = FakeDocker(version="29.9.3") if local is None else local.fake
        self.wsl_cmd = FakeWsl(state=state)
        ubuntu = Ubuntu(wsl=Wsl(runner=self.wsl_cmd))
        self.login = standins.login({"JENKINS_ADMIN_PASSWORD": SECRET})
        out = standins.Outside(sleep=lambda s: None, health=lambda h, p, path: True, platform="windows::TEST",
                               holders=lambda port: [], folder=tmp_path)
        if local is not None:  # this machine's own docker command (0.5.2), in place of Docker inside Liminal-Ubuntu
            from liminal_libs.docker import Instance

            self.docker = DockerPlugin(find=lambda: [Instance(LOCAL, "this machine", source="the docker command")],
                                       wsl=Wsl(runner=self.wsl_cmd), runner=local, streamer=local.stream,
                                       service_runner=local, env={}, outside=out)
        else:
            self.docker = DockerPlugin(machines=[ubuntu], wsl=Wsl(runner=self.wsl_cmd), runner=self.fake,
                                       streamer=self.fake.stream, service_runner=self.fake, env={}, outside=out)
        self.app = Frame(self.login)
        self.firewall = StandInNetworkHost()
        self.holder = StandInWsl()
        object.__setattr__(self.holder, "name", "wsl-ubuntu")  # the WSL plugin that offers the engine holds it
        self.jenkins = ServiceOwner("jenkins", host="docker")
        self.gocd = ServiceOwner("gocd", host="docker")
        for p in (self.docker, self.firewall, *([self.holder] if holds else []), self.jenkins, self.gocd):
            self.app.attach(p)

    def page(self, plugin, hook, *args):
        with asking.asking(asking.PAGE):
            return self.app.ask(plugin, hook, *args)

    def grant(self, plugin="jenkins"):
        self.page("docker", "grant_service", plugin, "wsl-ubuntu")
        if "docker" not in self.firewall.network_grants():
            self.page("standin-firewall", "grant_network", "docker")

    def wait(self, work, who=None):
        w = self.docker._svc.works.get(work)
        w.thread.join(20)
        assert not w.thread.is_alive()
        return (who or self.jenkins).call("service_work", work, 0)

    def carry(self, action, spec_=None, options=None, target="", who=None):
        who = who or self.jenkins
        sid = f"{who.name}/ci"
        plan = who.call("service_plan", action, sid, spec_, target, options or {})
        for a in plan["approve"]:
            words = self.page(a["plugin"], "plan_words", a["plan"])
            needed = {x["name"] for x in words["accepts"]}
            order = standins._ACCEPT_ORDER[a["plugin"] == "docker"]
            self.page(a["plugin"], "approve_plan", a["plan"], *[k in needed for k in order])
        return plan, self.wait(who.call("apply_plan", plan["plan"])["work"], who=who)


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_docker_inside_liminal_ubuntu_is_its_target(world):
    got = world.jenkins.call("hosting", "jenkins", {"linux": spec()})
    t = got["targets"][0]
    assert t["id"] == "wsl-ubuntu" and t["state"] == "ready" and t["wsl"] == "Liminal-Ubuntu"
    assert t["stack"] == "wsl" and t["path"] == "wsl-nat" and t["firewall"] == "windows"
    assert t["wsl_plugin"] == "wsl-ubuntu" and t["fit"]["takes"] == "" and t["version"] == "29.9.3"
    assert "Liminal-Ubuntu's virtual disk" in t["where_data"]


def test_an_install_runs_every_command_through_wsl_exactly(world):
    world.grant()
    plan, end = world.carry("install", spec(secrets=[{"variable": "JENKINS_ADMIN_PASSWORD", "env": "ADMIN_PASSWORD"}]),
                            target="wsl-ubuntu")
    assert end["ok"], end
    service = [c for c in world.fake.calls if c["key"] not in ("version", "ps", "images", "volume ls", "network ls")
               or "--filter" in c["argv"]]
    assert all(c["argv"][:5] == ["wsl", "-d", "Liminal-Ubuntu", "--exec", "docker"] for c in service)
    create = next(c for c in world.fake.calls if c["key"] == "create")
    line = " ".join(create["argv"])
    assert "--restart no" in line and "-p 8080:8080/tcp" in line and f"--memory {2 << 30}" in line
    assert "-e ADMIN_PASSWORD" in line and SECRET not in line
    assert create["env"] == {"ADMIN_PASSWORD": SECRET, "WSLENV": "ADMIN_PASSWORD/u"}
    assert "-v liminal-jenkins-ci-home:/var/jenkins_home" in line and line.endswith("@" + DIG)
    assert "trusted_host_interfaces=eth0" in " ".join(world.fake.argv_of("network create")[0])
    assert world.holder.asked == [("hold", "Liminal-Ubuntu")]
    # wsl itself: its list, and the WSL plugin's own look inside the running distribution (never one that is stopped)
    assert all(c[:5] == ["wsl", "-d", "Liminal-Ubuntu", "--exec", "docker"] for c in booted(world.wsl_cmd.calls))
    said = json.dumps([plan, end, world.page("docker", "status")])
    assert SECRET not in said


def test_a_stopped_distribution_runs_no_command_at_all(tmp_path):
    w = World(tmp_path, state="Stopped")
    w.grant()
    with pytest.raises(Refusal, match="Nothing here starts it"):
        w.jenkins.call("service_plan", "install", "jenkins/ci", spec(), "wsl-ubuntu", {})
    assert w.fake.calls == [] and booted(w.wsl_cmd.calls) == []


def test_its_own_remove_refuses_a_services_container(world):
    world.grant()
    world.carry("install", spec(), target="wsl-ubuntu")
    with pytest.raises(DockerRefusal, match="remove it on jenkins's page"):
        world.docker.remove_container("wsl-ubuntu", "liminal-jenkins-ci-controller", True)
    assert "liminal-jenkins-ci-controller" in world.fake.containers and world.fake.argv_of("rm") == []


def test_its_own_changes_are_its_pages_alone(world):
    for hook, args in (("container", ("wsl-ubuntu", "x", "stop")), ("remove_container", ("wsl-ubuntu", "x")),
                       ("pull", ("wsl-ubuntu", "nginx:1.27")), ("remove_image", ("wsl-ubuntu", "nginx")),
                       ("choose_engine", ("wsl-ubuntu",))):
        with pytest.raises(AskRefused):
            world.jenkins.call(hook, *args)


def test_without_its_wsl_plugins_hold_the_lifecycle_differs(tmp_path):
    w = World(tmp_path, holds=False)
    w.grant()
    plan = w.jenkins.call("service_plan", "install", "jenkins/ci", spec(), "wsl-ubuntu", {})
    assert "accept_differs" in [a["name"] for a in plan["accepts"]]


def test_turning_it_off_stops_its_page_services(world):
    world.grant()
    world.carry("install", spec(), target="wsl-ubuntu")
    world.app.off.add("docker")
    world.app.detach("docker")
    assert world.fake.containers["liminal-jenkins-ci-controller"]["state"] == "exited"
    assert world.fake.argv_of("rm") == [] and world.fake.argv_of("volume rm") == []


def test_the_page_lists_services_plans_plugins_and_kept_data(world):
    s = world.page("docker", "status")
    titles = [t["title"] for t in s["tables"]]
    assert titles[-4:] == ["Liminal's services", "Waiting for your answer", "Service plugins", "Kept data"]
    assert {"approve", "decline", "grant", "revoke", "forget"} <= {f["id"] for f in s["forms"]}
    approve = next(f for f in s["forms"] if f["id"] == "approve")
    assert [x["name"] for x in approve["fields"]] == ["plan", "accept_lan", "accept_kept_secret", "accept_differs",
                                                      "accept_boot", "accept_no_backup", "accept_data"]


def test_the_conformance_sequence_runs_on_docker_in_wsl(world):
    world.grant()

    def wait(work):
        return world.wait(work)
    done = standins.conformance(world.jenkins, world.page, spec(), "wsl-ubuntu", wait)
    assert done[-1] == "conformance"
    assert world.fake.containers == {} and world.fake.volumes == {} and world.fake.networks == {}


def service_flow(tmp_path) -> FakeDocker:
    """Every service command the plugin runs (for its API card's test): the conformance sequence, a log read, a file."""
    w = World(tmp_path)
    w.grant()
    w.carry("install", spec(), target="wsl-ubuntu")
    w.fake.volumes["liminal-jenkins-ci-home"]["files"]["secrets/initialAdminPassword"] = b"x"
    w.jenkins.call("hosted_file", "jenkins/ci", "controller", "unlock")
    w.carry("stop")
    w.jenkins.call("hosted_file", "jenkins/ci", "controller", "unlock")
    w.jenkins.call("hosted_logs", "jenkins/ci")
    w.carry("start")
    w.carry("update", {**spec(), "parts": [{**spec()["parts"][0], "image": {**spec()["parts"][0]["image"],
                                                                          "digest": "sha256:" + "b" * 64}}]})
    w.carry("rollback", options={"choice": "backup"})
    w.carry("remove")
    w.carry("delete_data", options={"backups": "delete"})
    # 0.5.0: an image built here, and a recipe's command run in it
    w.docker.out.fetch = standins.FakeFetch({URL: WHEEL})
    approved(w, w.jenkins.call("service_plan", "install", "jenkins/ci", built_spec(), "wsl-ubuntu", {}))
    w.jenkins.call("hosted_run", "jenkins/ci", "controller", "mkrepo", "second")
    w.jenkins.call("segments")
    return w.fake


def _of(digest):
    s = spec()
    s["parts"][0]["image"]["digest"] = digest
    return s


@pytest.mark.skipif(not LABELLED, reason="liminal-libs before 1.111.0 puts back the newest whole backup")
def test_a_rollback_after_updates_that_failed_puts_back_the_backup_of_the_update_it_undoes(world):
    """The order the user asked about, on Docker inside Liminal-Ubuntu: the update a Roll back… undoes made a backup
    (<older/>), and the version it put in wrote <newer/>. Two later updates each made another whole backup (<newer/>)
    and then replaced nothing: their pull failed. The container names its own update's backup (a label the engine
    keeps), pruning keeps that one besides the two newest, and the Roll back… puts it back, never a newer whole one."""
    world.grant()
    world.carry("install", spec(), target="wsl-ubuntu")
    files = world.fake.volumes[HOME]["files"]
    files["config.xml"] = b"<older/>"
    _, end = world.carry("update", _of("sha256:" + "b" * 64))
    assert end["ok"], end
    folder = world.docker.out.folder / "containers" / "backups" / "jenkins-ci"
    [first] = [d.name for d in folder.iterdir()]
    assert world.fake.containers[CONTROLLER]["labels"]["liminal.backup"] == first
    files["config.xml"] = b"<newer/>"
    world.fake.fail["pull"] = "manifest unknown"
    for _ in range(2):
        _, end = world.carry("update", _of("sha256:" + "c" * 64))
        assert end["ok"] is False and "manifest unknown" in end["answer"]["said"]
    del world.fake.fail["pull"]
    later = sorted(d.name for d in folder.iterdir() if d.name != first)
    assert len(later) == 2 and first < later[0]
    plan, end = world.carry("rollback", options={"choice": "backup"})
    assert first in plan["words"] and not any(n in plan["words"] for n in later)
    assert end["ok"], end
    assert world.fake.volumes[HOME]["files"]["config.xml"] == b"<older/>"  # not <newer/>
    assert world.fake.containers[CONTROLLER]["image"].endswith(DIG)


@pytest.mark.skipif(not KEPT_UNTIL_ANSWERED, reason="liminal-libs before 1.111.1 removes the older …-previous first")
def test_an_update_keeps_the_older_previous_until_its_new_container_has_answered(world):
    """liminal-libs 1.111.1 (the user, 2026-11-30: "Keep it until answered"), on Docker inside Liminal-Ubuntu: while
    a second update's new container is waited for, the one it set aside is …-before and the older …-previous is still
    there; it is removed only once the new one has answered, as the one before takes its name."""
    world.grant()
    world.carry("install", spec(), target="wsl-ubuntu")
    _, end = world.carry("update", _of("sha256:" + "b" * 64))
    assert end["ok"], end
    second = world.fake.containers[CONTROLLER]["id"]
    names = [CONTROLLER, CONTROLLER + "-before", CONTROLLER + "-previous"]
    seen: list = []

    def health(host, port, path):  # asked while the new container is waited for
        seen.append([n for n in names if n in world.fake.containers])
        return True
    world.docker.out.health = health
    _, end = world.carry("update", _of("sha256:" + "c" * 64))
    assert end["ok"], end
    assert seen and all(s == names for s in seen)  # all three meanwhile
    assert [n for n in names if n in world.fake.containers] == [CONTROLLER, CONTROLLER + "-previous"]
    assert world.fake.containers[CONTROLLER + "-previous"]["id"] == second  # the one before; the older one removed


@pytest.mark.skipif(not KEPT_UNTIL_ANSWERED, reason="liminal-libs before 1.111.1 removes the older …-previous first")
def test_an_update_whose_new_container_never_answers_keeps_the_older_previous_to_go_back_to(world):
    """The order the user answered (2026-11-30: "Keep it until answered"), on Docker inside Liminal-Ubuntu: a second
    update's new container never answered, and its undo named the one before back. The older …-previous was removed
    before the swap, so a Roll back… had nothing to go back to; it is kept now, and the Roll back… goes back to it."""
    world.grant()
    world.carry("install", spec(), target="wsl-ubuntu")
    first = world.fake.containers[CONTROLLER]["id"]
    _, end = world.carry("update", _of("sha256:" + "b" * 64))
    assert end["ok"], end
    second = world.fake.containers[CONTROLLER]["id"]
    assert world.fake.containers[CONTROLLER + "-previous"]["id"] == first
    ticks = itertools.count(0, 100)
    world.docker.out.health = lambda host, port, path: False
    world.docker.out.clock = lambda: float(next(ticks))
    _, end = world.carry("update", _of("sha256:" + "c" * 64))
    assert end["ok"] is False and "did not answer" in end["answer"]["said"]
    assert world.fake.containers[CONTROLLER]["id"] == second and world.fake.containers[CONTROLLER]["state"] == "running"
    assert world.fake.containers[CONTROLLER + "-previous"]["id"] == first  # the older one, kept to go back to
    assert CONTROLLER + "-before" not in world.fake.containers
    world.docker.out.health = lambda host, port, path: True
    _, end = world.carry("rollback")
    assert end["ok"], end
    assert world.fake.containers[CONTROLLER]["id"] == first and CONTROLLER + "-previous" not in world.fake.containers


def test_an_engine_on_another_machine_never_hosts_a_service(tmp_path):
    from liminal_libs.docker import Instance

    fake = FakeDocker(version="29.9.3")
    p = DockerPlugin(find=lambda: [Instance("context:vps", "ssh://me@vps.example", context="vps", source="a docker context")],
                     runner=fake, streamer=fake.stream, service_runner=fake, wsl=Wsl(runner=FakeWsl()), env={},
                     outside=standins.Outside(sleep=lambda s: None, platform="windows::TEST", folder=tmp_path))
    t = p.runtime_targets()[0]
    assert (t.here, t.state) == (False, "not here") and "stays on this machine" in t.why


def test_a_windows_engine_is_left_to_the_windows_containers_plugin(tmp_path):
    from liminal_libs.docker import Instance

    fake = FakeDocker(version="29.9.3")
    fake._answer_version = fake._answer

    def windows(key, args, stdin, env, out):
        if key == "version":
            return 0, json.dumps({"Client": {"Version": "29"}, "Server": {"Version": "29", "Os": "windows", "Arch": "x86_64"}}), ""
        return fake._answer_version(key, args, stdin, env, out)
    fake._answer = windows
    own = OwnDocker(fake)  # 0.5.2: this machine's own docker command, pointing at this machine's engine
    p = DockerPlugin(find=lambda: [Instance("local", "this machine", source="the docker command")], runner=own,
                     streamer=own.stream, service_runner=own, wsl=Wsl(runner=FakeWsl()), env={},
                     outside=standins.Outside(sleep=lambda s: None, platform="windows::TEST", folder=tmp_path))
    t = p.runtime_targets()[0]
    assert t.state == "not here" and "Windows containers plugin" in t.why
    assert own.inspected == 1 and own.named == ["default"] * len(fake.calls)  # each command sent to the context read


def test_a_plain_stand_in_runner_never_runs_a_service_command_for_real(tmp_path):
    w = World(tmp_path)
    w.docker._service_runner = None
    with pytest.raises(DockerRefusal, match="takes no standard input"):
        w.docker._service_command(["docker", "create"], 5, env={"X": "y"})


def test_a_plan_says_where_the_engine_keeps_its_data_in_its_own_word(world):
    # 0.4.1: docker info's DockerRootDir (liminal-libs 1.95.0's data_root, read_root on), beside the target's words
    world.grant()
    world.fake.root = "/mnt/wsl-data/docker"
    plan = world.jenkins.call("service_plan", "install", "jenkins/ci", spec(), "wsl-ubuntu", {})
    assert "virtual disk (unregistering Liminal-Ubuntu deletes it) (/mnt/wsl-data/docker)." in plan["words"]
    info = world.fake.argv_of("info")
    assert info and all(a[:5] == ["wsl", "-d", "Liminal-Ubuntu", "--exec", "docker"] for a in info)
    assert set(world.fake.changes()) <= {"images"}  # a plan changes nothing (its listing of images is a read)


# -- 0.5.0 (liminal-libs 1.97.0): an image built here, and a recipe's command in a running part -------------------------
WHEEL = b"a pinned file's bytes " * 32
URL = "https://files.pythonhosted.org/packages/aa/merc-7.2.4-py3-none-any.whl"
FILE = "merc-7.2.4-py3-none-any.whl"
BASE = {"ref": "docker.io/library/python:3.13.18-slim-trixie", "digest": "sha256:" + "e" * 64, "system": "linux",
        "platforms": ["linux/amd64"]}


def built_spec():
    import hashlib

    s = spec()
    part = s["parts"][0]
    del part["image"]
    part["build"] = {"base": BASE, "tag": "liminal/jenkins-controller:1.0", "version": "1.0",
                     "files": [{"name": FILE, "url": URL, "sha256": hashlib.sha256(WHEEL).hexdigest(),
                                "size": len(WHEEL)}],
                     "dockerfile": f"FROM {BASE['ref']}@{BASE['digest']}\nCOPY {FILE} /tmp/{FILE}\n"
                                   f"RUN python -m pip install --no-index /tmp/{FILE}\n"}
    part["commands"] = [{"name": "mkrepo", "title": "Make a repository", "argv": ["hg", "init", "/srv/hg/{repo}"],
                         "args": [{"name": "repo", "label": "Repository"}]}]
    return s


def approved(world, plan):
    for a in plan["approve"]:
        words = world.page(a["plugin"], "plan_words", a["plan"])
        needed = {x["name"] for x in words["accepts"]}
        world.page(a["plugin"], "approve_plan", a["plan"], *[k in needed for k in words["approve_args"]])
    return world.wait(world.jenkins.call("apply_plan", plan["plan"])["work"])


def test_an_image_is_built_here_through_its_engine_from_its_pinned_files_alone(world):
    world.docker.out.fetch = standins.FakeFetch({URL: WHEEL})
    world.grant()
    plan = world.jenkins.call("service_plan", "install", "jenkins/ci", built_spec(), "wsl-ubuntu", {})
    assert "accept_build" in [a["name"] for a in plan["accepts"]] and world.docker.out.fetch.asked == []
    end = approved(world, plan)
    assert end["ok"], end
    [argv] = world.fake.argv_of("build")
    assert argv[:5] == ["wsl", "-d", "Liminal-Ubuntu", "--exec", "docker"] and argv[-3:] == ["-f", "Dockerfile", "-"]
    assert "--pull=false" in argv and "--network=default" in argv
    [b] = world.fake.builds
    assert set(b["files"]) == {"Dockerfile", FILE} and b["files"][FILE] == WHEEL
    c = world.fake.containers["liminal-jenkins-ci-controller"]
    assert c["image"] == b["id"] and c["labels"]["liminal.built"] == b["id"]


def test_a_recipes_command_runs_through_docker_exec_for_its_owner_alone(world):
    world.docker.out.fetch = standins.FakeFetch({URL: WHEEL})
    world.grant()
    assert approved(world, world.jenkins.call("service_plan", "install", "jenkins/ci", built_spec(), "wsl-ubuntu",
                                              {}))["ok"]
    with pytest.raises(AskRefused):
        world.page("docker", "hosted_run", "jenkins/ci", "controller", "mkrepo", "second")
    said = world.jenkins.call("hosted_run", "jenkins/ci", "controller", "mkrepo", "second")
    assert said["ok"] and world.fake.execs == [{"container": "liminal-jenkins-ci-controller",
                                                "argv": ["hg", "init", "/srv/hg/second"]}]
    [argv] = [a for a in world.fake.argv_of("exec") if "cat" not in a]
    assert argv[:5] == ["wsl", "-d", "Liminal-Ubuntu", "--exec", "docker"]
    with pytest.raises(Exception, match="Repository is a name"):
        world.jenkins.call("hosted_run", "jenkins/ci", "controller", "mkrepo", "-rf")


# -- 0.5.2: `local` is this machine's engine, or it hosts nothing (the review of 2026-11-26, F3) ------------------------
def test_local_pointed_at_another_machine_hosts_no_service_and_is_asked_nothing(tmp_path):
    """`docker context use vps` (or DOCKER_HOST) made the engine named local the VPS: it was "ready", "on this
    machine's disk", and a service's plan put its container and its volumes there. Now its target is not here, in
    words, a plan on it is refused, and the engine is asked nothing at all: only the docker command, where it points."""
    own = OwnDocker(FakeDocker(version="29.9.3"), context=("vps", "ssh://me@vps.example"))
    w = World(tmp_path, local=own)
    why = ("its docker command points at the context vps (ssh://me@vps.example): another machine's engine, which local "
           "never means (docker context use, or DOCKER_CONTEXT, chose it)")
    [t] = w.jenkins.call("hosting", "jenkins", {"linux": spec()})["targets"]
    assert (t["id"], t["here"], t["state"], t["why"]) == (LOCAL, False, "not here", why)
    assert t["fit"]["parts"]["target"] == {"fit": "cannot", "words": why}
    w.page("docker", "grant_service", "jenkins", LOCAL)
    with pytest.raises(Refusal, match="local is not on this machine: only this machine's engines host services"):
        w.jenkins.call("service_plan", "install", "jenkins/ci", spec(), LOCAL, {})
    assert own.fake.calls == [] and own.named == [] and own.inspected >= 1
    own.context = ("default", "tcp://10.0.0.5:2376")  # DOCKER_HOST, to another machine
    w.docker.refresh()
    w.docker.forget_targets()
    [t] = w.jenkins.call("hosting", "jenkins", {"linux": spec()})["targets"]
    assert (t["here"], t["state"]) == (False, "not here") and t["why"].endswith("which local never means (DOCKER_HOST sets that)")
    assert own.fake.calls == []


def test_local_on_this_machine_hosts_as_before_each_command_sent_to_the_context_read(tmp_path):
    own = OwnDocker(FakeDocker(version="29.9.3"), context=("rootless", "unix:///run/user/1000/docker.sock"))
    w = World(tmp_path, local=own)
    [t] = w.jenkins.call("hosting", "jenkins", {"linux": spec()})["targets"]
    assert (t["id"], t["here"], t["state"], t["why"]) == (LOCAL, True, "ready", "")
    rt = w.docker.runtime_of(w.docker.targets()[0])
    assert rt.prefix[-2:] == ["--context", "rootless"]
    rt.run("version", "--format", "{{json .}}")  # one of the library's own commands, through the service runner
    assert own.fake.calls and own.named == ["rootless"] * len(own.fake.calls)


# -- 0.5.6 (T37d; the T37c review's M2): a container's standard error streamed into a file of its own -----------------
def test_the_service_runner_writes_a_commands_errors_to_the_file_err_names(monkeypatch, tmp_path):
    """With `out` and `err`, the command's output and errors go to their own files as they come (the library streams a
    container's log through two pipes): nothing held here, its errors answered "". Undone (no `err`), its errors are
    held whole and given back."""
    import subprocess

    from plugin_platform_docker import engines

    seen = {}

    def run(args, **kw):
        seen.update(kw)
        kw["stdout"].write(b"2026-12-04T10:00:00Z out\n")
        kw["stderr"].write(b"2026-12-04T10:00:01Z err\n")
        return subprocess.CompletedProcess(args, 0, None, None)
    monkeypatch.setattr(subprocess, "run", run)
    out, err = tmp_path / "out", tmp_path / "err"
    got = engines.service_run(["docker", "logs", "--timestamps", "c"], 5, binary=True, out=str(out), err=str(err))
    assert got == (0, b"", "") and seen["stderr"] is not subprocess.PIPE
    assert out.read_bytes() == b"2026-12-04T10:00:00Z out\n" and err.read_bytes() == b"2026-12-04T10:00:01Z err\n"


@pytest.mark.parametrize("runner_takes_err", [True, False])
def test_a_removal_keeps_the_containers_errors_through_its_own_pipe(tmp_path, runner_takes_err):
    """The plugin's runner takes `err=`, so the library's DockerRuntime hands it a pipe for the container's standard
    error (never given back whole); a service runner (a test's) that does not take it has its errors written there
    once it answered. Either way the kept log holds them, after a line that says so. Undone (no `err=`), the library
    reads the plugin's runner as one that gives errors back whole."""
    from liminal_libs.machines.dockerruntime import DockerRuntime

    if not hasattr(DockerRuntime, "_takes"):
        pytest.skip("liminal-libs older than 1.116.4 streams no log: it asks no err=")

    w = World(tmp_path)
    if not runner_takes_err:
        fake = w.fake
        w.docker._service_runner = lambda argv, timeout, stdin=None, env=None, binary=False, out=None: fake(
            argv, timeout, stdin=stdin, env=env, binary=binary, out=out)
    assert DockerRuntime(["docker"], w.docker._service_command)._takes("err")
    w.grant()
    _, end = w.carry("install", spec(), target="wsl-ubuntu")
    assert end["ok"], end
    w.fake.logs[CONTROLLER] = ["2026-12-04T10:00:00Z started"]
    w.fake.err_logs[CONTROLLER] = ["2026-12-04T10:00:01Z a warning"]
    _, end = w.carry("remove")
    assert end["ok"], end
    (kept,) = (tmp_path / "logs" / "containers").glob(f"{CONTROLLER}.*.log")
    stream, sections = "output", {"output": [], "error": []}  # (the two pipes are read on threads of their own)
    for line in kept.read_text(encoding="utf-8").splitlines():
        if line.startswith(f"--- {CONTROLLER}: its standard "):
            stream = line.split()[-2]
        else:
            sections[stream].append(line)
    assert sections == {"output": ["2026-12-04T10:00:00Z started"], "error": ["2026-12-04T10:00:01Z a warning"]}


def test_the_plugins_own_runner_hands_err_to_service_run(monkeypatch):
    """0.5.6 (T37d; the T37c review's M2): with no stand-in runner, the plugin's service command hands `err` on to
    service_run (nothing run here: service_run is a stand-in). Undone, the errors come back whole."""
    import types

    import plugin_platform_docker as plugin

    seen = {}
    monkeypatch.setattr(plugin, "service_run", lambda argv, timeout, **kw: seen.update(kw) or (0, b"", ""))
    bare = types.SimpleNamespace(_service_runner=None, _runner=None)
    got = DockerPlugin._service_command(bare, ["docker", "logs", "c"], 5, binary=True, out="o", err="e")
    assert got == (0, b"", "") and seen["out"] == "o" and seen["err"] == "e"
