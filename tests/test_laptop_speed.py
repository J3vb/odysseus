"""The speed test of a model on the laptop, against a llama.cpp that is played here."""

import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI

from core.middleware import INTERNAL_TOOL_HEADER, require_admin
from routes.laptop_speed_routes import setup_laptop_speed_routes
from src import laptop_speed, llm_core
from src.laptop_speed import Conditions, SpeedError, SpeedTest, plan_of, speeds_of, text_of

ADDRESS = "http://host.docker.internal:18460/v1"
MODEL = {"id": "Qwen4-35B-A3B-UD-Q8_K_XL", "quant": "UD-Q8_K_XL", "status": "loaded", "context": 262144,
         "slots": {"count": 4, "context": 262144}}


class Laptop:
    """What routes/laptop_models_routes.py tells the test about the laptop."""

    def __init__(self):
        self.state = {"companion": True, "server": "running", "build": "b13654", "models": [dict(MODEL)]}
        self.now = {"screen": "on", "power": "mains"}

    def read(self):
        return self.state

    def server(self):
        return ADDRESS, "secret"

    def conditions(self):
        return dict(self.now)


class Server:
    """llama.cpp, as far as the test uses it. A token is five characters here."""

    def __init__(self):
        self.asked = []
        self.busy = 0
        self.most = []
        self.hold = None
        self.timings = True
        self.refuse = None
        self.on_answer = lambda: None

    async def answer(self, request):
        body = json.loads(request.content)
        tokens = len(body["messages"][0]["content"]) // 5
        self.asked.append({**body, "tokens": tokens, "key": request.headers.get("authorization")})
        if self.refuse and tokens > self.refuse:
            return httpx.Response(400, json={"error": {"message": "the request exceeds the available context size"}})
        if not body["stream"]:
            return httpx.Response(200, json={"usage": {"prompt_tokens": tokens, "completion_tokens": 1}})
        return httpx.Response(200, content=self._stream(tokens))

    async def _stream(self, tokens):
        self.busy += 1
        most = self.busy
        try:
            yield self._frame({"prompt_progress": {"total": tokens, "cache": 0, "processed": tokens // 2, "time_ms": 5}})
            if self.hold:
                await self.hold.wait()
            await asyncio.sleep(0.01)
            most = max(most, self.busy)
            self.on_answer()
            yield self._frame({"choices": [{"delta": {"reasoning_content": "Once"}}]})
            await asyncio.sleep(0.01)
            yield self._frame({"choices": [{"delta": {"content": " upon a time"}, "finish_reason": "length"}]})
            last = {"choices": [], "usage": {"prompt_tokens": tokens, "completion_tokens": 256}}
            if self.timings:
                last["timings"] = {"prompt_n": tokens, "cache_n": 0, "prompt_per_second": 1500.04 / most,
                                   "predicted_n": 256, "predicted_per_second": 40.0 if most == 1 else 26.0}
            yield self._frame(last)
            yield b"data: [DONE]\n\n"
        finally:
            self.most.append(most)
            self.busy -= 1

    @staticmethod
    def _frame(content):
        return f"data: {json.dumps(content)}\n\n".encode()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(llm_core, "_LOCAL_MODEL_LOCKS", {})
    monkeypatch.setattr(llm_core, "_LOCAL_MODEL_CURRENT", {})
    monkeypatch.setattr(llm_core, "_LOCAL_MODEL_WAITING_FOREGROUND", {})
    monkeypatch.setattr(llm_core, "_local_model_gate_enabled", lambda: True)
    monkeypatch.setattr(llm_core, "is_local_endpoint", lambda url: True)
    monkeypatch.setattr(laptop_speed, "LOOK_SECONDS", 0)
    laptop, server = Laptop(), Server()
    test = SpeedTest(tmp_path, laptop, httpx.MockTransport(server.answer), clock=lambda: 1766730000)
    return laptop, server, test


async def finish(test):
    await asyncio.wait_for(asyncio.gather(test._task, return_exceptions=True), 10)


async def until(what):
    for _ in range(500):
        if what():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("it did not happen")


async def test_a_test_measures_three_lengths_with_one_answer_and_with_two(world):
    laptop, server, test = world
    await test.start()
    assert test.is_running and test.state()["run"]["status"] in ("waiting", "running")
    await finish(test)
    state = test.state()
    assert state["run"] is None and state["error"] == "" and not test.is_running
    [found] = state["tests"]
    assert {key: found[key] for key in ("time", "model", "quant", "build", "context", "screen", "power", "counts", "broke")} == {
        "time": 1766730000, "model": MODEL["id"], "quant": "UD-Q8_K_XL", "build": "b13654", "context": 262144,
        "screen": "on", "power": "mains", "counts": True, "broke": False}
    rows = {row["length"]: row for row in found["rows"]}
    assert list(rows) == ["short", "medium", "long"]
    for name, target in (("short", 2_000), ("medium", 30_000), ("long", 100_000)):
        row = rows[name]
        assert abs(row["tokens"] - target) <= 2 and row["target"] == target
        assert (row["read"], row["write"]) == (1500.0, 40.0)
        assert row["two"] == {"read": [750.0, 750.0], "write": [26.0, 26.0]}
        assert (row["one_note"], row["two_note"]) == ("", "")
    # Two small questions to learn how the model counts, then three alone and three times two at once.
    streams = [ask for ask in server.asked if ask["stream"]]
    assert len(server.asked) == 11 and server.most == [1, 1, 1, 2, 2, 2, 2, 2, 2]
    assert all(ask["key"] == "Bearer secret" and ask["cache_prompt"] is False for ask in server.asked)
    assert all(ask["return_progress"] and ask["max_tokens"] == 256 and ask["model"] == MODEL["id"] for ask in streams)
    # No two questions start the same, so the server cannot reuse what it read before.
    assert len({ask["messages"][0]["content"][:60] for ask in server.asked}) == 11


async def test_the_page_can_follow_a_test(world):
    laptop, server, test = world
    server.hold = asyncio.Event()
    await test.start()
    await until(lambda: test.state()["run"]["step"] == 1 and test.state()["run"]["read"])
    run = test.state()["run"]
    assert {key: run[key] for key in ("model", "quant", "status", "step", "steps", "length", "answers", "phase")} == {
        "model": MODEL["id"], "quant": "UD-Q8_K_XL", "status": "running", "step": 1, "steps": 6, "length": "short",
        "answers": 1, "phase": "reading"}
    assert run["read"] == run["total"] // 2 and 0 < run["part"] < 0.01
    server.hold.set()
    seen = []
    server.on_answer = lambda: seen.append(test.state()["run"]["part"])
    await finish(test)
    assert seen == sorted(seen) and 0.8 < seen[-1] <= 1


async def test_chats_wait_for_the_test_and_the_test_waits_for_a_chat(world):
    laptop, server, test = world
    url, entered = f"{ADDRESS}/chat/completions", []
    leave = asyncio.Event()

    async def chat(name, wait=None):
        async with llm_core._local_model_slot(url, MODEL["id"]):
            entered.append(name)
            if wait:
                await wait.wait()

    first = asyncio.create_task(chat("first", leave))
    await until(lambda: entered == ["first"])
    await test.start()
    await asyncio.sleep(0.05)
    assert test.state()["run"]["status"] == "waiting" and server.asked == []
    server.hold = asyncio.Event()
    leave.set()
    await until(lambda: test.state()["run"]["step"] == 1)
    second = asyncio.create_task(chat("second"))
    await asyncio.sleep(0.05)
    assert entered == ["first"] and llm_core.is_local_model_in_use(url)
    server.hold.set()
    await finish(test)
    await asyncio.wait_for(asyncio.gather(first, second), 5)
    assert entered == ["first", "second"] and not llm_core.is_local_model_in_use(url)


def test_what_does_not_fit_the_context_is_left_out():
    steps, rows = plan_of(32768, 4)
    assert steps == [("short", 2_000, 1), ("medium", 30_000, 1), ("short", 2_000, 2)]
    assert [(row["one_note"], row["two_note"]) for row in rows.values()] == [("", ""), ("", "too_long"), ("too_long", "too_long")]
    steps, rows = plan_of(262144, 1)
    assert [answers for _, _, answers in steps] == [1, 1, 1]
    assert {row["two_note"] for row in rows.values()} == {"one_slot"}
    # A model that does not say its context gets the whole test.
    assert len(plan_of(None, None)[0]) == 6
    assert plan_of(2048, 4)[0] == []


async def test_a_model_with_a_short_context_gets_a_shorter_test(world):
    laptop, server, test = world
    laptop.state["models"][0] |= {"context": 32768, "slots": {"count": 4, "context": 32768}}
    await test.start()
    await finish(test)
    [found] = test.tests()
    rows = {row["length"]: row for row in found["rows"]}
    assert rows["short"]["two"] and rows["medium"]["write"] and rows["medium"]["two"] is None
    assert (rows["long"]["read"], rows["long"]["write"], rows["long"]["two"]) == (None, None, None)
    assert max(ask["tokens"] for ask in server.asked) < 32768


async def test_a_test_stops_when_the_screen_goes_off(world):
    laptop, server, test = world
    answers = []

    def answered():
        answers.append(1)
        if len(answers) == 2:
            laptop.now["screen"] = "off"

    server.on_answer = answered
    await test.start()
    await finish(test)
    [found] = test.tests()
    assert (found["broke"], found["counts"], found["screen"], found["power"]) == (True, False, "off", "mains")
    rows = {row["length"]: row for row in found["rows"]}
    assert rows["short"]["write"] == 40.0 and rows["medium"]["write"] is None and rows["long"]["two"] is None
    assert len([ask for ask in server.asked if ask["stream"]]) == 2
    assert not llm_core.is_local_model_in_use(ADDRESS)


@pytest.mark.parametrize(("now", "screen", "power"), [
    ({"screen": "off", "power": "mains"}, "off", "mains"),
    ({"screen": "on", "power": "battery"}, "on", "battery"),
])
async def test_a_whole_test_with_the_screen_off_or_on_battery_does_not_count(world, now, screen, power):
    laptop, server, test = world
    laptop.now = now
    await test.start()
    await finish(test)
    [found] = test.tests()
    assert (found["broke"], found["counts"], found["screen"], found["power"]) == (False, False, screen, power)
    assert all(row["write"] and row["two"] for row in found["rows"])


async def test_an_older_companion_that_says_nothing_about_the_screen_still_gives_a_test(world):
    laptop, server, test = world
    laptop.now = {"screen": None, "power": None}
    await test.start()
    await finish(test)
    [found] = test.tests()
    assert (found["counts"], found["screen"], found["power"]) == (True, None, None)


def test_the_screen_that_is_unknown_for_a_moment_is_no_change():
    now = {"screen": "on", "power": "mains"}
    conditions = Conditions(lambda: dict(now))
    conditions.look()
    now.update(screen=None, power=None)
    conditions.look()
    assert conditions.result() == {"screen": "on", "power": "mains", "counts": True}
    now.update(screen="on", power="battery")
    with pytest.raises(laptop_speed._Changed):
        conditions.look()
    assert conditions.result() == {"screen": "on", "power": "battery", "counts": False}


async def test_stop_ends_the_test_and_keeps_nothing(world):
    laptop, server, test = world
    server.hold = asyncio.Event()
    await test.start()
    await until(lambda: test.state()["run"]["step"] == 1)
    test.stop()
    await finish(test)
    assert test.state() == {"run": None, "error": "", "tests": []}
    assert not llm_core.is_local_model_in_use(ADDRESS)
    # And the next test starts as usual.
    server.hold = None
    await test.start()
    await finish(test)
    assert len(test.tests()) == 1


async def test_what_llama_cpp_refuses_is_told_and_not_kept(world):
    laptop, server, test = world
    server.refuse = 50_000
    await test.start()
    await finish(test)
    state = test.state()
    assert state["error"] == "llama.cpp says: the request exceeds the available context size"
    assert state["tests"] == [] and state["run"] is None and not llm_core.is_local_model_in_use(ADDRESS)
    server.refuse = None
    await test.start()
    assert test.state()["error"] == ""
    await finish(test)


async def test_a_server_that_does_not_answer_is_told(world):
    laptop, server, test = world

    def gone(request):
        raise httpx.ConnectError("no route to host")

    test._transport = httpx.MockTransport(gone)
    await test.start()
    await finish(test)
    assert test.state()["error"] == "The model server on the laptop stopped answering during the test."
    assert not llm_core.is_local_model_in_use(ADDRESS)


async def test_without_the_speeds_of_llama_cpp_the_clock_is_used(world):
    laptop, server, test = world
    server.timings = False
    await test.start()
    await finish(test)
    [found] = test.tests()
    assert all(row["read"] > 0 and row["write"] > 0 for row in found["rows"])


def test_speeds_come_from_llama_cpp_and_else_from_the_clock():
    timings = {"prompt_n": 1990, "cache_n": 10, "prompt_per_second": 1519.6, "predicted_n": 256, "predicted_per_second": 47.26}
    assert speeds_of(timings, {"prompt_tokens": 2001}, 0, 1, 2) == {"tokens": 2001, "read": 1519.6, "write": 47.3}
    assert speeds_of(timings, {}, 0, None, 2)["tokens"] == 2000
    usage = {"prompt_tokens": 3000, "completion_tokens": 101}
    assert speeds_of({}, usage, 10.0, 12.0, 17.0) == {"tokens": 3000, "read": 1500.0, "write": 20.0}
    for nothing in (({}, {}, 0, 1, 2), ({}, usage, 0, None, 2), ({"prompt_per_second": True}, {}, 0, 1, 2)):
        with pytest.raises(SpeedError):
            speeds_of(*nothing)


def test_every_test_reads_the_same_text():
    assert text_of(5_000) == text_of(5_000) == text_of(9_000)[:5_000]
    assert len(text_of(123)) == 123


@pytest.mark.parametrize(("change", "why"), [
    ({"companion": False}, "Start the models on this laptop first."),
    ({"server": "stopped"}, "Start the models on this laptop first."),
    ({"models": [{**MODEL, "status": "ready"}]}, "Load a model first."),
    ({"models": []}, "Load a model first."),
])
async def test_a_test_needs_a_model_that_is_loaded(world, change, why):
    laptop, server, test = world
    laptop.state |= change
    with pytest.raises(SpeedError, match=why):
        await test.start()
    assert not test.is_running and server.asked == []


async def test_the_model_that_is_asked_for_is_tested_and_only_one_test_runs(world):
    laptop, server, test = world
    laptop.state["models"] = [{**MODEL, "id": "A", "status": "ready"}, {**MODEL, "id": "B"}, {**MODEL, "id": "C", "status": "sleeping"}]
    with pytest.raises(SpeedError, match="Load a model first."):
        await test.start("A")
    await test.start("C")
    with pytest.raises(SpeedError, match="already running"):
        await test.start("B")
    await finish(test)
    await test.start()
    await finish(test)
    assert [found["model"] for found in test.tests()] == ["B", "C"]


async def test_only_the_last_tests_are_kept(world, monkeypatch):
    laptop, server, test = world
    monkeypatch.setattr(laptop_speed, "KEEP_TESTS", 2)
    monkeypatch.setattr(laptop_speed, "LENGTHS", (("short", 2_000),))
    times = iter([1, 2, 3])
    test._clock = lambda: next(times)
    for _ in range(3):
        await test.start()
        await finish(test)
    assert [found["time"] for found in test.tests()] == [3, 2]


async def test_the_page_starts_follows_and_stops_a_test(world):
    laptop, server, test = world
    app = FastAPI()
    app.include_router(setup_laptop_speed_routes(test))
    app.dependency_overrides[require_admin] = lambda: None
    server.hold = asyncio.Event()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as page:
        assert (await page.get("/api/laptop-speed")).json() == {"run": None, "error": "", "tests": []}
        started = await page.post("/api/laptop-speed", json={"action": "start", "model": MODEL["id"]})
        assert started.status_code == 200 and started.json()["run"]["model"] == MODEL["id"]
        again = await page.post("/api/laptop-speed", json={"action": "start"})
        assert (again.status_code, again.json()["detail"]) == (409, "A speed test is already running.")
        assert (await page.post("/api/laptop-speed", json={"action": "stop"})).status_code == 200
        await finish(test)
        assert (await page.get("/api/laptop-speed")).json()["run"] is None
        assert (await page.post("/api/laptop-speed", json={"action": "erase"})).status_code == 422
        # A model cannot keep the laptop busy with tests through its tools.
        refused = await page.post("/api/laptop-speed", json={"action": "start"}, headers={INTERNAL_TOOL_HEADER: "x"})
        assert refused.status_code == 403 and not test.is_running
