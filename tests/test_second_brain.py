"""The second brain: pages, who may read them, the tools of projects, normal chats and the routes."""
import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routes import second_brain_routes
from src.project_threads import brain as project_brain, models
from src.second_brain import chat, gather, tools
from src.second_brain.pages import ABOUT, CLAUDE, CLOUD, HOME, LOCAL, Brain, BrainError, reader_of
from tests.test_project_threads import call, repo, settle, setup  # noqa: F401

SOURCE = {"by": "thread", "from": "Unraid › GitLab start niet meer", "project": "p1", "chat": "c1"}


@pytest.fixture
def brain(tmp_path):
    return Brain(str(tmp_path / "brain"))


def add(brain, page="Unraid-server", part="GitLab", text="PUID op 99 zetten na een update.", **more):
    return brain.save_part(page, part, text, dict(SOURCE), **more)


def path(brain, title):
    return os.path.join(brain.folder, f"{title}.md")


# Pages

def test_a_page_is_a_plain_markdown_file(brain):
    add(brain, topic=HOME, summary="Thuisserver")
    text = open(path(brain, "Unraid-server"), encoding="utf-8").read()
    assert text.startswith('---\ntopic: "Home network"\nsummary: "Thuisserver"\nreaders: claude\n---\n# Unraid-server\n\n## GitLab\nPUID op 99')
    page = brain.get("unraid server")
    assert page.parts[0].source["from"] == SOURCE["from"] and not page.parts[0].by_user


def test_the_same_heading_replaces_and_others_stay(brain):
    add(brain)
    add(brain, part="Plex", text="Draait op poort 32400.")
    assert add(brain, text="PUID 99 en PGID 100.")["replaced"]
    assert [part.text for part in brain.get("Unraid-server").parts] == ["PUID 99 en PGID 100.", "Draait op poort 32400."]


def test_a_model_cannot_replace_what_the_user_wrote_or_changed(brain):
    add(brain)
    file = path(brain, "Unraid-server")
    text = open(file, encoding="utf-8").read()
    open(file, "w", encoding="utf-8").write(text.replace("op 99", "op 1000"))
    with pytest.raises(BrainError, match="user wrote"):
        add(brain)
    brain.create("Printer", text="## Nozzle\n0.4 mm")
    with pytest.raises(BrainError, match="user wrote"):
        add(brain, "Printer", "Nozzle", "0.6 mm")


@pytest.mark.parametrize("text", ["password: hunter22", "het wachtwoord is Geheim123", "ghp_" + "a1B2" * 9, "sleutel my-own-key-value"])
def test_passwords_and_keys_are_refused_for_everybody(brain, text):
    with pytest.raises(BrainError, match="Passwords and keys"):
        add(brain, text=text, known_secrets=("my-own-key-value",))
    if "own-key" not in text:
        with pytest.raises(BrainError, match="Passwords and keys"):
            brain.create("X", text=text)
    assert brain.pages() == []


def test_titles_stay_in_the_folder_and_near_titles_are_asked_about(brain):
    assert add(brain, "../../etc/passwd x")["page"] == "etc passwd x"
    add(brain, "Unraid server")
    with pytest.raises(BrainError, match="already"):
        add(brain, "Unraid")
    assert add(brain, "Unraid", new_page=True)["new_page"]


def test_links_follow_a_new_title(brain):
    add(brain, text="Zie [[GitLab in Docker|GitLab]] en `x`.")
    add(brain, "GitLab in Docker", "Back-up", "Elke nacht.")
    page = brain.get("GitLab in Docker")
    brain.edit(page.title, page.version, text="## Back-up\nElke nacht.", new_title="GitLab")
    server = brain.get("Unraid-server")
    assert "[[GitLab|GitLab]]" in server.parts[0].text and not server.parts[0].by_user
    assert [other.title for other in brain.linked(brain.get("GitLab"))] == ["Unraid-server"]
    assert not brain.get("GitLab").parts[0].by_user


def test_undo_history_and_delete(brain):
    first = add(brain)
    second = add(brain, text="Nieuw.")
    with pytest.raises(BrainError, match="changed after"):
        brain.undo("Unraid-server", first["before"], first["after"])
    brain.undo("Unraid-server", second["before"], second["after"])
    assert brain.get("Unraid-server").parts[0].text.startswith("PUID")
    brain.undo("Unraid-server", first["before"], first["after"])
    assert brain.pages() == [] and brain.deleted() == ["Unraid-server"]
    brain.restore("Unraid-server", brain.versions("Unraid-server")[0]["id"])
    assert len(brain.pages()) == 1


def test_an_edit_on_an_old_version_is_refused(brain):
    page = brain.create("A", text="een")
    brain.edit("A", page.version, text="twee")
    with pytest.raises(BrainError, match="changed while"):
        brain.edit("A", page.version, text="drie")


# Who may read

def test_claude_reads_private_pages_and_other_cloud_models_do_not(brain):
    add(brain, topic=HOME)
    add(brain, "Werkwijze", "Antwoorden", "Kort antwoorden over GitLab.", topic=ABOUT)
    add(brain, "Router", "Adres", "GitLab staat op 192.168.0.20.")
    add(brain, "GitLab API", "Limieten", "GitLab geeft 600 vragen per minuut.")
    for reader, found, hidden in ((LOCAL, 4, 0), (CLAUDE, 4, 0), (CLOUD, 1, 3)):
        pages, closed = brain.search("GitLab", reader)
        assert (len(pages), closed) == (found, hidden)
    brain.limit("Router", LOCAL)
    assert brain.search("GitLab", CLAUDE)[1] == 1
    with pytest.raises(BrainError, match="may not read"):
        tools.call(brain, tools.READ, {"page": "Router"}, {}, CLAUDE)
    with pytest.raises(BrainError, match="may not change"):
        add(brain, "Router", "Adres", "Iets anders.", reader=CLAUDE)
    assert "192.168" not in tools.call(brain, tools.SEARCH, {"query": "GitLab"}, {}, CLOUD)[0]
    brain.limit("Router", "all")
    assert brain.get("Router").open_to(CLOUD)
    add(brain, "Router", "Adres", "GitLab staat op 192.168.0.21.")
    assert brain.get("Router").open_to(CLOUD)


def test_an_unknown_word_or_an_old_version_does_not_open_a_page(brain):
    add(brain)
    file = path(brain, "Unraid-server")
    text = open(file, encoding="utf-8").read()
    open(file, "w", encoding="utf-8").write(text.replace("---\n#", "readers: locl\n---\n#"))
    assert not brain.get("Unraid-server").open_to(CLAUDE)
    add(brain, "Los", text="Eerst.")
    add(brain, "Los", text="Daarna.")
    brain.limit("Los", LOCAL)
    brain.restore("Los", brain.versions("Los")[-1]["id"])
    assert not brain.get("Los").open_to(CLAUDE)


def test_claude_only_counts_at_anthropic_itself():
    from src.claude_code.client import BASE_URL
    assert reader_of("http://192.168.0.5:8080/v1", True) == LOCAL
    assert reader_of("https://api.anthropic.com/v1", False) == reader_of(BASE_URL, False) == CLAUDE
    assert reader_of("https://openrouter.ai/api/v1", False) == reader_of("https://api.anthropic.com.evil.example", False) == CLOUD


# Finding

def test_search_and_recall(brain):
    add(brain, part="Opgelost: container stopt na een update", text="De map /config was van een andere gebruiker.", summary="Thuisserver met Docker")
    add(brain, "3D-printer", "PETG", "Werkt op 240 graden.")
    assert brain.search("containerlog update")[0][0][0].title == "Unraid-server"
    assert [page.title for page, _ in brain.recall("Plex container start niet meer sinds de update")[0]] == ["Unraid-server"]
    assert brain.recall("wat eten we vanavond")[0] == []


# The model that looks back

def test_gather_takes_the_array_and_skips_what_is_refused(brain):
    answer = "<think>[1]</think>Hier:\n```json\n" + json.dumps([
        {"page": "Unraid-server", "part": "GitLab", "text": "PUID 99.", "topic": HOME},
        {"page": "Router", "part": "Login", "text": "password: hunter22"}]) + "\n```"

    async def ask(messages):
        assert "Kapot sinds de update" in messages[-1]["content"]
        return answer

    saved = asyncio.run(gather.gather(brain, "User: Kapot sinds de update", dict(SOURCE), LOCAL, ask))
    assert [item["page"] for item in saved] == ["Unraid-server"]
    assert gather.items_in("nothing to keep") == gather.items_in("[]") == []


@pytest.mark.parametrize("text,asked", [("onthoud dit voor later", True), ("zet dit in mijn second brain", True), ("remember this", True),
                                        ("wat is een brein", False), ("waarom start GitLab niet", False)])
def test_asking_to_keep_something(text, asked):
    assert bool(gather.asked_to_save(text)) is asked


# Normal chats

def test_a_normal_chat_gets_pages_and_saves_when_asked(brain, monkeypatch):
    monkeypatch.setattr(chat, "brain_of", lambda owner: brain)
    monkeypatch.setattr(chat, "reader_for", lambda session, owner: CLOUD)
    monkeypatch.setattr(chat, "reader_at", lambda url: LOCAL)
    add(brain, topic=HOME)
    add(brain, "GitLab API", "Limieten", "GitLab geeft 600 vragen per minuut.")
    messages, used = chat.context_for(None, "me", "onthoud dit over GitLab")
    text = json.dumps(messages, ensure_ascii=False)
    assert used == [{"text": "GitLab API", "type": "brain"}]
    assert "600 vragen" in text and "right after your answer" in text
    assert "PUID" not in text
    assert "may not be read" in text
    assert not any(message["role"] == "system" for message in messages)

    seen = []

    async def model(url, name, messages, **more):
        seen.append(messages)
        return json.dumps([{"page": "Plex", "part": "Poort", "text": "Plex draait op 32400."}])

    monkeypatch.setattr("src.llm_core.llm_call_async", model)
    monkeypatch.setattr("src.utility_effort.effort_for_call", lambda *args: None)
    session = SimpleNamespace(endpoint_url="http://local", model="m", headers={}, name="Plex", history=[
        SimpleNamespace(role="user", content="onthoud: Plex draait op 32400", metadata={}),
        SimpleNamespace(role="assistant", content="Doe ik.", metadata={"web_sources": [{"url": "https://support.plex.tv/a"}]})])
    monkeypatch.setattr(chat, "_seen", {})
    saved = asyncio.run(chat.look(session, "s1", "me", asked=True))
    assert saved[0]["page"] == "Plex" and brain.get("Plex").parts[0].source["web"] == ["support.plex.tv"]
    assert brain.saved[-1]["chat"] is True
    assert asyncio.run(chat.look(session, "s1", "me", asked=True)) == [] and len(seen) == 1


def test_a_fallback_in_the_cloud_closes_private_pages(monkeypatch):
    places = {"http://local": LOCAL, "https://claude": CLAUDE, "https://other": CLOUD}
    monkeypatch.setattr(chat, "reader_at", places.__getitem__)
    session = SimpleNamespace(endpoint_url="http://local")
    for fallbacks, reader in (([], LOCAL), (["https://claude"], CLAUDE), (["https://claude", "https://other"], CLOUD), (["https://unknown"], CLOUD)):
        monkeypatch.setattr("src.foreground_model_routing.resolve_foreground_fallback_candidates", lambda owner: [(url, "m", {}) for url in fallbacks])
        assert chat.reader_for(session, "me") == reader


# Projects

@pytest.fixture
def project(setup, tmp_path, monkeypatch):  # noqa: F811
    runner, project, fake = setup
    monkeypatch.setattr(runner.brain, "_folder", str(tmp_path / "brains"))
    monkeypatch.setattr(project_brain, "QUIET_S", 0)
    return runner, project, fake


def test_a_thread_saves_and_a_later_chat_gets_the_hint(project):
    runner, project, fake = project
    fake.script["main"] = [
        [call("save_brain", page="Unraid-server", part="GitLab", text="PUID 99 na een update.", topic=HOME)], [{"delta": "Klaar."}],
        [call("search_brain", query="GitLab")], [{"delta": "PUID 99."}]]

    async def run():
        main = runner.store.main_chat(project["id"])
        for text in ("los het op", "GitLab start niet"):
            runner.send(main["id"], text)
            await settle(runner)
        return runner.store.list_messages(main["id"])

    messages = asyncio.run(run())
    saved = next(message for message in messages if message["meta"].get("brain_saved"))
    assert saved["meta"]["brain_saved"][0]["page"] == "Unraid-server"
    asked = [message for message in messages if message["role"] == "user"][-1]
    assert "Unraid-server" in asked["meta"]["brain_hint"] and asked["content"] == "GitLab start niet"
    assert "PUID 99 na een update." in json.dumps(fake.requests[-1][1], ensure_ascii=False)


def test_another_cloud_model_does_not_get_home_pages_in_a_project(project, monkeypatch):
    runner, project, _ = project
    brain = runner.brain.of(project)
    add(brain, topic=HOME)
    main = runner.store.main_chat(project["id"])
    for url, may in (("https://api.deepseek.com/v1", False), ("https://api.anthropic.com/v1", True)):
        monkeypatch.setattr(runner, "_target", lambda *args, url=url: models.ModelTarget(url, "m", {}, is_local=False))
        text, _ = runner.brain.call(project, main, "search_brain", {"query": "GitLab"})
        assert ("PUID" in text) is may


def test_a_thread_that_is_done_is_looked_through_once(project):
    runner, project, _ = project
    store = runner.store
    thread = store.create_thread(project["id"], "GitLab start niet")
    store.add_message(thread["id"], "user", "Zoek uit waarom GitLab niet start")
    store.add_message(thread["id"], "tool", "owner was wrong", {"name": "read_file", "ok": True, "call_id": "1"})
    asked = []

    async def answer(*args, **more):
        asked.append(args)
        return json.dumps([{"page": "Unraid-server", "part": "GitLab", "text": "PUID 99."}])

    runner.ask_once = answer

    async def run():
        for _ in range(2):
            runner.brain.done(store.get_chat(thread["id"]))
            await asyncio.gather(*runner.brain.looking.values())

    asyncio.run(run())
    reports = [message for message in store.list_messages(thread["id"]) if message["meta"].get("gathered")]
    assert len(asked) == len(reports) == 1 and reports[0]["meta"]["brain_saved"][0]["part"] == "GitLab"


# The screen

@pytest.fixture
def client(brain, monkeypatch):
    app = FastAPI()
    monkeypatch.setattr(second_brain_routes, "require_user", lambda request: request.headers.get("x-user", "me"))
    monkeypatch.setattr(second_brain_routes, "owner_is_admin_or_single_user", lambda owner: owner == "me")
    app.include_router(second_brain_routes.setup_second_brain_routes(lambda owner: brain))
    return TestClient(app)


def test_the_routes(client, brain):
    base = "/api/second-brain"
    now = client.get(f"{base}/news").json()["now"]
    add(brain, text="Zie [[Plex]] en [[Weg]].", topic=HOME)
    saved = client.get(f"{base}/news", params={"after": now}).json()["saved"]
    assert saved[0]["page"] == "Unraid-server" and not saved[0]["chat"]
    assert client.post(f"{base}/pages", json={"title": "Plex", "topic": "Home network", "text": "Hoi [[Unraid-server]]"}).status_code == 200
    page = client.get(f"{base}/page", params={"title": "Unraid-server"}).json()
    assert page["linked"] == ["Plex"] and page["titles"] == {"Plex": "Plex", "Weg": ""} and page["readers"] == "claude"
    assert "odysseus" not in page["text"]
    assert [item["title"] for item in client.get(f"{base}/pages", params={"find": "plex"}).json()["pages"]] == ["Plex", "Unraid-server"]
    changed = client.put(f"{base}/page", params={"title": "Plex"}, json={
        "title": "Plex", "topic": "Home network", "text": "Nieuw", "version": client.get(f"{base}/page", params={"title": "Plex"}).json()["version"]})
    assert changed.json()["parts"][0]["by_user"]
    assert client.put(f"{base}/limit", params={"title": "Plex"}, json={"readers": "all"}).json()["readers"] == "all"
    assert client.put(f"{base}/limit", params={"title": "Plex"}, json={"readers": "x"}).status_code == 400
    versions = client.get(f"{base}/history", params={"title": "Plex"}).json()["versions"]
    assert client.get(f"{base}/history", params={"title": "Plex", "version": versions[0]["id"]}).json()["parts"][0]["text"].startswith("Hoi")
    assert client.get(f"{base}/history", params={"title": "Plex", "version": "../../x"}).status_code == 400
    assert client.post(f"{base}/restore", json={"title": "Plex", "version": versions[0]["id"]}).json()["text"].startswith("Hoi")
    assert client.post(f"{base}/undo", json={"page": "Unraid-server", "before": "", "after": saved[0]["after"]}).status_code == 200
    assert client.delete(f"{base}/page", params={"title": "Plex"}).status_code == 200
    assert client.get(f"{base}/pages").json()["deleted"] == ["Plex", "Unraid-server"]
    assert client.get(f"{base}/pages", headers={"x-user": "guest"}).status_code == 403
