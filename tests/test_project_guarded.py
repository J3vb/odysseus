"""Projects: changes to tests and to the checks of Odysseus itself wait for the user, also with green tests."""
from pathlib import Path

import pytest

from src.project_threads.git_ops import Git
from src.project_threads.guarded import _CORE, why_wait
from tests.test_project_threads import git

ROOT = Path(__file__).resolve().parents[1]
FILES = {"app.py": "one\ntwo\n", "tests/test_app.py": "def test_one():\n    assert one() == 1\n", "tests/data/set.json": "[1]\n",
         "web/app.spec.js": "it('works', () => {});\n", "contest.py": "x\n"}
OWN = {"src/project_threads/done_check.py": "MAX_ROUNDS = 3\n", "src/project_threads/news.py": "x\n", "docker-compose.yml": "x\n",
       "scripts/odysseus_update.py": "x\n"}


@pytest.fixture
def change(tmp_path):
    repo = tmp_path / "code"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "custom")

    def make(before, after, moved=()):
        for step in (before, after):
            for name, text in step.items():
                (repo / name).parent.mkdir(parents=True, exist_ok=True)
                (repo / name).write_text(text)
            if step is after:
                for old, new in moved:
                    git(repo, "mv", old, new)
            git(repo, "add", "-A")
            git(repo, "commit", "-qm", "step")
        return why_wait(Git(str(tmp_path / "data")), str(repo), git(repo, "rev-parse", "HEAD~1").strip(), git(repo, "rev-parse", "HEAD").strip())
    return make


@pytest.mark.parametrize("after", [
    {"app.py": "one\nthree\n"},
    {"tests/test_new.py": "def test_two():\n    assert True\n"},
    {"tests/test_app.py": FILES["tests/test_app.py"] + "\n\ndef test_two():\n    assert two() == 2\n"},
    {"contest.py": "y\n"}])
def test_normal_work_and_new_tests_go_on(change, after):
    assert change(FILES, after) == ""


@pytest.mark.parametrize("name,text", [
    ("tests/test_app.py", "def test_one():\n    assert one()\n"),
    ("tests/test_app.py", "import pytest\npytestmark = pytest.mark.skip\n" + FILES["tests/test_app.py"]),
    ("tests/data/set.json", "[]\n"),
    ("web/app.spec.js", "it.only('other', () => {});\n" + FILES["web/app.spec.js"])])
def test_a_weaker_test_waits(change, name, text):
    assert change(FILES, {name: text}) == f"It changes tests that were there already, in {name}"


OLD_TEST = FILES["tests/test_app.py"]


@pytest.mark.parametrize("text", [
    OLD_TEST + "\n\ndef test_one():\n    assert True\n",
    OLD_TEST + "\n\n@pytest.fixture(autouse=True)\ndef calm(monkeypatch):\n    monkeypatch.setattr('app.one', lambda: 1)\n",
    OLD_TEST + "\n\ndef one():\n    return 1\n",
    OLD_TEST + "\n\ntest_one = None\n",
    OLD_TEST + "\n\ndel test_one\n",
    OLD_TEST + "\n\nfrom other import *\n",
    OLD_TEST + "\n\ndef pytest_generate_tests(metafunc):\n    pass\n",
    OLD_TEST.replace("    assert", "    return\n    assert"),
    OLD_TEST + "\n\ndef broken(\n"])
def test_new_lines_that_can_change_an_old_test_wait(change, text):
    assert change(FILES, {"tests/test_app.py": text}) == "It changes tests that were there already, in tests/test_app.py"


def test_new_tests_with_their_own_names_go_on(change):
    text = "import json\n" + OLD_TEST + "\n\nROWS = [1, 2]\n\n\ndef helper():\n    return json.dumps(ROWS)\n\n\ndef test_two():\n    assert helper()\n"
    assert change(FILES, {"tests/test_app.py": text}) == ""


def test_more_in_a_test_file_that_is_not_python_waits(change):
    assert "web/app.spec.js" in change(FILES, {"web/app.spec.js": FILES["web/app.spec.js"] + "beforeEach(() => fake());\n"})


def test_a_test_with_a_name_that_no_longer_runs_waits(change):
    assert "tests/test_app.py" in change(FILES, {}, [("tests/test_app.py", "tests/old_app.py")])


@pytest.mark.parametrize("name", ["conftest.py", "tests/conftest.py", "pyproject.toml", "web/package.json", "vitest.config.ts"])
def test_what_decides_which_tests_run_waits(change, name):
    assert change(FILES, {name: "x\n"}) == f"It changes how tests run, in {name}"


@pytest.mark.parametrize("name", ["src/project_threads/done_check.py", "docker-compose.yml", "scripts/odysseus_update.py"])
def test_the_checks_of_odysseus_wait(change, name):
    assert change(OWN, {name: "weaker\n"}) == f"It changes how Odysseus checks, protects or updates itself, in {name}"


def test_moving_the_lock_away_waits(change):
    assert "done_check.py" in change(OWN, {}, [("src/project_threads/done_check.py", "src/project_threads/other.py")])


def test_other_parts_and_other_projects_go_on(change):
    assert change(OWN, {"src/project_threads/news.py": "y\n"}) == ""


def test_a_compose_file_of_another_project_goes_on(change):
    assert change(FILES, {"docker-compose.yml": "x\n"}) == ""


def test_all_reasons_are_said_at_once(change):
    said = change({**FILES, **OWN}, {"tests/test_app.py": "", ".github/workflows/ci.yml": "x\n", "src/project_threads/done_check.py": "x\n"})
    assert "run on GitHub" in said and "tests/test_app.py" in said and "done_check.py" in said


def test_the_guarded_files_exist():
    """A file that got another name would silently lose its guard."""
    folder = ROOT / "src" / "project_threads"
    names = {"basis", "box_server", "commands", "done_check", "exam", "exam_runner", "git_ops", "github", "github_login", "guarded", "home",
             "home_gate", "online_gate", "models", "own_settings", "pulls", "runner", "store", "connections", "web", "tools"}
    paths = [folder / f"{name}.py" for name in names] + [ROOT / name for name in (
        "routes/project_thread_routes.py", "routes/odysseus_update_routes.py", "routes/auth_routes.py", "scripts/odysseus_update.py",
        "scripts/companion_updates.py", "scripts/companion_models.py", "scripts/laptop_meter.py", "app.py", "src/llm_core.py",
        "src/path_confinement.py", "core/auth.py", "src/api_key_manager.py", "src/secret_storage.py", "src/claude_code/client.py",
        "Dockerfile", "docker-compose.yml", "docker-compose.override.yml")]
    for path in paths:
        assert path.is_file() and _CORE.fullmatch(path.relative_to(ROOT).as_posix()), path
