"""The words on the tab Progress in the second brain."""

from pathlib import Path

from tests.test_project_voice_js import run

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "brainProgress.js"


def progress(expression):
    lines = SOURCE.read_text(encoding="utf-8").replace("export ", "").splitlines()
    source = "\n".join(line for line in lines if not line.startswith("import "))
    return run(f"const window = {{ location: {{ origin: '' }} }};\n{source}\nconsole.log(JSON.stringify({expression}));")


def test_time_in_words():
    assert progress("[10, 90, 3540, 66420].map(duration)") == ["less than a minute", "2 min", "59 min", "18 h 27 min"]


def test_the_time_text_follows_the_rounds():
    assert progress("[1, 2, 3, 5].map(examTimeText)") == [
        "It takes about 9 hours with one round.",
        "It takes about 18 hours with two rounds.",
        "It takes many hours, probably several nights with 3 rounds.",
        "It takes many hours, probably several nights with 5 rounds.",
    ]


def test_says_only_that_a_way_is_better_when_it_is_clear():
    result = "{ old: 1, new: 6, count: 6, better: '%s', often: '3', is_done: %s }"
    assert progress(f"verdictText({result % ('new', 'true')})")[0] == "The new way is better"
    assert progress(f"verdictText({result % ('', 'true')})")[0] == "No clear difference"
    assert progress(f"verdictText({result % ('', 'false')})")[0] == "Too early to say which one is better"


def test_the_new_way_can_be_chosen_early_but_not_when_it_is_worse():
    exam = "{ status: '%s', result: { better: '%s' } }"
    offered = [("stopped", ""), ("finished", ""), ("running", "new"), ("running", ""), ("stopped", "old")]
    assert progress(f"[{', '.join(f'canUseNew({exam % one}, `old`)' for one in offered)}]") == [True, True, True, False, False]
    assert progress(f"canUseNew({exam % ('stopped', 'new')}, 'new')") is False


def test_what_it_does_now():
    tasks = "[{ id: '11', title: 'Make the backup work' }]"
    assert progress(f"nowText({{ task: '11', basis: 'old', round: 2, activity: 'thinking', steps: 14, seconds: 720 }}, {tasks})") == [
        "Make the backup work, old way, round 2.", "Step 14, 12 min, thinking."]
    assert progress(f"nowText({{ activity: 'checking task 3 of 13' }}, {tasks})") == ["", "Checking task 3 of 13."]
