"""What the Speed test card in the Laptop tab of the Cookbook shows."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "cookbookSpeed.js"
NOON = "new Date(2026, 11, 26, 12, 0).getTime()"
Q8, IQ4 = "Qwen4-35B-A3B-UD-Q8_K_XL", "Qwen4-35B-A3B-UD-IQ4_XS"


def run(tmp_path, expression):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.startswith("import "))
    (tmp_path / "speed.mjs").write_text(code, encoding="utf-8")
    script = f"import * as speed from './speed.mjs'; const NOON = {NOON}; const at = (hours, minutes, back = 0) => new Date(2026, 11, 26 - back, hours, minutes).getTime() / 1000; console.log(JSON.stringify({expression}));"
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def row(length, target, read, write, two=None, **more):
    return {"length": length, "target": target, "tokens": target + 1, "read": read, "write": write,
            "two": {"read": [read / 2] * 2, "write": two} if two else None, "one_note": "", "two_note": "", **more}


def a_test(name=Q8, short=47.0, long=38.0, **more):
    """The test of the drawing that Jeroen agreed to."""
    quant = name.removeprefix("Qwen4-35B-A3B-")
    rows = [row("short", 2_000, 1520.3, short, [29.0, 29.0]), row("medium", 30_000, 1490.0, 44.0, [26.0, 26.0]),
            row("long", 100_000, 1450.0, long, [12.0, 12.0])]
    return {"id": quant, "time": 0, "model": name, "quant": quant, "build": "b13654", "context": 262144,
            "screen": "on", "power": "mains", "counts": True, "broke": False, "rows": rows, **more}


def laptop(answers=1, status="loaded", **more):
    return {"companion": True, "models": [{"id": Q8, "status": status, "answers": answers}], **more}


def html(tmp_path, tests, about=None, chosen="", run_state=None, error=""):
    state = {"run": run_state, "error": error, "tests": tests}
    placed = json.dumps(state).replace('"time": 0', '"time": at(7, 12)')
    return run(tmp_path, f"speed.speedHtml({placed}, {json.dumps(about or laptop())}, {json.dumps(chosen)}, false, NOON)")


def test_times_are_told_as_people_do(tmp_path):
    found = run(tmp_path, "[speed.when(at(7, 12), NOON), speed.when(at(23, 5, 1), NOON), speed.when(at(6, 58, 2), NOON)]")
    assert found == ["today 07:12", "yesterday 23:05", "24 Dec 06:58"]


def test_the_card_shows_the_numbers_of_the_last_test(tmp_path):
    page = html(tmp_path, [a_test()])
    assert "<h2>Speed test</h2>" in page
    assert "Tests the loaded model. Takes about 6 minutes. Chats and threads wait." in page
    assert 'data-speed="start" data-model="Qwen4-35B-A3B-UD-Q8_K_XL">Run test</button>' in page
    assert "Last test: today 07:12 \u00b7 UD-Q8_K_XL \u00b7 llama.cpp b13654 \u00b7 screen on \u00b7 on mains power" in page
    for head in ("Chat length", "Reading", "Writing, 1 answer", "Writing, 2 at once"):
        assert f'<th scope="col">{head}</th>' in page
    assert "Short<small>2,000 tokens</small>" in page and "Long<small>100,000 tokens</small>" in page
    assert '<span class="sp-number">1,520</span> <span class="lm-soft">tok/s</span>' in page
    assert '<span class="sp-number">47</span>' in page
    assert '<span class="sp-number">58</span> <span class="lm-soft">tok/s together</span><small>29 each</small>' in page
    # Two at once gives less than one alone in a long chat, and that shows.
    assert '<span class="sp-number sp-worse">24</span> <span class="lm-soft">tok/s together</span><small>12 each</small>' in page
    assert "Two at once: 1.2 times more with short chats, less with long chats. Advice: keep Answers at 1." in page
    assert "Earlier tests" not in page


def test_without_companion_or_model_there_is_nothing_to_test(tmp_path):
    assert html(tmp_path, [a_test()], {"companion": False, "models": []}) == ""
    page = html(tmp_path, [], laptop(status="ready"))
    assert 'data-model="" disabled>Run test</button>' in page and "Load a model to test it." in page
    assert "<table" not in page
    two = {"companion": True, "models": [{"id": "B", "status": "ready"}, {"id": "C<", "status": "sleeping"}, {"id": "D", "status": "loaded"}]}
    assert "Tests C&lt;, the first model that is loaded. Takes about 6 minutes." in html(tmp_path, [], two)


def test_the_advice_follows_the_long_chats(tmp_path):
    good = a_test()
    good["rows"][2]["two"]["write"] = [23.0, 22.6]
    slow = a_test()
    slow["rows"][0]["two"]["write"] = [23.5, 23.5]
    one = a_test()
    for line in one["rows"]:
        line.update(two=None, two_note="one_slot")
    short = a_test()
    short["rows"] = short["rows"][:1]
    apart = a_test(context=131072, shared=False)
    apart["rows"][2]["two"]["write"] = [23.0, 22.6]
    found = run(tmp_path, f"[speed.verdictOf({json.dumps(good)}, 1), speed.verdictOf({json.dumps(good)}, 2), speed.verdictOf({json.dumps(good)}),"
                          f" speed.verdictOf({json.dumps(slow)}, 4), speed.verdictOf({json.dumps(one)}, 1), speed.verdictOf({json.dumps(short)}, 1),"
                          f" speed.verdictOf({json.dumps(a_test(counts=False, screen='off'))}, 1), speed.verdictOf({json.dumps(apart)}, 1)]")
    assert found == [
        "Two at once: 1.2 times more with short chats, 1.2 times more with long chats. Advice: set Answers to 2. Two chats then share the context of 262k.",
        "Two at once: 1.2 times more with short chats, 1.2 times more with long chats. Advice: keep Answers at 2. Two chats then share the context of 262k.",
        "Two at once: 1.2 times more with short chats, 1.2 times more with long chats. Advice: Answers at 2. Two chats then share the context of 262k.",
        "Two at once: the same with short chats, less with long chats. Advice: set Answers to 1.",
        "This model makes one answer at a time, so two at once is not tested.",
        "Two at once: 1.2 times more with short chats. Advice: set Answers to 2. Two chats then share the context of 262k.",
        "",
        # A server that gives each answer a part of its own has nothing to share.
        "Two at once: 1.2 times more with short chats, 1.2 times more with long chats. Advice: set Answers to 2.",
    ]


def test_a_test_that_does_not_count_says_why(tmp_path):
    cases = [a_test(counts=False, screen="off", broke=True), a_test(counts=False, screen="off"),
             a_test(counts=False, power="battery", broke=True), a_test(counts=False, power="battery"), a_test()]
    found = run(tmp_path, f"{json.dumps(cases)}.map(speed.warningOf)")
    tail = " during this test. The GPU is slow then, so these numbers do not count."
    assert found == ["The screen went off" + tail, "The screen was off" + tail, "The laptop went on battery" + tail,
                     "The laptop ran on battery" + tail, ""]
    page = html(tmp_path, [cases[0]])
    assert '<p class="sp-warning" role="status"><i aria-hidden="true"></i><span>The screen went off during this test.' in page
    assert ">Run again</button>" in page and "sp-verdict" not in page and "screen off" in page


def test_numbers_that_are_missing_say_why(tmp_path):
    found = a_test()
    found["rows"][1].update(two=None, two_note="too_long")
    found["rows"][2].update(read=None, write=None, two=None, one_note="too_long", two_note="too_long", tokens=None)
    page = html(tmp_path, [found])
    assert page.count("Too long for the context") == 4
    stopped = a_test(broke=True, counts=False, screen="off")
    stopped["rows"][2].update(read=None, write=None, two=None, tokens=None)
    assert html(tmp_path, [stopped]).count('<span class="lm-soft">\u2014</span>') == 3


def test_a_running_test_shows_how_far_it_is(tmp_path):
    going = {"model": Q8, "quant": "UD-Q8_K_XL", "status": "running", "step": 3, "steps": 6, "length": "long", "answers": 1,
             "phase": "reading", "read": 61000, "total": 100000, "part": 0.4}
    page = html(tmp_path, [], run_state=going)
    assert 'data-speed="stop">Stop</button>' in page and "Run test" not in page
    assert "Step 3 of 6 \u00b7 long chat, 1 answer" in page
    assert "Reading 61,000 of 100,000 tokens. Chats and threads wait until the test is done." in page
    assert 'aria-valuenow="40"><i style="width:40%"></i>' in page
    page = html(tmp_path, [], run_state={**going, "step": 5, "length": "medium", "answers": 2, "phase": "writing"})
    assert "Step 5 of 6 \u00b7 medium chat, 2 at once" in page and "Writing the answer. Chats and threads wait" in page
    page = html(tmp_path, [], run_state={**going, "status": "waiting", "step": 0})
    assert "Waiting for the answer that is busy now" in page and "The test starts when the model is free." in page
    assert "Getting ready" in html(tmp_path, [], run_state={**going, "step": 0, "phase": "starting"})


def test_earlier_tests_compare_two_versions(tmp_path):
    tests = [a_test(), a_test(IQ4, 86.0, 71.0)]
    page = html(tmp_path, tests)
    assert "<h2>Earlier tests</h2>" in page
    assert '<tr data-speed="show" data-test="UD-Q8_K_XL" class="is-shown">' in page
    assert 'data-test="UD-Q8_K_XL" aria-pressed="true">Today 07:12</button>' in page
    assert '<td>UD-IQ4_XS</td><td class="sp-number">86</td><td class="sp-number">71</td>' in page
    assert "Writing with 1 answer, in tok/s. UD-IQ4_XS writes 1.8 times faster than UD-Q8_K_XL. Click a row for all numbers." in page
    # A click on the other row shows all the numbers of that test.
    other = html(tmp_path, tests, chosen="UD-IQ4_XS")
    assert "Test of today 07:12 \u00b7 UD-IQ4_XS" in other and "Last test:" not in other
    assert '<tr data-speed="show" data-test="UD-IQ4_XS" class="is-shown">' in other


def test_only_tests_that_count_are_compared(tmp_path):
    off = a_test(IQ4, 30.0, 20.0, counts=False, screen="off", id="off")
    again = a_test(Q8, 48.0, 39.0, id="again")
    other = a_test("Other-UD-Q8_K_XL", 47.5, 30.0, id="other", quant="UD-Q8_K_XL")
    cases = [[a_test(), off], [a_test(), again], [a_test(), off, a_test(IQ4, 86.0, 71.0)], [a_test(), other], []]
    found = run(tmp_path, f"{json.dumps(cases)}.map(speed.compareOf)")
    assert found == ["", "", "UD-IQ4_XS writes 1.8 times faster than UD-Q8_K_XL.",
                     "Other-UD-Q8_K_XL and Qwen4-35B-A3B-UD-Q8_K_XL write about as fast.", ""]
    page = html(tmp_path, [a_test(), off])
    assert 'UD-IQ4_XS<span class="lm-tag warn">screen off</span>' in page
    assert "Writing with 1 answer, in tok/s. Click a row for all numbers." in page


def test_a_problem_of_the_last_try_is_shown(tmp_path):
    page = html(tmp_path, [a_test()], error="llama.cpp says: <too long>")
    assert '<p class="lm-problem" role="alert">llama.cpp says: &lt;too long&gt;</p>' in page
