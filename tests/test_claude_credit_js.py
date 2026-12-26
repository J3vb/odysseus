"""The API credit on the screen: the short line in the Usage panel and on the dashboard.

The pure parts of static/js/claudeCredit.js and static/js/dashboardCredit.js run in node,
like the other front-end logic tests. `now` is fixed so the texts stay the same.
"""

import re
from pathlib import Path

from tests.test_project_voice_js import run

JS = Path(__file__).resolve().parents[1] / "static" / "js"
NOW = "2026-12-26T12:00:00Z"

OK = ("{ status: 'ok', monthly: 200, used: 8.19, remaining: 191.81, estimated: true, currency: 'USD',"
      " expires_at: '2027-01-17T05:47:00Z', renewed: false }")

# The no-key message of the backend, which names both kinds of admin key (docs, 2026-12-26).
NO_KEY_TEXT = ("Add the Anthropic admin key to see the credit. Use a Console Admin key, or a "
               "service account key with the admin role.")
NO_KEY = "{ status: 'no_key', message: '%s' }" % NO_KEY_TEXT


def _credit_source():
    return (JS / "claudeCredit.js").read_text(encoding="utf-8").replace("export ", "")


def credit(expression, payload=OK):
    source = _credit_source()
    return run(f"{source}\nconst now = new Date('{NOW}');\n"
               f"console.log(JSON.stringify({expression}));")


def test_the_line_is_short_and_shows_used_left_and_expiry():
    assert credit(f"creditLine(creditViewModel({OK}, now))") == (
        "API credit: $8.19 used of $200.00 · ~$191.81 left (estimate) · expires Jan 17 · 22 days left")


def test_without_a_key_the_same_calm_message_as_the_dashboard():
    assert credit(f"creditLine(creditViewModel({NO_KEY}, now))") == (
        "API credit: " + NO_KEY_TEXT)


def test_an_error_stays_a_calm_sentence_without_numbers():
    payload = "{ status: 'error', message: 'Anthropic does not answer. Try again later.' }"
    assert credit(f"creditLine(creditViewModel({payload}, now))") == (
        "API credit: Anthropic does not answer. Try again later.")
    assert credit("creditLine(creditViewModel(undefined, now))") == "API credit: not available right now"


def test_the_view_model_never_invents_numbers():
    view = credit(f"creditViewModel({{ status: 'ok', used: 'veul', expires_at: 'gisteren' }}, now)")
    assert view["used"] is None and view["daysLabel"] == "" and view["expires"] == ""
    assert view["status"] == "ok" and view["estimated"] is True  # an estimate unless said otherwise


def test_the_days_are_calendar_days_at_every_hour():
    """The credit ends on January 17 at 06:47 in the Netherlands. The hour of looking must not matter."""
    moments = {
        "2026-12-26T00:05:00+01:00": "22 days left",
        "2026-12-26T01:00:00+01:00": "22 days left",
        "2026-12-26T12:00:00+01:00": "22 days left",
        "2026-12-26T23:55:00+01:00": "22 days left",
        "2027-01-16T01:00:00+01:00": "1 day left",
        "2027-01-16T23:00:00+01:00": "1 day left",
        "2027-01-17T00:05:00+01:00": "due today",
        "2027-01-17T06:00:00+01:00": "due today",
    }
    found = run(f"""process.env.TZ = 'Europe/Amsterdam';
      {_credit_source()}
      const label = now => creditViewModel({OK}, new Date(now)).daysLabel;
      console.log(JSON.stringify({list(moments)}.map(label)));""")
    assert dict(zip(moments, found)) == moments


def test_save_sends_the_settings_once_after_closing_and_opening_the_form():
    """The real showCredit, with a small stand-in for the page."""
    source = (JS / "claudeSubscription.js").read_text(encoding="utf-8")
    show = source[source.index("async function showCredit("):source.index("export function wireClaudeControls(")]
    found = run(f"""
      {_credit_source()}
      const calls = [];
      const _creditCall = async (path, options = {{}}) => {{ calls.push(`${{options.method || 'GET'}} ${{path}}`); return {{}}; }};
      const node = () => ({{
        hidden: false, disabled: false, value: '', textContent: '', childElementCount: 0, clicks: [],
        set innerHTML(html) {{ this.childElementCount = html ? 1 : 0; }},
        setAttribute() {{}}, append(...kids) {{ this.kids = kids; }},
        replaceChildren() {{ this.childElementCount = 0; }},
        addEventListener(_, listener) {{ this.clicks.push(listener); }},
        querySelector() {{ return form; }},
      }});
      const save = node(), field = node(), form = node();
      form.querySelector = selector => selector === '[data-credit-save]' ? save : field;
      const made = [];
      const _make = tag => {{ const one = node(); made.push([tag, one]); return one; }};
      const click = async one => {{ if (!one.disabled) await Promise.all(one.clicks.map(listener => listener())); }};
      {show}
      (async () => {{
        await showCredit(node());
        const toggle = made.find(([tag]) => tag === 'button')[1];
        const place = made.at(-1)[1];
        const open = [];
        for (let i = 0; i < 3; i += 1) {{ await click(toggle); open.push(!place.hidden); }}
        await click(save);
        console.log(JSON.stringify({{ open, closed: place.hidden, posts: calls.filter(one => one === 'POST /settings').length }}));
      }})();""")
    assert found == {"open": [True, False, True], "closed": True, "posts": 1}


def _show_credit_with_status(status):
    """The real showCredit with a stand-in for the page; the credit answer carries `status`."""
    source = (JS / "claudeSubscription.js").read_text(encoding="utf-8")
    show = source[source.index("async function showCredit("):source.index("export function wireClaudeControls(")]
    return run(f"""
      const status = '{status}';
      {_credit_source()}
      const calls = [];
      const _creditCall = async (path, options = {{}}) => {{
        calls.push(`${{options.method || 'GET'}} ${{path}}`);
        return path === '' ? {{ status, message: 'm' }} : {{}};
      }};
      const node = () => ({{
        hidden: false, disabled: false, value: '', textContent: '', childElementCount: 0, clicks: [],
        set innerHTML(html) {{ this.childElementCount = html ? 1 : 0; }},
        setAttribute() {{}}, append(...kids) {{ this.kids = kids; }},
        replaceChildren() {{ this.childElementCount = 0; }},
        addEventListener(_, listener) {{ this.clicks.push(listener); }},
        querySelector() {{ return form; }},
      }});
      const save = node(), field = node(), form = node();
      form.querySelector = selector => selector === '[data-credit-save]' ? save : field;
      const made = [];
      const _make = (tag, cls, text) => {{ const one = node(); one.text = text; made.push([tag, one]); return one; }};
      const click = async one => {{ if (!one.disabled) await Promise.all(one.clicks.map(listener => listener())); }};
      {show}
      (async () => {{
        await showCredit(node());
        const openBtn = made.find(([tag, one]) => tag === 'button' && one.text === 'Open Credit settings')[1];
        const formPlace = made.at(-1)[1];
        const shown = !openBtn.hidden;
        await click(openBtn);
        console.log(JSON.stringify({{ shown, open: !formPlace.hidden,
                                        settings: calls.filter(one => one === 'GET /settings').length }}));
      }})();""")


def test_the_open_button_shows_only_without_a_key_and_then_opens_the_form():
    """Status no_key: the block gets an "Open Credit settings" button, and clicking it opens the
    same form the "Credit settings" toggle opens. With a key or an error: no extra button."""
    assert _show_credit_with_status("no_key") == {"shown": True, "open": True, "settings": 1}
    assert _show_credit_with_status("ok") == {"shown": False, "open": True, "settings": 1}
    assert _show_credit_with_status("error") == {"shown": False, "open": True, "settings": 1}


def test_the_key_field_names_both_kinds_of_admin_key():
    """Jeroen had no "Admin keys" page: a service account key with the admin role must be welcome too."""
    html = credit("creditSettingsHtml({})")
    assert "Console Admin key" in html and "service account key" in html
    assert "sk-ant-admin01" not in html
    assert "Leave empty to keep" in credit("creditSettingsHtml({ key_set: true })")


def test_the_dashboard_imports_the_settings_path_it_shows():
    """CREDIT_SETTINGS_PATH comes from claudeCredit.js; a missing import is a ReferenceError on the page."""
    dash = (JS / "dashboardCredit.js").read_text(encoding="utf-8")
    assert re.search(r"import \{[^}]*CREDIT_SETTINGS_PATH[^}]*\} from './claudeCredit\.js'", dash)
    assert "export const CREDIT_SETTINGS_PATH" in (JS / "claudeCredit.js").read_text(encoding="utf-8")


def test_money_and_date_are_defensive():
    assert credit("money(8.5)") == "$8.50"
    assert credit("money('12.34')") == "$12.34"
    assert credit("money('veul')") == ""
    assert credit("money(undefined)") == ""
    assert credit("shortDate('2027-01-17T05:47:00Z')") == "Jan 17"
    assert credit("shortDate('')") == "" and credit("shortDate('iets')") == ""


def test_the_bar_is_in_the_style_of_the_subscription_bars():
    html = credit(f"creditBarHtml(creditViewModel({OK}, now))")
    assert 'class="adm-chatgpt-usage-bar adm-chatgpt-usage-ok"' in html
    assert 'role="progressbar"' in html and 'aria-valuenow="96"' in html  # 191.81 of 200
    assert "$8.19 used of $200.00" in html and "expires Jan 17" in html and "22 days left" in html
    assert "~$191.81 left (estimate)" in html
    # Almost empty turns the bar to the warning colours.
    low = credit(f"creditBarHtml(creditViewModel({{ status: 'ok', monthly: 200, used: 195, remaining: 5, estimated: true }}, now))")
    assert "adm-chatgpt-usage-critical" in low and 'aria-valuenow="3"' in low  # 5 of 200 is 2.5, shown as 3


def test_the_bar_without_a_number_stays_the_calm_line():
    assert credit(f"creditBarHtml(creditViewModel({NO_KEY}, now))") == (
        f'<div class="adm-chatgpt-usage-status">API credit: {NO_KEY_TEXT}</div>')
    assert credit(f"creditLeftPercent(creditViewModel({{ status: 'ok', monthly: 0 }}, now))") is None


def test_the_usage_panel_imports_every_credit_function_it_uses():
    """A function that is used but not imported is a ReferenceError on the page. This catches that."""
    sub = (JS / "claudeSubscription.js").read_text(encoding="utf-8")
    credit = (JS / "claudeCredit.js").read_text(encoding="utf-8")
    exported = set(re.findall(r"^export function (\w+)", credit, flags=re.M))
    exported |= set(re.findall(r"^export const (\w+)", credit, flags=re.M))
    imported = set()
    for names in re.findall(r"import \{([^}]*)\} from './claudeCredit\.js'", sub):
        imported |= {name.strip() for name in names.split(",") if name.strip()}
    used = {name for name in exported if re.search(rf"\b{name}\b\s*\(", sub)}
    assert "creditSettingsHtml" in imported  # the "Credit settings" button needs it
    assert used <= imported, f"claudeSubscription.js uses but does not import: {sorted(used - imported)}"


def test_the_dashboard_bar_is_built_like_the_subscription_bar():
    """creditParts of dashboardCredit.js, with a small stand-in for h (node has no DOM)."""
    dash = re.sub(r"^import .*$", "", (JS / "dashboardCredit.js").read_text(encoding="utf-8"), flags=re.M).replace("export ", "")
    script = f"""
      const h = (tag, props, ...children) => {{
        const kids = children.flat().filter(child => child != null && child !== false);
        const node = {{ tag, props: props || {{}}, kids, style: {{}} }};
        if (!kids.length) kids.push({{ style: {{}} }});
        node.firstChild = kids[0];
        return node;
      }};
      const textOf = node => node == null ? '' : typeof node === 'string' ? node : (node.kids || []).map(textOf).join(' ');
      const find = (node, cls) => {{
        if (!node || typeof node !== 'object') return null;
        if (String(node.props.class || '').includes(cls)) return node;
        for (const kid of node.kids || []) {{ const found = find(kid, cls); if (found) return found; }}
        return null;
      }};
      {_credit_source()}
      {dash}
      const parts = creditParts(creditViewModel({OK}, new Date('{NOW}')));
      const reading = find(parts[1], 'dash-reading');
      console.log(JSON.stringify({{
        title: textOf(parts[0]),
        left: textOf(reading).includes('~$191.81 left'),
        estimate: textOf(reading).includes('estimate'),
        used: textOf(reading).includes('$8.19 used of $200.00'),
        expires: textOf(reading).includes('expires Jan 17'),
        days: textOf(reading).includes('22 days left'),
        width: find(reading, 'dash-meter').firstChild.style.width,
        calm: textOf(creditParts(creditViewModel({NO_KEY}))[1]),
        where: creditParts(creditViewModel({NO_KEY})).map(textOf).join(' '),
      }}));"""
    found = run(script)
    assert found["title"] == "API credit"
    assert all(found[key] for key in ("left", "estimate", "used", "expires", "days"))
    assert found["width"] == "96%"  # 191.81 of 200
    assert found["calm"] == NO_KEY_TEXT
    # Without a key the dashboard says where the setting lives, since it has no settings button.
    assert "Settings → Added Models → Claude Subscription → Usage" in found["where"]


def test_the_view_model_carries_a_hint_and_an_estimate():
    view = credit(f"creditViewModel({{ status: 'ok', hint: 'Add a reference date.' }})")
    assert view["hint"] == "Add a reference date." and view["estimated"] is True
    assert credit("creditViewModel({ status: 'ok' }).hint") == ""


def test_the_note_says_it_is_an_estimate_of_api_usage():
    assert credit("CREDIT_NOTE") == "Estimate from API usage. Costs can be a day late."


def dashboard(expression, found):
    """readCredit of dashboardCredit.js, with the credit helpers in front of it."""
    dash = re.sub(r"^import .*$", "", (JS / "dashboardCredit.js").read_text(encoding="utf-8"), flags=re.M).replace("export ", "")
    return run(f"{_credit_source()}\n{dash}\nconsole.log(JSON.stringify({expression}));")


def test_the_dashboard_shows_the_same_line_or_nothing():
    assert dashboard(f"readCredit({NO_KEY}).status", None) == "no_key"
    assert dashboard("readCredit(null)", None) is None
    assert dashboard("readCredit({ hidden: true })", None) is None
    assert dashboard("readCredit({})", None)["status"] == "error"


def test_the_form_sends_only_what_is_filled_in():
    source = _credit_source()
    script = f"""
      const fields = {{
        '[data-credit-field="admin_key"]': {{ value: '' }},
        '[data-credit-field="monthly"]': {{ value: '200' }},
        '[data-credit-field="day"]': {{ value: '17' }},
        '[data-credit-field="start_balance"]': {{ value: '191.81' }},
        '[data-credit-field="since"]': {{ value: '2026-12-26T12:00' }},
        '[data-credit-field="expires"]': {{ value: '2027-01-17T06:47' }},
      }};
      const form = {{ querySelector: sel => fields[sel] }};
      {source}
      console.log(JSON.stringify(creditFormValues(form)));"""
    body = run(script)
    assert "admin_key" not in body  # an empty key field means: keep the key that is there
    assert body["monthly"] == 200 and body["day"] == 17 and body["start_balance"] == 191.81
    assert body["since"].endswith("Z") and body["expires"].endswith("Z")


def test_the_settings_form_never_holds_the_key_itself():
    html = credit("creditSettingsHtml({ key_set: true, monthly: 200, day: 17, start_balance: 191.81 })")
    assert 'type="password"' in html and 'data-credit-field="admin_key"' in html
    assert "sk-ant" not in html and 'value="sk-ant' not in html