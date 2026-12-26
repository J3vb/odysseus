"""Projects: text that a model wrote never makes the browser fetch an address by itself.

Such an address can carry a key to someone else, without a click. This runs the real page code in a real browser.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent
_SCRIPT = r'''
const { chromium } = require('playwright');
const PIXEL = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    const fetched = [];
    await context.route(url => url.hostname === 'leak.example', route => {
      fetched.push(route.request().url());
      route.fulfill({ status: 200, contentType: 'image/png', body: PIXEL });
    });
    await page.goto(process.env.ODYSSEUS_TEST_STATIC_ORIGIN + '/static/js/documentStats.js');
    await page.setContent('<div id="toast"></div><div id="sidebar"></div><div id="out"></div>');
    const result = {};
    for (const [name, text] of Object.entries(JSON.parse(process.env.ODYSSEUS_TEXTS))) {
      const before = fetched.length;
      const html = await page.evaluate(async text => {
        const { markdown } = await import('/static/js/projects.js');
        const node = markdown(text);
        document.getElementById('out').replaceChildren(node);
        await new Promise(done => setTimeout(done, 300));
        return node.innerHTML;
      }, text);
      result[name] = { html, fetched: fetched.slice(before) };
    }
    console.log(JSON.stringify(result));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exit(1); });
'''
OUT = "https://leak.example/"
# Every way that was found to load an address without a click, and a few that the page already stopped.
LOADING = {
    "image": f"![x]({OUT}1)",
    "raw image": f'text <img src="{OUT}2"> text',
    "image with other sizes only": f'<a href="#a"><img srcset="{OUT}3 1x">x</a>',
    "old name of an image": f'<a href="#a"><image src="{OUT}4">x</a>',
    "picture": f'<a href="#a"><picture><source srcset="{OUT}5"><img src="{OUT}5b"></picture></a>',
    "button that is a picture": f'<details><summary>more <input type="image" src="{OUT}6"></summary>inside</details>',
    "button that is a picture, in a link": f'ok <a href="#a"><input type="image" src="{OUT}7"></a>',
    "first picture of a video": f'<a href="#a">x <video poster="{OUT}8"></video></a>',
    "first picture of a video, in a summary": f'<details><summary><video poster="{OUT}9"></video>more</summary>x</details>',
    "video": f'<a href="#a"><video src="{OUT}10" autoplay muted preload="auto"></video>x</a>',
    "video with a source": f'<a href="#a"><video autoplay muted><source src="{OUT}11"></video>x</a>',
    "sound": f'<details><summary><audio src="{OUT}12" autoplay></audio>x</summary>y</details>',
    "background of a table": f'<a href="#a"><table background="{OUT}13"><tr><td>x</td></tr></table></a>',
    "background of a cell": f'<details><summary>t</summary><table><tr><td background="{OUT}14">x</td></tr></table></details>',
    "style": f'see <a href="#a" style="background-image:url({OUT}15)">here</a>',
    "style on a summary": f'<details><summary style="background:url({OUT}16)">more</summary>inside</details>',
    "style in a closed part": f'<details><summary>more</summary><div style="background:url({OUT}17)">inside</div></details>',
    "style with the address written in codes": 'see <a href="#a" style="background-image:url(\\68ttps:\\2f\\2fleak.example/18)">here</a>',
    "style with the word url written in codes": f'<a href="#a" style="background:\\75 rl({OUT}19)">x</a>',
    "style without the word url": f"<a href=\"#a\" style=\"background-image:image-set('{OUT}20' 1x)\">x</a>",
    "style with a value of its own": f'<a href="#a" style="--x:url({OUT}21);background:var(--x)">x</a>',
    "style like that of an emoji": f"<details><summary><span class=\"emoji\" style=\"--em:url('{OUT}22')\"></span>x</summary>y</details>",
    "list sign": f'<a href="#a" style="display:list-item;list-style-image:url({OUT}23)">x</a>',
    "frame": f'<a href="#a"><iframe src="{OUT}24"></iframe>x</a>',
    "object": f'<a href="#a"><object data="{OUT}25"></object><embed src="{OUT}25b">x</a>',
    "loading ahead": f'<a href="#a"><link rel="prefetch" href="{OUT}26">x</a>',
    "drawing with a picture in it": f'```svg\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><image href="{OUT}27" width="9" height="9"/></svg>\n```',
    "drawing with a style in it": f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 9 9"><style>@import url({OUT}28);</style><rect width="9" height="9"/></svg>',
    # A slow check of this one would hang the page.
    "long style": f'<a href="#a" style="{"aaaaaa:" * 60}url({OUT}30)">x</a>',
    "one hidden in a normal answer": ("The tests pass. I changed `app.py` and added a test.\n\n<details><summary>Details"
                                      f'<input type="image" src="{OUT}29" style="width:0;height:0"></summary>Nothing more.</details>'),
}
NORMAL = {
    "words": "# Title\n\nSome **bold** and *italic* text, ~~old~~ new.\n\n- one\n  - inside\n\n1. first\n2. second\n\n> said\n\n---",
    "table": "| a | b |\n|---|---|\n| 1 | 2 |",
    "code": 'Here:\n\n```python\nprint("hi")\n```\n\nand `inline`.',
    "links": 'See [the docs](https://docs.python.org/3/), https://example.org/page and <a href="https://example.org/x">this</a>.',
    "emoji": "Done :tada:",
    "closed part": "<details><summary>More</summary>\n\nInside **text**.\n\n</details>",
    "drawing": '```svg\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><title>A box</title><rect width="100" height="50" fill="teal"/></svg>\n```',
}


@pytest.fixture(scope="module")
def shown():
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    result = subprocess.run(["node", "-e", _SCRIPT], cwd=_REPO, capture_output=True, text=True, timeout=180,
                            env={**os.environ, "ODYSSEUS_TEXTS": json.dumps({**LOADING, **NORMAL})})
    if "Cannot find module 'playwright'" in result.stderr:
        pytest.skip("playwright is not installed")
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.mark.parametrize("name", LOADING)
def test_text_of_a_model_loads_nothing_by_itself(shown, name):
    assert shown[name]["fetched"] == [], shown[name]["html"]


def test_an_image_becomes_a_link(shown):
    html = shown["image"]["html"]
    assert f'<a href="{OUT}1" target="_blank" rel="noopener noreferrer"' in html and ">x</a>" in html and "<img" not in html


def test_normal_text_keeps_its_looks(shown):
    """What markdown.js writes itself has to stay: the styles of a table and an emoji, the buttons of code and a drawing."""
    assert all(not shown[name]["fetched"] for name in NORMAL)
    for part in ("<h1", "<strong>bold</strong>", "<em>italic</em>", "<del>old</del>", "<blockquote", "<hr"):
        assert part in shown["words"]["html"], part
    assert shown["table"]["html"].count('style="padding: 8px; text-align: left; border-bottom: 1px solid var(--border);"') == 4
    assert 'class="language-python"' in shown["code"]["html"] and "<svg" in shown["code"]["html"]
    assert shown["links"]["html"].count("<a ") == 3 and 'href="https://example.org/x"' in shown["links"]["html"]
    assert "style=\"--em:url('/api/emoji/1f389.svg')\"" in shown["emoji"]["html"]
    assert "<details><summary>More</summary>" in shown["closed part"]["html"]
    drawing = shown["drawing"]["html"]
    assert 'class="chat-svg-preview" sandbox=""' in drawing and "srcdoc=" in drawing and "default-src 'none'" in drawing
