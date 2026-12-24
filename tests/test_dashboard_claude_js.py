"""What the dashboard says about the Claude subscription."""

import re
from pathlib import Path

from tests.test_project_voice_js import run

JS = Path(__file__).resolve().parents[1] / "static" / "js"


def left(found, now="2026-12-24T13:00:00"):
    texts = [(JS / name).read_text(encoding="utf-8") for name in ("chatgptSubscriptionUsage.js", "dashboardClaude.js")]
    source = "\n".join(re.sub(r"^import .*$", "", text, flags=re.M).replace("export default ", "const _all = ").replace("export ", "") for text in texts)
    return run(f"{source}\nconst now = new Date('{now}');\nconst at = text => new Date(text) / 1000;\n"
               f"console.log(JSON.stringify(readClaude({found}, now)));")


def usage(*windows):
    return f"{{ connected: true, available: true, usage: {{ limits: [{{ limit_id: 'claude', windows: [{', '.join(windows)}] }}] }} }}"


def test_what_is_left_and_when_it_is_full_again():
    assert left(usage("{ name: '5 hours', used_percent: 41.5, resets_at: at('2026-12-24T15:45:00') }",
                      "{ name: 'Week', used_percent: 18, resets_at: at('2026-12-28T09:00:00') }",
                      "{ name: 'Week, Opus', used_percent: 0, resets_at: null }")) == {"left": [
        {"name": "5 hours", "percent": 58, "when": "full again at 15:45"},
        {"name": "This week", "percent": 82, "when": "full again on Monday"},
        {"name": "This week, Opus", "percent": 100, "when": ""}]}  # fmt: skip


def test_nothing_is_shown_without_a_subscription():
    assert left("undefined") is None
    assert left("{ hidden: true }") is None
    assert left("{ connected: false, available: false, reason: 'reauth' }") is None
    assert left("{ connected: true, available: false, reason: 'upstream' }") is None
    assert left("{ connected: true, available: false, reason: 'reauth' }") == {"isSignedOut": True}
