"""The copy of Odysseus with sample data, for screenshots by a thread."""
import os
import shutil
import subprocess
import sys

import pytest

if sys.platform != "linux":
    pytest.skip("Threads work on Linux only", allow_module_level=True)

from scripts import demo_app
from src.project_threads.git_ops import remove_folder
from tests import short_folder

HAS_BROWSER = bool(os.environ.get("CHROME_BIN") or any(map(shutil.which, demo_app._BROWSERS)))


def test_nothing_of_this_computer_comes_along(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "real")
    monkeypatch.setenv("ODYSSEUS_DATA_DIR", "/real/data")
    monkeypatch.setenv("DATABASE_URL", "sqlite:////real/app.db")
    found = demo_app.environment("/temporary", 1234)
    assert "real" not in str({name: value for name, value in found.items() if name not in ("PATH", "TMPDIR")})
    assert found["ODYSSEUS_DATA_DIR"] == "/temporary/data" and found["APP_BIND"] == "127.0.0.1"


@pytest.fixture
def folder():
    made = short_folder.make()
    yield made
    remove_folder(made)


@pytest.mark.skipif(not HAS_BROWSER, reason="needs Chromium")
def test_a_screenshot_of_the_page_after_signing_in(tmp_path, folder):
    target = tmp_path / "screen.png"
    done = subprocess.run(
        [sys.executable, demo_app.__file__, str(target), "--size", "1200x800", "--click", "#tool-projects-btn",
         "--click", "text=Sample project", "--click", "text=Hours of a run",
         "--js", "document.body.innerText.includes('Everything is right') || document.body.innerText.includes('The page shows the hours')"],
        capture_output=True, text=True, timeout=170, env={**os.environ, "TMPDIR": folder})
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("true\n") and target.read_bytes().startswith(b"\x89PNG")
    assert os.listdir(folder) == [], "the sample data stayed behind"


@pytest.mark.skipif(not HAS_BROWSER, reason="needs Chromium")
def test_a_step_that_does_not_work_says_so(folder, monkeypatch):
    monkeypatch.setattr(demo_app, "STEP_S", 0.5)
    browser = demo_app.Browser(folder, (400, 300))
    try:
        with pytest.raises(demo_app.DemoError, match="Nothing visible fits #none"):
            browser.click("#none")
        with pytest.raises(demo_app.DemoError, match="nothing is not defined"):
            browser.run("nothing()")
        assert browser.run("1 + 1") == 2
    finally:
        browser.close()
