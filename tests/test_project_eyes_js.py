"""What the screen shows when the model of a thread looked at a picture itself."""

from tests.test_project_threads_js import screen

LOOKS = """
_files = [
  { id: 31, chat_id: 'work', name: 'screen 2.png', kind: 'seen', created_at: 1 },
  { id: 32, chat_id: 'work', name: 'photo.png', kind: 'sent', created_at: 1 },
  { id: 33, chat_id: 'work', name: 'result.png', kind: 'image', created_at: 1 },
];
// Nothing is fetched here, the small picture stays empty.
globalThis.fetch = () => new Promise(() => {});
const call = (id, path) => [id, { function: { name: 'look_at_picture', arguments: JSON.stringify({ path }) } }];
const calls = new Map([call('c1', 'shots/screen.png'), call('c2', 'shots/after.png'), call('c3', 'notes.txt')]);
const look = (id, call_id, ok, pictures) => ({ id, content: '', meta: { name: 'look_at_picture', ok, call_id, pictures } });
const first = look(1, 'c1', true, [{ id: 31, name: 'shots/screen.png' }]);
// The kept copy of this one is gone, because only the newest looks are kept.
const second = look(2, 'c2', true, [{ id: 99, name: 'shots/after.png' }]);
const refused = look(3, 'c3', false);
"""


def test_a_look_is_a_line_in_the_steps():
    found = screen(LOOKS + """
        const lines = tools => actionLines(tools, calls).map(line => [line.text, line.status]);
        return [lines([first]), lines([first, second]), lines([refused]), lines([first, refused])];""")
    assert found == [[["Looked at shots/screen.png", "done"]], [["Looked at 2 pictures", "done"]], [],
                     [["Looked at shots/screen.png", "done"]]]


def test_a_picture_that_was_looked_at_is_shown_small_under_the_steps():
    found = screen(LOOKS + """
        const other = { ...first, meta: { ...first.meta, name: 'show_file' } };
        const card = seenCard(seenBy(first)[0]);
        return {
          seen: [first, second, refused, other].map(message => seenBy(message).map(item => [item.file.id, item.name])),
          card: [card.tagName, card.className, card.attributes.title, texts(card, 'projects-card-name')],
          small: card.all(node => node.classList.contains('projects-preview')).map(node => node.className),
        };""")
    assert found["seen"] == [[[31, "shots/screen.png"]], [], [], []]
    # The card says what happened, with the name of the file in the code and not that of the kept copy.
    assert found["card"] == ["button", "projects-card is-seen", "The model looked at shots/screen.png", ["Looked at screen.png"]]
    assert found["small"] == ["projects-preview is-image is-small"]


def test_a_picture_that_was_looked_at_is_not_a_file_that_the_thread_made():
    found = screen(LOOKS + """
        const shown = { id: 4, content: '', meta: { name: 'show_file', ok: true, call_id: 's' } };
        const by = name => shownBy(shown, { function: { arguments: JSON.stringify({ name }) } }, 'work')?.id ?? null;
        return [madeFiles().map(file => file.name), by('result.png'), by('screen 2.png'), by('photo.png')];""")
    assert found == [["result.png"], 33, None, None]
