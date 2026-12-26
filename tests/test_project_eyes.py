"""Eyes for a thread: its model looks at a picture in its own copy of the code, with a stand-in for the model."""
import base64
import io
import os
import struct
import time
import zlib

import pytest
from PIL import Image

from src.project_threads import gallery, models, tools
from src.project_threads.git_ops import Git
from src.project_threads.store import KEEP_SEEN
from src.project_threads.tools import FileTools, ToolError
from tests.test_project_threads import FakeModel, call, git, repo, settle, setup  # noqa: F401

PNG = b"\x89PNG\r\n\x1a\n"


def picture(colour="white", kind="PNG", size=(8, 6)):
    """A real picture: the model server refuses a whole question for one that it cannot open."""
    content = io.BytesIO()
    Image.new("RGB", size, colour).save(content, kind)
    return content.getvalue()


SCREEN = picture()


def look(path="screen.png"):
    return call("look_at_picture", path=path)


def put(repo, name, content):
    """A file that is in the code of the project, so every thread has it in its copy."""
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_bytes(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"add {name}")


async def run(setup, *steps, **start):
    runner, project, fake = setup
    fake.script["thread"] = [*steps]
    chat_id = runner.start_thread(project, "Look", "look at the page", **start)["id"]
    await settle(runner)
    return runner.store.get_chat(chat_id), runner.store.list_messages(chat_id)


def parts_of(messages):
    """The parts of the messages that carry a picture, as the model gets them."""
    return [part for message in messages if isinstance(message["content"], list) for part in message["content"]]


@pytest.mark.asyncio
async def test_the_model_of_a_thread_sees_a_picture_from_its_copy(setup, repo):
    runner, project, fake = setup
    put(repo, "shots/screen.png", SCREEN)
    chat, messages = await run(setup, [look("shots/screen.png")], [{"delta": "The button sits right of the title."}])
    assert chat["status"] == "done"
    looked = next(message for message in messages if message["meta"].get("name") == "look_at_picture")
    assert looked["meta"]["ok"] and looked["content"] == "shots/screen.png follows right after this, as a picture."
    # The model and the user read the name of the file in the code.
    assert [picture["name"] for picture in looked["meta"]["pictures"]] == ["shots/screen.png"]
    assert "look_at_picture" in fake.requests[0][2]
    # The first call has no picture yet, the second one has it right after the answer of the tool.
    assert not parts_of(fake.requests[0][1])
    after = fake.requests[1][1]
    place = next(index for index, message in enumerate(after) if message["role"] == "tool")
    assert after[place + 1]["role"] == "user"
    text, picture = after[place + 1]["content"]
    assert text["text"] == ("[The picture that you asked to look at. This is not a message from the user.]\n"
                            "[Picture: shots/screen.png]")
    assert picture == {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(SCREEN).decode()}}
    kept = runner.store.list_shown_files(project["id"])
    assert [(item["kind"], item["name"], item["id"]) for item in kept] == [("seen", "screen.png", looked["meta"]["pictures"][0]["id"])]
    # Looking changes nothing in the code.
    assert chat["head_commit"] == chat["base_commit"]


@pytest.mark.asyncio
async def test_a_jpg_is_seen_as_a_jpg(setup, repo):
    _, _, fake = setup
    put(repo, "photo.JPG", picture("red", "JPEG"))
    _, messages = await run(setup, [look("photo.JPG")], [{"delta": "Done"}])
    assert messages[-2]["meta"]["ok"]
    assert parts_of(fake.requests[1][1])[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


@pytest.mark.asyncio
async def test_before_and_after_a_change_are_both_seen(setup, repo):
    runner, project, fake = setup
    before, after = picture("black"), picture("white")
    put(repo, "screen.png", before)

    def change(messages):
        # What a command does in a real thread: a new screenshot over the old file.
        chat = runner.store.list_chats(project["id"])[-1]
        with open(os.path.join(runner.clone_path(chat), "screen.png"), "wb") as file:
            file.write(after)
        return [look()]

    _, messages = await run(setup, [look()], change, [{"delta": "Now it is right."}])
    looks = [message["meta"]["pictures"][0] for message in messages if message["meta"].get("name") == "look_at_picture"]
    assert [picture["name"] for picture in looks] == ["screen.png", "screen.png"]
    assert len({picture["id"] for picture in looks}) == 2
    seen = [part["image_url"]["url"] for part in parts_of(fake.requests[2][1]) if part["type"] == "image_url"]
    assert [base64.b64decode(url.split(",")[1]) for url in seen] == [before, after]
    assert sorted(item["name"] for item in runner.store.list_shown_files(project["id"])) == ["screen 2.png", "screen.png"]


@pytest.mark.asyncio
async def test_a_model_without_eyes_does_not_get_the_tool(setup, repo):
    runner, project, fake = setup
    runner._resolve_model = lambda owner, endpoint, model: models.ModelTarget("http://local", "m", {}, sees=False)
    put(repo, "screen.png", SCREEN)
    chat, messages = await run(setup, [look()], [{"delta": "I could not look."}])
    assert "look_at_picture" not in fake.requests[0][2] and "read_file" in fake.requests[0][2]
    # A model that asks for it anyway is told why not, and nothing is kept.
    assert not messages[-2]["meta"]["ok"] and "cannot see pictures now" in messages[-2]["content"]
    assert "pictures" not in messages[-2]["meta"] and not runner.store.list_shown_files(project["id"])
    assert chat["status"] == "done"


@pytest.mark.asyncio
async def test_a_server_that_just_refused_pictures_is_not_asked_again(setup, repo):
    runner, project, fake = setup
    put(repo, "screen.png", SCREEN)
    runner._blind[("http://local", "m")] = time.monotonic()
    _, messages = await run(setup, [look()], [{"delta": "I go on without it."}])
    # The list of tools stays the same, else a local model would read the whole chat again.
    assert "look_at_picture" in fake.requests[0][2]
    assert not messages[-2]["meta"]["ok"] and "cannot see pictures now" in messages[-2]["content"]
    assert not parts_of(fake.requests[1][1])


@pytest.mark.asyncio
async def test_the_main_chat_has_no_eyes_for_the_code(setup, repo):
    runner, project, fake = setup
    put(repo, "screen.png", SCREEN)
    fake.script["main"] = [[look()], [{"delta": "Only a thread can."}]]
    runner.send(runner.store.main_chat(project["id"])["id"], "look at screen.png")
    await settle(runner)
    messages = runner.store.list_messages(runner.store.main_chat(project["id"])["id"])
    assert "look_at_picture" not in fake.requests[0][2]
    assert not messages[-2]["meta"]["ok"] and "pictures" not in messages[-2]["meta"]


@pytest.fixture
def files(repo, tmp_path):
    return FileTools(str(repo), Git(str(tmp_path / "g")), writable=True)


@pytest.mark.parametrize("name, content, why", [
    ("missing.png", None, "missing.png does not exist"),
    ("drawing.svg", b"<svg/>", "is text, not a picture. Read it with read_file"),
    ("page.html", b"<p>hi</p>", "is text, not a picture"),
    ("notes.txt", b"hello", "Only .png and .jpg pictures can be looked at"),
    ("movie.gif", b"GIF89a", "Only .png and .jpg pictures can be looked at"),
    ("fake.png", b"this is text", "fake.png is not a .png or .jpg picture inside"),
    ("empty.jpg", b"", "empty.jpg is not a .png or .jpg picture inside"),
    # These begin as a picture and cannot be opened. One of them in a chat would stop every later step of it.
    ("start.png", PNG + b"and then something else", "start.png cannot be opened as a picture. It is damaged or not complete"),
    ("half.png", picture(size=(200, 100))[:150], "half.png cannot be opened as a picture"),
    ("half.jpg", picture("red", "JPEG", (200, 100))[:300], "half.jpg cannot be opened as a picture"),
])
def test_what_is_not_a_picture_is_refused_with_the_reason(files, repo, name, content, why):
    if content is not None:
        (repo / name).write_bytes(content)
    with pytest.raises(ToolError, match=why):
        files.load_picture(name)


@pytest.mark.parametrize("path", ["../outside.png", "/etc/passwd.png", ".git/screen.png", ".env.png", "", 7, None])
def test_only_pictures_in_the_own_copy_can_be_looked_at(files, repo, tmp_path, path):
    (tmp_path / "outside.png").write_bytes(SCREEN)
    with pytest.raises((ToolError, ValueError)):
        files.load_picture(path)


def test_a_link_to_a_picture_outside_the_copy_is_refused(files, repo, tmp_path):
    (tmp_path / "secret.png").write_bytes(SCREEN)
    os.symlink(tmp_path / "secret.png", repo / "inside.png")
    with pytest.raises((ToolError, ValueError)):
        files.load_picture("inside.png")


def test_a_picture_that_is_too_large_is_refused_without_reading_all_of_it(files, repo, monkeypatch):
    monkeypatch.setattr(tools, "_MAX_SEEN_BYTES", 1_000_000)
    (repo / "large.png").write_bytes(SCREEN + b"x" * 1_000_000)
    (repo / "fits.png").write_bytes(SCREEN + b"x" * (1_000_000 - len(SCREEN)))
    with pytest.raises(ToolError, match="large.png is too large to look at, the most is 1 MB"):
        files.load_picture("large.png")
    assert files.load_picture("fits.png")[0] == "fits.png"


def test_a_picture_of_too_many_pixels_is_refused_before_it_is_opened(files, repo, monkeypatch):
    monkeypatch.setattr(tools, "_MAX_SEEN_PIXELS", 20_000)
    (repo / "wide.png").write_bytes(picture(size=(201, 100)))
    (repo / "fits.png").write_bytes(picture(size=(200, 100)))
    opened = []
    monkeypatch.setattr(Image.Image, "load", lambda image: opened.append(image.size))
    with pytest.raises(ToolError, match="wide.png is 201 by 100 pixels. That is too large to look at"):
        files.load_picture("wide.png")
    assert opened == []
    assert files.load_picture("fits.png")[0] == "fits.png" and set(opened) == {(200, 100)}


def test_a_small_file_that_says_it_is_a_giant_picture_is_refused(files, repo):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    # 400 million pixels in a file of 60 bytes. Opening it for real would take more than a gigabyte.
    giant = PNG + chunk(b"IHDR", struct.pack(">IIBBBBB", 20_000, 20_000, 8, 0, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")
    (repo / "giant.png").write_bytes(giant)
    with pytest.raises(ToolError, match="giant.png (has too many pixels to look at|is 20000 by 20000 pixels)"):
        files.load_picture("giant.png")


@pytest.mark.asyncio
async def test_a_refused_look_is_an_error_for_the_model_and_the_thread_goes_on(setup, repo):
    runner, project, fake = setup
    put(repo, "drawing.svg", b"<svg/>")
    put(repo, "half.png", picture(size=(200, 100))[:150])
    chat, messages = await run(setup, [look("drawing.svg")], [look("../outside.png")], [look("")], [look("half.png")], [{"delta": "Done"}])
    answers = [message for message in messages if message["role"] == "tool"]
    assert [message["meta"]["ok"] for message in answers] == [False, False, False, False]
    assert answers[0]["content"].startswith("Error: drawing.svg is text, not a picture")
    assert answers[3]["content"].startswith("Error: half.png cannot be opened as a picture")
    # No picture came into the chat, so the model server gets none that it would refuse.
    assert not any(parts_of(request[1]) for request in fake.requests)
    assert chat["status"] == "done" and not runner.store.list_shown_files(project["id"])


# What is kept

def a_thread(setup):
    runner, project, _ = setup
    return runner.store.create_thread(project["id"], "T")["id"]


def test_only_the_newest_looks_are_kept(setup):
    runner, project, _ = setup
    store, chat = runner.store, a_thread(setup)
    kept = [store.add_seen_picture(project["id"], chat, "screen.png", PNG + str(number).encode()) for number in range(KEEP_SEEN + 3)]
    now = store.list_shown_files(project["id"])
    assert len(now) == KEEP_SEEN and {item["kind"] for item in now} == {"seen"}
    assert {item["id"] for item in now} == {item["id"] for item in kept[3:]}
    assert [os.path.isfile(store.shown_path(item["id"])) for item in kept] == [False] * 3 + [True] * KEEP_SEEN
    # A picture that the user sent and one that the thread showed do not count, and they stay.
    sent = store.add_sent_picture(project["id"], chat, "mine.png", PNG)
    store.show_file(project["id"], chat, "result.png", "image", PNG)
    store.add_seen_picture(project["id"], chat, "screen.png", PNG + b"last")
    kinds = [item["kind"] for item in store.list_shown_files(project["id"])]
    assert (kinds.count("seen"), kinds.count("sent"), kinds.count("image")) == (KEEP_SEEN, 1, 1)
    assert os.path.isfile(store.shown_path(sent["id"]))


@pytest.mark.parametrize("first", ["sent", "seen"])
def test_showing_a_file_keeps_another_picture_with_that_name(setup, first):
    # This stopped a thread with an error of the database: a chat has one file per name.
    runner, project, _ = setup
    store, chat = runner.store, a_thread(setup)
    add = store.add_sent_picture if first == "sent" else store.add_seen_picture
    other = add(project["id"], chat, "screen.png", PNG + b"other")
    store.show_file(project["id"], chat, "screen.png", "image", PNG + b"shown")
    now = {item["name"]: item for item in store.list_shown_files(project["id"])}
    assert {name: item["kind"] for name, item in now.items()} == {"screen.png": "image", "screen 2.png": first}
    assert now["screen 2.png"]["id"] == other["id"]
    with open(store.shown_path(other["id"]), "rb") as file:
        assert file.read() == PNG + b"other"
    # Showing it again still replaces what the chat showed before, and only that.
    store.show_file(project["id"], chat, "screen.png", "image", PNG + b"shown again")
    again = {item["name"]: item for item in store.list_shown_files(project["id"])}
    assert sorted(again) == ["screen 2.png", "screen.png"] and again["screen.png"]["id"] != now["screen.png"]["id"]
    assert not os.path.exists(store.shown_path(now["screen.png"]["id"]))


@pytest.mark.asyncio
async def test_a_thread_shows_a_file_with_the_name_of_a_picture_of_the_user(setup, repo):
    runner, project, fake = setup
    put(repo, "screen.png", SCREEN)
    chat, messages = await run(setup, [look()], [call("show_file", name="screen.png", path="screen.png")], [{"delta": "Done"}],
                               pictures=[("screen.png", PNG + b"from the user")])
    assert (chat["status"], chat["error"]) == ("done", "")
    assert [message["meta"]["ok"] for message in messages if message["role"] == "tool"] == [True, True]
    kinds = {item["name"]: item["kind"] for item in runner.store.list_shown_files(project["id"])}
    assert kinds == {"screen.png": "image", "screen 2.png": "seen", "screen 3.png": "sent"}
    # The model still sees both pictures: they go by their number, not by their name.
    assert sum(part["type"] == "image_url" for part in parts_of(fake.requests[2][1])) == 2


@pytest.mark.asyncio
async def test_what_the_model_looked_at_is_not_shown_as_made_by_the_thread(setup, repo):
    runner, project, _ = setup
    put(repo, "screen.png", SCREEN)
    chat, _ = await run(setup, [look()], [{"delta": "Done"}])
    # The checker gets what the thread showed the user. A look can be from before the last change.
    text, pictures = runner.done_check._shown(project, chat, runner.clone_path(chat), "HEAD")
    assert (text, pictures) == ("", [])
    with runner.store._db() as db:
        assert db.execute("SELECT COUNT(*) FROM shown_files").fetchone()[0] == 1
        assert not db.execute(gallery._PICTURES).fetchall()
