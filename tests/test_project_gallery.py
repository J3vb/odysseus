"""Pictures of projects in the gallery."""
import asyncio
import io
import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

import routes.gallery.gallery_routes as gallery_routes
from core import database
from core.database import GalleryAlbum, GalleryImage
from src.project_threads import gallery
from src.project_threads.store import Store
from tests.helpers.database import disposable_database
from tests.test_project_threads import repo, setup  # noqa: F401


def picture(color="red", size=(4, 3)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "PNG")
    return out.getvalue()


@pytest.fixture
def place(tmp_path, monkeypatch):
    """A store with one project, an empty gallery, and the page of the gallery for the user me."""
    folder = str(tmp_path / "data")
    images = tmp_path / "data" / "gallery"
    with disposable_database(tmp_path) as factory:
        monkeypatch.setattr(database, "SessionLocal", factory)
        monkeypatch.setattr(gallery_routes, "SessionLocal", factory)
        monkeypatch.setattr(gallery_routes, "GALLERY_IMAGE_DIR", tmp_path / "generated")
        monkeypatch.setattr(gallery_routes, "get_current_user", lambda request: "me")
        monkeypatch.setattr(gallery, "PROJECT_THREADS_DIR", folder)
        store = Store(folder)
        store.images, store.gallery = images, factory
        store.project = store.create_project("me", "Tuin", str(tmp_path), "main")
        store.main = store.main_chat(store.project["id"])["id"]
        app = FastAPI()
        app.include_router(gallery_routes.setup_gallery_routes())
        store.page = TestClient(app)
        yield store


def library(store, **query):
    answer = store.page.get("/api/gallery/library", params=query)
    assert answer.status_code == 200
    return answer.json()


def names(store, **query):
    return [item["prompt"] for item in library(store, **query)["items"]]


def test_all_pictures_come_in_once_and_know_their_place(place):
    project = place.project["id"]
    thread = place.create_thread(project, "Schutting kiezen")["id"]
    place.add_sent_picture(project, place.main, "foto.png", picture("red"))
    place.add_picture(project, thread, "ontwerp.png", picture("blue"), "image")
    place.add_document(project, "plannen/kaart.png", "picture", picture("green"))
    place.show_file(project, thread, "tekening.svg", "image", b"<svg/>")
    place.show_file(project, thread, "pagina.html", "page", b"<p>")
    place.add_document(project, "tekst.txt", "text", b"x", "x")
    for _ in range(2):
        shown = library(place)
        assert sorted(item["prompt"] for item in shown["items"]) == ["foto.png", "ontwerp.png", "plannen/kaart.png"]
    assert shown["projects"] == [{"id": project, "name": "Tuin"}]
    made = next(item for item in shown["items"] if item["prompt"] == "ontwerp.png")
    assert (made["project_name"], made["project_thread"], made["project_chat_id"]) == ("Tuin", "Schutting kiezen", thread)
    assert (made["model"], made["width"], made["height"]) == ("project", 4, 3)


def test_the_bytes_are_on_the_disk_once(place):
    file = place.add_sent_picture(place.project["id"], place.main, "foto.png", picture())
    library(place)
    assert (place.images / f"{file['id']}.png").samefile(place.shown_path(file["id"]))


def test_the_other_places_that_open_a_gallery_file_find_it(place, tmp_path, monkeypatch):
    from src.generated_images import resolve_generated_image_path
    from src.tools.image import do_edit_image

    place.add_sent_picture(place.project["id"], place.main, "foto.png", picture())
    item = library(place)["items"][0]
    assert resolve_generated_image_path(item["filename"]) == place.images / item["filename"]
    assert gallery.path_of("../projects.db") is None and gallery.path_of(None) is None
    assert gallery.path_of(f"{'0' * 32}.png") is None
    monkeypatch.setattr("src.constants.GENERATED_IMAGES_DIR", str(tmp_path / "generated"))
    answer = asyncio.run(do_edit_image(json.dumps({"image_id": item["id"], "action": "upscale"}), owner="me"))
    assert answer["exit_code"] == 0 and answer["image_size"] == "8x6"


def test_a_copy_when_a_second_name_is_not_possible(place, monkeypatch):
    def refuse(*args):
        raise OSError("other disk")

    monkeypatch.setattr(gallery.os, "link", refuse)
    file = place.add_sent_picture(place.project["id"], place.main, "foto.png", picture())
    library(place)
    assert (place.images / f"{file['id']}.png").read_bytes() == picture()


def test_a_picture_that_goes_on_to_a_thread_shows_once(place):
    project = place.project["id"]
    thread = place.create_thread(project, "Taak")["id"]
    place.add_sent_picture(project, place.main, "foto.png", picture())
    place.add_sent_picture(project, thread, "foto.png", picture())
    assert names(place) == ["foto.png"]
    assert names(place) == ["foto.png"]


def test_search_and_project_filter(place, tmp_path):
    project = place.project["id"]
    other = place.create_project("me", "Keuken", str(tmp_path), "main")
    thread = place.create_thread(project, "Schutting kiezen")["id"]
    sent = place.add_sent_picture(project, place.main, "a.png", picture("red"))
    place.add_message(place.main, "user", "Dit is de oude kersenboom", {"pictures": [sent]})
    place.add_message(thread, "assistant", "", {"tool_calls": [{"id": "c1", "function": {
        "name": "make_pictures", "arguments": json.dumps({"description": "A wooden fence at sunset"})}}]})
    made = place.add_picture(project, thread, "b.png", picture("blue"), "image")
    place.add_message(thread, "tool", "Made b.png", {"call_id": "c1", "pictures": [made]})
    place.add_sent_picture(other["id"], place.main_chat(other["id"])["id"], "c.png", picture("green"))
    assert library(place, search="kersenboom")["items"][0]["project_text"] == "Dit is de oude kersenboom"
    assert names(place, search="kersenboom") == ["a.png"]
    assert names(place, search="sunset") == ["b.png"]
    assert names(place, search="schutting") == ["b.png"]
    assert names(place, search="keuken") == ["c.png"]
    assert sorted(names(place, project=project)) == ["a.png", "b.png"]


def test_the_message_can_come_after_the_picture(place):
    sent = place.add_sent_picture(place.project["id"], place.main, "a.png", picture())
    library(place)
    place.add_message(place.main, "user", "De kersenboom", {"pictures": [sent]})
    library(place)
    assert names(place, search="kersenboom") == ["a.png"]


def test_a_new_name_of_a_project_or_thread_is_used(place):
    thread = place.create_thread(place.project["id"], "Oud")["id"]
    place.add_picture(place.project["id"], thread, "a.png", picture(), "image")
    library(place)
    place.update_project(place.project["id"], name="Balkon")
    place.mark_chat(thread, title="Nieuw")
    item = library(place)["items"][0]
    assert (item["project_name"], item["project_thread"]) == ("Balkon", "Nieuw")


def test_a_newer_version_takes_the_place_of_the_old_one(place):
    project = place.project["id"]
    place.show_file(project, place.main, "pagina.png", "image", picture("red"))
    first = library(place)["items"][0]
    place.show_file(project, place.main, "pagina.png", "image", picture("blue"))
    second = library(place)["items"]
    assert [item["id"] for item in second] == [first["id"]] and second[0]["filename"] != first["filename"]
    assert [path.name for path in place.images.iterdir()] == [second[0]["filename"]]


@pytest.mark.parametrize("keep", ["favorite", "album", "rotate"])
def test_a_version_that_the_user_did_something_with_stays(place, keep):
    project = place.project["id"]
    place.show_file(project, place.main, "pagina.png", "image", picture("red"))
    item = library(place)["items"][0]
    if keep == "favorite":
        assert place.page.patch(f"/api/gallery/{item['id']}", json={"favorite": True}).status_code == 200
    elif keep == "album":
        with place.gallery() as db:
            db.add(GalleryAlbum(id="a", name="A", owner="me"))
            db.commit()
        assert place.page.patch(f"/api/gallery/{item['id']}", json={"album_id": "a"}).status_code == 200
    else:
        assert place.page.post(f"/api/gallery/{item['id']}/rotate", json={"angle": 90}).status_code == 200
    place.show_file(project, place.main, "pagina.png", "image", picture("blue"))
    assert len(library(place)["items"]) == 2


def test_a_change_in_the_gallery_leaves_the_project_alone(place):
    file = place.add_sent_picture(place.project["id"], place.main, "a.png", picture())
    item = library(place)["items"][0]
    assert place.page.post(f"/api/gallery/{item['id']}/rotate", json={"angle": 90}).json()["width"] == 3
    with open(place.shown_path(file["id"]), "rb") as handle:
        assert handle.read() == picture()
    new = picture("yellow")
    assert place.page.post(f"/api/gallery/{item['id']}/replace", files={"image": ("a.png", new)}).status_code == 200
    with open(place.shown_path(file["id"]), "rb") as handle:
        assert handle.read() == picture()
    assert (place.images / item["filename"]).read_bytes() == new
    assert [path.name for path in place.images.iterdir()] == [item["filename"]]


def test_deleted_in_the_gallery_stays_in_the_project_and_does_not_come_back(place):
    file = place.add_sent_picture(place.project["id"], place.main, "a.png", picture())
    item = library(place)["items"][0]
    assert place.page.delete(f"/api/gallery/{item['id']}").status_code == 200
    assert names(place) == [] and not list(place.images.iterdir())
    with open(place.shown_path(file["id"]), "rb") as handle:
        assert handle.read() == picture()


def test_an_emptied_gallery_stays_empty(place, monkeypatch):
    from routes.admin_wipe import admin_wipe_routes

    monkeypatch.setattr(admin_wipe_routes, "SessionLocal", place.gallery)
    monkeypatch.setattr(admin_wipe_routes, "require_admin", lambda request: None)
    monkeypatch.setattr(admin_wipe_routes, "_rmtree_quiet", lambda path: None)
    place.add_sent_picture(place.project["id"], place.main, "a.png", picture("red"))
    library(place)
    place.add_sent_picture(place.project["id"], place.main, "b.png", picture("blue"))
    app = FastAPI()
    app.include_router(admin_wipe_routes.setup_admin_wipe_routes(session_manager=None))
    assert TestClient(app).delete("/api/admin/wipe/gallery").json()["count"] == 2
    assert names(place) == [] and not list(place.images.iterdir())


def test_pictures_stay_when_the_thread_or_project_is_deleted(place, setup, monkeypatch):  # noqa: F811
    runner, project, _ = setup
    assert runner.store.folder == place.folder
    thread = runner.store.create_thread(project["id"], "Weg")["id"]
    runner.store.add_picture(project["id"], thread, "a.png", picture("red"), "image")
    runner.store.add_sent_picture(project["id"], runner.store.main_chat(project["id"])["id"], "b.png", picture("blue"))
    asyncio.run(runner.delete_thread(project, thread))
    asyncio.run(runner.delete_project(project))
    items = {item["prompt"]: item for item in library(place)["items"]}
    assert set(items) == {"a.png", "b.png"}
    assert (items["a.png"]["project_name"], items["a.png"]["project_thread"]) == ("Test", "Weg")
    assert (place.images / items["a.png"]["filename"]).read_bytes() == picture("red")


def test_somebody_else_does_not_see_them(place, tmp_path):
    other = place.create_project("you", "Geheim", str(tmp_path), "main")
    place.add_sent_picture(other["id"], place.main_chat(other["id"])["id"], "a.png", picture())
    shown = library(place)
    assert shown["items"] == [] and shown["projects"] == []


def test_the_gallery_opens_when_the_projects_cannot_be_read(place):
    with open(f"{place.folder}/projects.db", "wb") as handle:
        handle.write(b"broken" * 1000)
    assert names(place) == []


def test_an_older_gallery_gets_the_new_columns(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE gallery_images (id TEXT PRIMARY KEY, filename TEXT)")
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{path}")
    for _ in range(2):
        database._migrate_add_gallery_project_columns()
    with sqlite3.connect(path) as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(gallery_images)")}
    assert {name for name in GalleryImage.__table__.columns.keys() if name.startswith("project_")} <= columns
