"""The chat on the dashboard: the buttons to a project, and the words around the messages."""

from pathlib import Path

from tests.test_project_voice_js import run

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "dashboardChat.js"


def chat(expression):
    source = SOURCE.read_text(encoding="utf-8").replace("export ", "")
    return run(f"{source}\nconst projects = ['Odysseus', 'Unraid-Odysseus', 'XRP (test)', 'Lamp'].map(name => ({{ name }}));\n"
               f"const named = text => namedProjects(text, projects).map(project => project.name);\nconsole.log(JSON.stringify({expression}));")


def test_a_button_for_every_project_that_is_named():
    assert chat("named('The project Odysseus is quiet, xrp (test) works.')") == ["Odysseus", "XRP (test)"]
    assert chat("named('Unraid-Odysseus is working.')") == ["Unraid-Odysseus"], "the longer name is not also the shorter one"
    assert chat("named('Lampen and MyLamp are no projects.')") == []
    assert chat("named('Lamp, Odysseus, XRP (test) and Unraid-Odysseus')") == ["Lamp", "Odysseus", "XRP (test)"]


def test_days_and_greetings_in_words():
    assert chat("""['2026-12-24T23:59', '2026-12-23T00:01', '2026-12-20T12:00'].map(
        day => dayText(new Date(day) / 1000, new Date('2026-12-24T08:00')))""") == ["Today", "Yesterday", "Sunday 20 December"]
    assert chat("[3, 8, 13, 20].map(greeting)") == ["Good evening", "Good morning", "Good afternoon", "Good evening"]
