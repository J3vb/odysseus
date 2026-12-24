"""Talking with a project: hearing, answering, passing work on, news and the API."""
import asyncio
import io
import json
import threading
import time
import wave

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.project_threads import models
from src.project_threads.git_ops import Git
from src.project_threads.runner import Runner
from src.project_threads.store import Store as ThreadStore
from src.project_voice import talk as voice
from src.project_voice.laptop import Laptop, VoiceError
from src.project_voice.store import Store

QUIET = {"speaking": False, "heard": [], "quiet": 9.0}
SPEAKS = {"speaking": True, "heard": [], "quiet": 0.0}


def heard(text, quiet=0.2):
    return {"speaking": False, "heard": [text], "quiet": quiet}


def wav(seconds=1.0):
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(16_000)
        file.writeframes(b"\0\0" * int(16_000 * seconds))
    return out.getvalue()


def said(*parts):
    return [{"delta": part} for part in parts]


def call(name, **arguments):
    return [{"type": "tool_calls", "calls": [{"id": "c1", "name": name, "arguments": json.dumps(arguments)}]}]


class FakeStream:
    """Gives one list of events per call of the model. A gate holds the answer back."""

    def __init__(self):
        self.steps, self.requests, self.gate = [], [], None

    async def __call__(self, url, model, messages, **kwargs):
        self.requests.append((messages, kwargs))
        events = self.steps.pop(0)
        if self.gate:
            await self.gate.wait()
        for event in events:
            yield f"data: {json.dumps(event)}\n\n"
        yield "data: [DONE]\n\n"


class FakeLaptop:
    def __init__(self):
        self.found, self.spoken, self.sounds, self.fails = [], [], [], ""

    def state(self):
        return {"companion": True, "status": "running", "voices": ["nathalie"], "choices": ["nathalie", "rdh"],
                "port": 1, "progress": None, "error": "", "waiting": False}

    async def begin(self):
        if self.fails:
            raise VoiceError(self.fails)

    async def listen(self, sound):
        if self.fails:
            raise VoiceError(self.fails)
        self.sounds.append(sound)
        return self.found.pop(0) if self.found else QUIET

    async def speak(self, text, chosen):
        self.spoken.append(text)
        return wav()

    def ask(self, action, **content):
        self.asked = (action, content)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(voice, "LOOK_SECONDS", 0.01)
    monkeypatch.setattr(models, "resolve", lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}))
    # The dashboard looks for a local model; without this it reads the database that other tests share.
    monkeypatch.setattr(models, "list_models", lambda owner: [])
    store = ThreadStore(str(tmp_path / "threads"))
    runner = Runner(store, Git(store.folder), stream=FakeStream(), context_window=lambda target: 32_000)
    project = store.create_project("me", "Shop", str(tmp_path / "repo"), "main")

    class World:
        pass

    world = World()
    world.runner, world.project, world.now = runner, project, 100.0
    world.main = store.main_chat(project["id"])["id"]
    world.sent = []

    def send(chat_id, text, meta=None):
        if store.get_chat(chat_id)["status"] == "running":
            raise voice.Busy("busy")
        world.sent.append((text, meta))
        store.update_chat(chat_id, status="running")

    monkeypatch.setattr(runner, "send", send)
    world.store, world.laptop, world.stream = Store(str(tmp_path / "voice")), FakeLaptop(), FakeStream()
    world.talk = lambda **options: voice.Conversation(
        options.pop("project", project), runner, world.store, world.laptop, "nathalie", "normal", options.pop("news", True),
        stream=world.stream, clock=lambda: world.now)
    return world


async def hear(talk, world, *found):
    for item in found:
        world.laptop.found.append(item)
        await talk.hear(b"\0\0")


async def answered(talk):
    while talk._answering:
        await asyncio.wait({talk._answering}, timeout=5)
        await asyncio.sleep(0)


def seen(talk, kind):
    events = []
    while not talk.events.empty():
        events.append(talk.events.get_nowait())
    return [event for event in events if event["type"] == kind]


def content(messages):
    return [message["content"] for message in messages if message["role"] != "system"]


def test_an_answer_is_spoken_sentence_by_sentence(world):
    async def run():
        world.stream.steps = [said("Goed. ", "Er loopt **niets", "** nu.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Hoe gaat het?"))
        assert not talk._answering, "the user may go on after a short pause"
        await hear(talk, world, QUIET)
        await answered(talk)
        assert world.laptop.spoken == ["Goed.", "Er loopt niets nu."]
        assert [event["text"] for event in seen(talk, "sound")] == world.laptop.spoken
        messages, options = world.stream.requests[0]
        assert content(messages) == ["Hoe gaat het?"]
        assert options["thinking_mode"] == "off"
        assert [turn["content"] for turn in world.store.recent(world.project["id"], 9)] == \
            ["Hoe gaat het?", "Goed. Er loopt niets nu."]
        await talk.shutdown()
    asyncio.run(run())


def test_two_pieces_of_speech_are_one_question(world):
    async def run():
        world.stream.steps = [said("Ja.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Kan je"), SPEAKS, heard("de knop groen maken?"), QUIET)
        await answered(talk)
        assert content(world.stream.requests[0][0]) == ["Kan je de knop groen maken?"]
        await talk.shutdown()
    asyncio.run(run())


def test_work_goes_to_the_main_chat_and_comes_back_as_news(world):
    async def run():
        world.stream.steps = [call("tell_main_chat", message="Maak de knop groen"), said("Ik geef het door."),
                              said("De knop is groen.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Maak de knop groen"), QUIET)
        await answered(talk)
        assert world.sent == [("Maak de knop groen", {"spoken": True})]
        assert world.laptop.spoken == ["Ik geef het door."]
        await asyncio.sleep(0.05)
        assert len(world.stream.requests) == 2, "there is no news while the main chat works"
        world.now += 5
        world.runner.store.add_message(world.main, "assistant", "Klaar, de knop is groen.")
        world.runner.store.update_chat(world.main, status="done")
        await asyncio.sleep(0.05)
        await answered(talk)
        assert "[News] The main chat answered: Klaar, de knop is groen." in content(world.stream.requests[2][0])[-1]
        assert world.laptop.spoken[-1] == "De knop is groen."
        await talk.shutdown()
    asyncio.run(run())


def test_no_extra_round_when_it_already_said_that_it_passes_it_on(world):
    async def run():
        world.stream.steps = [said("Ik geef het door.") + call("tell_main_chat", message="Iets")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Doe iets"), QUIET)
        await answered(talk)
        assert len(world.stream.requests) == 1 and world.sent
        await talk.shutdown()
    asyncio.run(run())


def test_work_waits_for_a_busy_main_chat_also_after_the_end(world):
    async def run():
        world.runner.store.update_chat(world.main, status="running")
        world.stream.steps = [call("tell_main_chat", message="Later"), said("Ik geef het door.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Later"), QUIET)
        await answered(talk)
        assert not world.sent
        assert "busy" in world.stream.requests[1][0][-1]["content"]
        await talk.end()
        world.runner.store.update_chat(world.main, status="done")
        await asyncio.wait_for(talk._watcher, 2)
        assert world.sent == [("Later", {"spoken": True})]
    asyncio.run(run())


def test_talking_through_an_answer_makes_it_quiet(world):
    async def run():
        world.stream.steps = [said("Een lang verhaal."), said("Oke.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Vertel"), QUIET)
        await answered(talk)
        seen(talk, "sound")
        await hear(talk, world, SPEAKS)
        assert seen(talk, "hush")
        await hear(talk, world, heard("Stop maar"), QUIET)
        await answered(talk)
        assert content(world.stream.requests[1][0]) == ["Vertel", "Een lang verhaal.", "Stop maar"]
        await talk.shutdown()
    asyncio.run(run())


@pytest.mark.parametrize("more", [[SPEAKS, heard("en rood")], [heard("en rood")]])
def test_going_on_before_the_answer_keeps_the_first_part(world, more):
    async def run():
        world.stream.gate = asyncio.Event()
        world.stream.steps = [said("Fout."), said("Goed.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Maak hem groen"), QUIET)
        await asyncio.sleep(0.02)
        await hear(talk, world, *more, QUIET)
        world.stream.gate.set()
        await answered(talk)
        assert content(world.stream.requests[-1][0]) == ["Maak hem groen en rood"]
        assert world.laptop.spoken == ["Goed."]
        await talk.shutdown()
    asyncio.run(run())


def test_a_noise_does_not_lose_the_question(world):
    async def run():
        world.stream.gate = asyncio.Event()
        world.stream.steps = [said("Fout."), said("Goed.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Hoe laat is het?"), QUIET)
        await asyncio.sleep(0.02)
        await hear(talk, world, SPEAKS, QUIET)
        world.stream.gate.set()
        await answered(talk)
        assert content(world.stream.requests[-1][0]) == ["Hoe laat is het?"]
        assert world.laptop.spoken == ["Goed."]
        await talk.shutdown()
    asyncio.run(run())


@pytest.mark.parametrize("news,pull,told", [(True, "", 1), (False, "", 0), (True, "testing", 0), (True, "green", 1)])
def test_a_finished_thread_is_told_when_it_needs_the_user(world, news, pull, told):
    async def run():
        threads = world.runner.store
        thread = threads.create_thread(world.project["id"], "Knop")
        threads.update_chat(thread["id"], status="running")
        world.stream.steps = [said("De knop is klaar.")]
        talk = world.talk(news=news)
        threads.update_chat(thread["id"], status="done", pr_state=pull)
        await asyncio.sleep(0.05)
        await answered(talk)
        assert len(world.stream.requests) == told
        await talk.shutdown()
    asyncio.run(run())


def ask(world, chat_id):
    threads = world.runner.store
    threads.add_message(chat_id, "assistant", "", {"ask": {"question": "Welke kleur?", "options": [
        {"label": "Groen", "detail": "", "recommended": True}, {"label": "Rood", "detail": "", "recommended": False}]}})
    threads.update_chat(chat_id, status="asking")


def test_a_question_of_a_thread_is_read_out_and_answered(world):
    async def run():
        thread = world.runner.store.create_thread(world.project["id"], "Knop")
        world.stream.steps = [said("Welke kleur wil je?"), call("answer_thread", title="knop", answer="Groen"), said("Oke.")]
        talk = world.talk()
        ask(world, thread["id"])
        await asyncio.sleep(0.05)
        await answered(talk)
        told = content(world.stream.requests[0][0])[-1]
        assert told == '[News] Thread "Knop" asks the user: Welke kleur? Choices: Groen / Rood'
        world.now += 5
        await hear(talk, world, SPEAKS, heard("Groen"), QUIET)
        await answered(talk)
        (text, meta), = world.sent
        assert text == "Groen" and meta["answer_to"] and meta["spoken"]
        assert talk._answer_thread("Knop", "Rood").startswith("Error")
        await talk.shutdown()
    asyncio.run(run())


def test_voice_knows_the_memory_of_the_project(world):
    async def run():
        world.runner.store.add_note(world.project["id"], "Screen texts are in English.", "you")
        world.stream.steps = [said("In het Engels.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("In welke taal is het scherm?"), QUIET)
        await answered(talk)
        assert "Screen texts are in English." in world.stream.requests[0][0][0]["content"]
        await talk.shutdown()
    asyncio.run(run())


def test_on_the_dashboard_it_is_the_voice_above_all_projects(world):
    async def run():
        ask(world, world.main)
        world.stream.steps = [said("Er is een vraag.")]
        talk = world.talk(project=world.runner.dashboard.open("me"))
        await hear(talk, world, SPEAKS, heard("Wat is er?"), QUIET)
        await answered(talk)
        prompt = world.stream.requests[0][0][0]["content"]
        assert "the main agent above all projects" in prompt and "its main chat asks the user something" in prompt
        assert "There are no threads yet" not in prompt
        await talk.shutdown()
    asyncio.run(run())


def test_a_command_is_only_allowed_on_the_screen(world):
    async def run():
        thread = world.runner.store.create_thread(world.project["id"], "Knop")
        world.stream.steps = [said("Kijk even op je scherm.")]
        talk = world.talk()
        world.runner.store.update_chat(thread["id"], status="waiting")
        await asyncio.sleep(0.05)
        await answered(talk)
        assert "allow or refuse it there" in content(world.stream.requests[0][0])[-1]
        assert talk._answer_thread("Knop", "Ja").startswith("Error")
        assert not world.sent
        await talk.shutdown()
    asyncio.run(run())


def test_a_question_of_the_main_chat_is_read_out(world):
    async def run():
        world.stream.steps = [call("tell_main_chat", message="Knop"), said("Ik geef het door."), said("Welke kleur?")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Knop"), QUIET)
        await answered(talk)
        world.now += 5
        ask(world, world.main)
        await asyncio.sleep(0.05)
        await answered(talk)
        assert content(world.stream.requests[-1][0])[-1] == \
            "[News] The main chat asks the user: Welke kleur? Choices: Groen / Rood"
        await talk.shutdown()
    asyncio.run(run())


def test_problems_are_shown_and_the_talk_goes_on(world):
    async def run():
        world.stream.steps = [[{"error": "no memory"}], said("Hallo.")]
        talk = world.talk()
        await hear(talk, world, SPEAKS, heard("Hallo"), QUIET)
        await answered(talk)
        assert seen(talk, "problem")[0]["text"] == "no memory"
        await hear(talk, world, SPEAKS, heard("Hallo"), QUIET)
        await answered(talk)
        assert world.laptop.spoken == ["Hallo."]
        await talk.shutdown()
    asyncio.run(run())


def test_a_sentence_that_was_not_understood_is_told(world):
    async def run():
        talk = world.talk()
        await hear(talk, world, SPEAKS, {**QUIET, "missed": True})
        assert "again" in seen(talk, "problem")[0]["text"]
        assert not world.stream.requests
        await talk.shutdown()
    asyncio.run(run())


def test_a_closed_page_or_a_deleted_project_ends_the_talk(world):
    async def run():
        talk = world.talk()
        world.now += voice.GONE_SECONDS + 1
        await asyncio.wait_for(talk._watcher, 2)
        assert talk.ended and seen(talk, "end")
        talk = world.talk()
        world.runner.store.delete_project(world.project["id"])
        await asyncio.wait_for(talk._watcher, 2)
        assert talk.ended and seen(talk, "end")
    asyncio.run(run())


def test_settings_also_change_a_talk_that_goes_on(world):
    async def run():
        world.stream.steps = [said("Ja.")]
        talk = world.talk()
        talk.change("rdh", "quick", False)
        await hear(talk, world, SPEAKS, heard("Dag", quiet=0.8))
        await answered(talk)
        assert world.laptop.spoken == ["Ja."]
        await talk.shutdown()
    asyncio.run(run())


def test_what_is_read_out_loud():
    assert voice.speakable("# Kop\n- **Klaar**, zie [de knop](http://x/y) `a_b`") == "Kop Klaar, zie de knop ab"
    assert voice.speakable("Kijk:\n```py\nx = 1\n```\nklaar") == "Kijk: klaar"
    assert voice.cut_sentences("Versie 2.5 is er. Nog i") == (["Versie 2.5 is er."], " Nog i")


def test_the_store_forgets_deleted_projects(tmp_path):
    store = Store(str(tmp_path))
    for project in ("a", "b"):
        store.add(store.start(project, 3), "user", f"hallo {project}")
    store.start("a", 5)
    assert [(item["after_message"], item["turns"]) for item in store.list("a")] == \
        [(3, [{"role": "user", "content": "hallo a"}])]
    store.forget_deleted(lambda project: project == "b")
    assert not store.list("a") and store.list("b")


def test_the_laptop_gets_the_key_and_its_errors_are_told(tmp_path):
    (tmp_path / "key").write_text("secret\n")
    asked = []

    def answer(request):
        asked.append((str(request.url), request.headers["authorization"]))
        return httpx.Response(200, json=QUIET) if request.url.path == "/listen" else \
            httpx.Response(500, json={"error": "no voice"})

    state = {"available": True, "stale": False, "status": "running", "port": 5}
    laptop = Laptop(tmp_path, lambda: state, "laptop", httpx.MockTransport(answer))
    assert asyncio.run(laptop.listen(b"\0\0")) == QUIET
    assert asked == [("http://laptop:5/listen", "Bearer secret")]
    with pytest.raises(VoiceError, match="no voice"):
        asyncio.run(laptop.speak("a", "b"))
    laptop.ask("start")
    assert json.loads(next(tmp_path.glob("requests/*.json")).read_text()) == {"action": "start"}
    state["stale"] = True
    with pytest.raises(VoiceError, match="not running"):
        laptop.ask("start")


@pytest.fixture
def api(world, tmp_path, monkeypatch):
    import routes.project_voice_routes as routes
    who = {"name": "me", "admin": True}
    monkeypatch.setattr(routes, "require_user", lambda request: who["name"])
    monkeypatch.setattr(routes, "owner_is_admin_or_single_user", lambda owner: who["admin"])
    app = FastAPI()
    router = routes.setup_project_voice_routes(lambda: world.runner, str(tmp_path / "data"), world.laptop,
                                               stream=world.stream)
    app.include_router(router)
    app.router.add_event_handler("shutdown", router.stop_talking)
    with TestClient(app) as client:
        yield client, who


def test_a_talk_through_the_api(world, api):
    client, who = api
    project = f"/api/project-voice/projects/{world.project['id']}"
    world.stream.steps = [said("Hallo.")]
    talk = f"/api/project-voice/talks/{client.post(project).json()['id']}"
    world.laptop.found = [SPEAKS, heard("Dag"), QUIET]
    for _ in range(3):
        assert client.post(f"{talk}/sound", content=b"\0\0").status_code == 200
    until = time.monotonic() + 5
    while not client.get(project).json()["conversations"] and time.monotonic() < until:
        time.sleep(0.01)
    assert client.delete(talk).status_code == 200
    assert client.post(f"{talk}/sound", content=b"\0\0").status_code == 404
    turns = client.get(project).json()["conversations"][0]["turns"]
    assert [turn["content"] for turn in turns] == ["Dag", "Hallo."]


def test_speech_is_written_down_for_a_field(world, api):
    client, who = api
    writing = f"/api/project-voice/writing/{client.post('/api/project-voice/writing').json()['id']}/sound"
    world.laptop.found = [SPEAKS, heard("Neem Kraken,"), heard("en Coinbase als reserve.")]
    assert client.post(writing, content=b"\0\0").json() == {"text": "", "missed": False}
    assert client.post(writing, content=b"\0\0").json()["text"] == "Neem Kraken,"
    who["name"] = "somebody else"
    assert client.post(writing, content=b"\0\0").status_code == 404
    who["name"] = "me"
    # The laptop gives the last words after a silence, which the page does not have to send.
    assert client.post(f"{writing}?last=true", content=b"\1\0").json()["text"] == "en Coinbase als reserve."
    assert world.laptop.sounds[-1][:2] == b"\1\0" and len(world.laptop.sounds[-1]) > 32_000
    assert client.post(writing, content=b"\0\0").status_code == 404
    assert world.stream.requests == []


def test_writing_down_and_a_talk_do_not_hear_at_the_same_time(world, api):
    client, _ = api
    writing = f"/api/project-voice/writing/{client.post('/api/project-voice/writing').json()['id']}/sound"
    talk = client.post(f"/api/project-voice/projects/{world.project['id']}").json()["id"]
    assert client.post(writing, content=b"\0\0").status_code == 404
    assert client.post("/api/project-voice/writing").status_code == 409
    client.delete(f"/api/project-voice/talks/{talk}")
    assert client.post("/api/project-voice/writing").status_code == 200


def test_events_come_as_a_stream_until_the_end(world, api):
    client, _ = api
    project = f"/api/project-voice/projects/{world.project['id']}"
    talk = f"/api/project-voice/talks/{client.post(project).json()['id']}"
    world.laptop.found = [SPEAKS]
    client.post(f"{talk}/sound", content=b"\0\0")
    # The talk has to end while the page listens.
    ending = threading.Timer(0.5, world.runner.store.delete_project, [world.project["id"]])
    ending.start()
    answer = client.get(f"{talk}/events")
    ending.join()
    events = [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]
    assert [event["type"] for event in events] == ["state", "end"]


def test_the_api_is_closed_for_others(world, api):
    client, who = api
    project = f"/api/project-voice/projects/{world.project['id']}"
    talk = f"/api/project-voice/talks/{client.post(project).json()['id']}"
    who["name"] = "other"
    assert client.get(project).status_code == client.post(project).status_code == 404
    assert client.post(f"{talk}/sound", content=b"").status_code == client.delete(talk).status_code == 404
    assert client.get(f"{talk}/events").status_code == 404
    who["admin"] = False
    for method, path in (("get", ""), ("post", ""), ("patch", "/settings")):
        body = {} if method == "get" else {"json": {"action": "stop"}}
        assert getattr(client, method)(f"/api/project-voice{path}", **body).status_code == 403
    assert client.get("/api/project-voice", headers={"X-Odysseus-Internal-Token": "x"}).status_code == 403


def test_settings_requests_and_a_laptop_that_fails(world, api):
    client, _ = api
    base = "/api/project-voice"
    assert client.get(base).json()["settings"] == {"voice": "", "pause": "normal", "news": True}
    assert client.patch(f"{base}/settings", json={"pause": "long", "news": False}).json()["settings"] == \
        {"voice": "", "pause": "long", "news": False}
    assert client.patch(f"{base}/settings", json={"pause": "never"}).status_code == 422
    assert client.patch(f"{base}/settings", json={"voice": "other"}).status_code == 422
    assert client.post(base, json={"action": "install", "voice": "other"}).status_code == 422
    assert client.post(base, json={"action": "install", "voice": "rdh"}).json()["settings"]["voice"] == "rdh"
    assert world.laptop.asked == ("install", {"voice": "rdh"})
    project = f"{base}/projects/{world.project['id']}"
    talk = client.post(project).json()["id"]
    assert client.patch(f"{base}/settings", json={"voice": "nathalie", "pause": "quick"}).status_code == 200
    assert client.post(f"{base}/voices/nathalie").content[:4] == b"RIFF"
    assert client.post(f"{base}/voices/other").status_code == 404
    assert client.post(f"{base}/talks/{talk}/sound", content=b"\0" * (16_000 * 61)).status_code == 413
    world.laptop.fails = "it stopped"
    assert client.post(f"{base}/talks/{talk}/sound", content=b"\0\0").status_code == 502
    assert client.post(f"{base}/talks/{talk}/sound", content=b"\0\0").status_code == 404
    assert client.post(project).status_code == 502
