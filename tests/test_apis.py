"""What the plugin attaches to (plugin API 2.2; the user, 2026-11-11: "each plugin should reflect the the API its attached
to, and present links that provide documentation"): its cards are sound; they name every call the plugin makes (each
command its engines are given, each address the registries are asked, both read from the stand-ins as the plugin sends
them) and claim none it does not make; its facts ask nothing; and, with LIMINAL_VENDOR_PAGES=1 alone, every address on
them answers (the only test here that reaches the network)."""
from __future__ import annotations

import inspect
import os
import re
import urllib.parse

import pytest

import plugin_platform_docker as dk
from liminal_libs import docker as library_docker
from liminal_libs.machines.dockerruntime import DockerRuntime
from liminal_libs.sources import apis as A
from liminal_libs.sources.conformance import problems
from plugin_platform_docker import apis as cards
from test_search import HUB_SEARCH, TAGS, hub, iso, page_plugin

# the docker command's management groups (its reference's index): their commands are two words (docker volume ls)
GROUPS = {"builder", "buildx", "checkpoint", "compose", "config", "container", "context", "debug", "desktop", "dhi", "image",
          "manifest", "mcp", "model", "network", "node", "offload", "pass", "plugin", "scout", "secret", "service", "stack",
          "swarm", "system", "trust", "volume"}
MANY = {cards.OCI: {"name"}, cards.QUAY: {"repository"}}  # a placeholder that holds a slash (library/nginx, owner/name)


def verb(words) -> str:
    """A docker command by its command words: ps, volume ls, rmi."""
    words = list(words)
    return " ".join(words[:2]) if words[0] in GROUPS and len(words) > 1 else words[0]


def card(name: str) -> A.Api:
    return next(a for a in dk.MACHINE.apis if a.name == name)


def pattern(api: A.Api, call: A.Call) -> tuple[str, re.Pattern]:
    method, _, path = call.name.partition(" ")
    many = MANY.get(api.name, set())
    rx = re.sub(r"\\\{([^}]*)\\\}", lambda m: ".+" if m.group(1) in many else "[^/]+", re.escape(path.split("?", 1)[0]))
    return method, re.compile(rx + r"\Z")


def named(api: A.Api, method: str, url: str) -> A.Call | None:
    """The card's call that a request is (a token from a realm: by its scope)."""
    parts = urllib.parse.urlsplit(url)
    if api.name == cards.OCI and "scope=repository" in urllib.parse.unquote(parts.query):
        return next(c for c in api.calls if c.name.startswith("GET {realm}"))
    base = urllib.parse.urlsplit(api.base).path if api.base.startswith("https://") else ""
    path = parts.path[len(base):] if base and parts.path.startswith(base) else parts.path
    for c in api.calls:
        m, rx = pattern(api, c)
        if m == method and rx.match(path):
            return c
    return None


def flows():
    """The plugin doing everything it does, against stand-ins: the engines read, an image searched (Docker Hub's website
    search on too) and described from each registry, a container stopped, started, restarted, removed, its log read, an
    image pulled and removed. Every docker command and every request, as sent."""
    p, engine, reg = page_plugin(website="on")
    p.status()
    # a repository whose newest tags do not hold latest: the tag is asked by its name (test_search's postgres)
    TAGS["library/postgres"] = {"count": 1400, "results": [{"name": f"13.{n}-alpine3.22", "last_updated": iso(1), "images": []}
                                                          for n in range(10)]}
    HUB_SEARCH["postgres"] = [hub("postgres", "The PostgreSQL object-relational database system", 14000, official=True)]
    try:
        p.search("postgres")
    finally:
        del TAGS["library/postgres"], HUB_SEARCH["postgres"]
    p.search("postfix mail server with anti-spam")  # the results the details below are of
    for image in ("mailserver/docker-mailserver", "quay.io/panubo/postfix", "registry.opensuse.org/opensuse/postfix",
                  "lscr.io/linuxserver/swag"):
        p.details(image)
    p.container("wsl-ubuntu", "web", "stop")
    p.container("wsl-ubuntu", "web", "start")
    p.container("wsl-ubuntu", "web", "restart")
    p.logs("wsl-ubuntu", "web", 20)
    p.remove_container("wsl-ubuntu", "web", True)
    p.pull("wsl-ubuntu", "nginx:1.27")
    p.remove_image("wsl-ubuntu", "nginx:1.27", True)
    return p, engine, reg


def test_its_cards_are_sound_and_written_for_plugin_api_2_2():
    p = dk.MACHINE
    assert p.api == "2.2" and problems(p) == [] and A.problems(p.apis) == []
    assert [a.name for a in p.apis] == [cards.CLI, cards.HUB, cards.QUAY, cards.ARTIFACTHUB, cards.OCI]
    for a in p.apis:
        assert a.verified == "2026-11-11" and a.docs.startswith("https://") and a.used and a.covered
        assert all(c.area in {x.name for x in a.areas} for c in a.calls), a.name  # every call in one of its parts
        assert len(a.areas) > len(a.covered) and len(a.calls) > len(a.used)  # more of the API than the plugin uses
    assert p.interface()["apis"] == [a.name for a in p.apis]


def test_the_cards_name_every_call_the_plugin_makes_and_no_other(tmp_path):
    p, engine, reg = flows()
    made = {verb(a) for a in engine.asked}
    # 0.5.2: this machine's own docker command is asked where it points before its engine `local` is asked anything
    from test_plugin import FakeEngine, local_plugin

    local = FakeEngine()
    local_plugin(local)[0].status()
    assert local.asked[0] == ["context", "inspect", "--format", "{{json .}}"]
    made |= {verb(a) for a in local.asked}
    # 0.4.0: every command a service's plans run (the library's FakeDocker records them as the plugin sends them)
    from test_services import service_flow

    for c in service_flow(tmp_path).calls:
        words = c["argv"][c["argv"].index("docker") + 1:]
        made.add(verb([w for w in words if w not in ("-a",)] if words[:1] == ["cp"] else words))
    # `docker context ls` is the library's (docker.instances, on this machine's docker alone: none on a test's PATH)
    assert '"context", "ls"' in inspect.getsource(library_docker.instances)
    made.add("context ls")
    cli = card(cards.CLI)
    claimed = {verb(c.name.split()[1:]) for c in cli.used}
    assert made == claimed, (made ^ claimed)
    assert all(c.name.split()[0] == "docker" for c in cli.calls)
    asked: dict[str, set[str]] = {}
    for method, url, _ in reg.asked:
        host = urllib.parse.urlsplit(url).hostname
        api = card(cards.HOSTS.get(host, cards.OCI))
        c = named(api, method, url)
        assert c is not None and c.used, f"{method} {url}: not on the {api.name} card as a call it makes"
        asked.setdefault(api.name, set()).add(c.name)
    for name in (cards.HUB, cards.QUAY, cards.ARTIFACTHUB, cards.OCI):
        assert asked.get(name) == {c.name for c in card(name).used}, name  # each call it says it makes, made
    hosts = {urllib.parse.urlsplit(u).hostname for _, u, _ in reg.asked}
    assert {"hub.docker.com", "quay.io", "artifacthub.io", "auth.docker.io", "registry-1.docker.io", "ghcr.io"} <= hosts


def test_the_card_names_every_tool_a_throwaway_container_runs(tmp_path):
    """liminal-libs 1.111.0 (the user's answers of 2026-11-27: a restore with no room for both copies "refused, nothing
    changed"; "Restore first, swap after"): a rollback's restore reads the room beside the volume with its image's df and
    reads the backup back into a folder of its own (mkdir, tar) before moving it into place (find, rmdir): each tool a
    throwaway container of a service's plans runs is named on the card's call."""
    from test_services import service_flow

    used = {c["argv"][c["argv"].index("--entrypoint") + 1] for c in service_flow(tmp_path).calls
            if "--entrypoint" in c["argv"] and "run" in c["argv"]}
    call = next(c for c in card(cards.CLI).used if c.name.startswith("docker run --rm --network none --entrypoint "))
    named = set(call.name.split("--entrypoint ", 1)[1].split()[0].split("|"))
    assert {"tar", "find"} <= used and used <= named, used - named


def test_the_card_names_each_name_a_kept_container_takes(tmp_path):
    """liminal-libs 1.111.0 (the user, 2026-11-27: the update guard "On the container itself"): an update keeps the
    current container as …-before until its new one has answered, then names it …-previous: each name a service's
    plans give a container to keep it by is said on the card's rename."""
    from test_services import service_flow

    kept = {c["argv"][-1].rsplit("-", 1)[-1] for c in service_flow(tmp_path).calls if "rename" in c["argv"]
            and c["argv"][-1].endswith(("-before", "-previous"))}
    call = next(c for c in card(cards.CLI).used if c.name.startswith("docker rename "))
    assert "previous" in kept and all(f"...-{k}" in call.used for k in kept), kept


def test_the_card_says_inspect_reads_back_the_backup_a_container_names(tmp_path):
    """liminal-libs 1.111.0 (the user, 2026-11-30: "Label with its backup"): a container an update made is handed the
    backup that update made as a label (liminal.backup), and docker inspect reads it back for a Roll back…: where the
    service flow hands it over, the card's inspect says so."""
    from test_services import service_flow

    handed = any("liminal.backup=" in " ".join(c["argv"]) for c in service_flow(tmp_path).calls
                 if "create" in c["argv"])
    call = next(c for c in card(cards.CLI).used if c.name.startswith("docker inspect "))
    assert not handed or "the backup the update that made a container made" in call.used


def test_the_card_says_the_older_previous_is_removed_only_once_the_new_container_has_answered():
    """liminal-libs 1.111.1 (the user, 2026-11-30: "Keep it until answered"): an update keeps the older ...-previous
    until its new container has answered, and removes it only then: said where the card names the rename."""
    call = next(c for c in card(cards.CLI).used if c.name.startswith("docker rename "))
    assert "the older ...-previous removed only then" in call.used and "1.111.1" in call.used


def _whole_logs(argv) -> bool:
    """A `docker logs` that reads all of a container's log (no --tail), stamped."""
    words = argv[argv.index("docker") + 1:]
    return words[:1] == ["logs"] and "--timestamps" in words and "--tail" not in words


@pytest.mark.skipif(not hasattr(DockerRuntime, "full_logs"),
                    reason="liminal-libs before 1.115.1 keeps no container's log")
def test_the_card_names_the_whole_log_kept_before_a_container_is_removed(tmp_path):
    """0.5.5 (liminal-libs 1.115.1, T47 review M4; the user: "Keep all logs until an agent analyzes them"): a service's
    container's whole log is read (docker logs --timestamps, no --tail) before the container is removed: the card names
    that read on its own, with what it is for, and the read is made where the service flow removes a container."""
    from test_services import service_flow

    calls = [c["argv"] for c in service_flow(tmp_path).calls]
    whole = [i for i, a in enumerate(calls) if _whole_logs(a)]
    assert whole, "the service flow read no container's whole log"
    removed = [i for i, a in enumerate(calls) if a[a.index("docker") + 1:][:1] == ["rm"]]
    assert any(w < r and calls[w][-1] == calls[r][-1] for w in whole for r in removed)  # read first, of that container
    call = next((c for c in card(cards.CLI).used if c.name == "docker logs --timestamps NAME"), None)
    assert call is not None and not call.writes, "the card does not name the whole log's read"
    assert "before the container is removed" in call.used and "1.115.1" in call.used


def test_the_changes_are_marked_as_writes_and_none_costs():
    cli = card(cards.CLI)
    writes = {verb(c.name.split()[1:]) for c in cli.used if c.writes}
    assert writes == {"start", "stop", "restart", "rm", "pull", "rmi",  # and since 0.4.0 a service's, in its plans alone
                      "create", "cp", "rename", "run", "exec", "volume create", "volume rm", "network create",
                      "network rm", "build"}  # 0.5.0: an image built here, in its plan's work alone
    assert not any(c.costs for a in dk.MACHINE.apis for c in a.calls)
    assert not any(c.writes for a in dk.MACHINE.apis if a.name != cards.CLI for c in a.used)  # the registries: read only


def test_its_facts_say_what_it_learned_and_ask_nothing():
    assert dk.DockerPlugin().api_facts() == {}  # nothing read yet, nothing asked
    p, engine, reg = flows()
    p.status()  # the platform's page reads again after a change
    before = (len(engine.asked), len(reg.asked))
    facts = A.facts_of(p)
    assert (len(engine.asked), len(reg.asked)) == before  # asked nothing to answer
    assert set(facts) == {cards.CLI, cards.HUB, cards.QUAY, cards.ARTIFACTHUB, cards.OCI}
    assert facts[cards.CLI]["Engine"].startswith("wsl-ubuntu ") and facts[cards.CLI]["Engines"] == "1 answering of 1"
    assert facts[cards.HUB]["Anonymous pulls left"].startswith("97 of 100 per 1 h from this network")
    assert facts[cards.QUAY]["Requests to quay.io"].endswith(" made")
    assert {k for k in facts[cards.OCI]} >= {"Requests to auth.docker.io", "Requests to ghcr.io"}


@pytest.mark.skipif(os.environ.get("LIMINAL_VENDOR_PAGES") != "1", reason="reaches the makers' pages: LIMINAL_VENDOR_PAGES=1")
def test_every_address_on_its_cards_answers(monkeypatch):
    monkeypatch.undo()  # this test alone reaches the network (conftest refuses it to every other)
    assert A.dead_links(dk.MACHINE.apis) == []
