"""Projects: the main chat tells the user by itself that a thread is done or got stuck."""
import time

import pytest

from src.project_threads import news
from tests.test_project_threads import call, git, repo, settle, setup  # noqa: F401


def said(text):
    return [{"delta": text}]


def main_of(runner, project):
    return runner.store.main_chat(project["id"])


def answers(runner, project):
    return [message["content"] for message in runner.store.list_messages(main_of(runner, project)["id"])
            if message["role"] == "assistant" and message["content"]]


def later(runner, project):
    """The quiet time after the last report is over."""
    main = main_of(runner, project)
    if main["news_at"]:
        runner.store.mark_chat(main["id"], news_at=time.time() - 60)
    runner.news.look()


async def work(runner, project, fake, *titles):
    fake.script["thread"] += [said(f"Finished {title}.") for title in titles]
    chats = [runner.start_thread(project, title, f"Do {title}", meta={"from": "main"}) for title in titles]
    await settle(runner)
    return chats


@pytest.mark.asyncio
async def test_threads_that_stop_together_share_one_message(setup):  # noqa: F811
    runner, project, fake = setup
    await work(runner, project, fake, "One", "Two")
    runner.news.look()
    assert not runner.is_working(main_of(runner, project)["id"])  # another one can stop in a moment

    fake.script["main"] = [said("One and Two are done.")]
    later(runner, project)
    await settle(runner)
    assert answers(runner, project) == ["One and Two are done."]
    seen = str(fake.requests[-1][1])
    assert "Finished One." in seen and "Finished Two." in seen
    later(runner, project)
    assert not runner.is_working(main_of(runner, project)["id"])


@pytest.mark.asyncio
async def test_a_thread_that_got_stuck_is_told_too(setup):  # noqa: F811
    runner, project, fake = setup
    fake.script["thread"] = [[{"error": "The model server is off"}]]
    runner.start_thread(project, "One", "Do it", meta={"from": "main"})
    await settle(runner)
    fake.script["main"] = [said("One got stuck.")]
    later(runner, project)
    await settle(runner)
    assert answers(runner, project) == ["One got stuck."]


@pytest.mark.asyncio
async def test_a_report_starts_or_changes_nothing(setup):  # noqa: F811
    runner, project, fake = setup
    await work(runner, project, fake, "One")
    fake.script["main"] = [
        [call("start_thread", title="More", task="More")], [call("change_setting", setting="goal", value="Other")],
        [call("list_threads")], said("One is done.")]
    later(runner, project)
    await settle(runner)
    results = [message["meta"]["ok"] for message in runner.store.list_messages(main_of(runner, project)["id"]) if message["role"] == "tool"]
    assert results == [False, False, True]
    assert len([chat for chat in runner.store.list_chats(project["id"]) if chat["kind"] == "thread"]) == 1
    assert runner.store.get_project(project["id"])["goal"] == ""


@pytest.mark.asyncio
async def test_what_the_user_heard_already_is_no_news(setup):  # noqa: F811
    runner, project, fake = setup
    await work(runner, project, fake, "One")
    fake.script["main"] = [said("One is done, by the way.")]
    runner.send(main_of(runner, project)["id"], "Hello")
    await settle(runner)
    later(runner, project)
    assert not runner.is_working(main_of(runner, project)["id"])


@pytest.mark.asyncio
async def test_somebody_who_types_in_the_thread_sees_the_answer_there(setup, monkeypatch):  # noqa: F811
    runner, project, fake = setup
    chat, = await work(runner, project, fake, "One")
    main = main_of(runner, project)
    for watching, is_news in ((120, False), (-1, True)):
        monkeypatch.setattr(news, "_WATCHING_SECONDS", watching)
        runner.store.mark_chat(main["id"], news_at=0)
        fake.script["thread"] = [said("Like this?")]
        runner.send(chat["id"], "And in blue?")
        await settle(runner)
        assert bool(main_of(runner, project)["news_at"]) == is_news


@pytest.mark.asyncio
async def test_a_question_to_the_user_goes_first(setup):  # noqa: F811
    runner, project, fake = setup
    main = main_of(runner, project)
    fake.script["main"] = [[call("ask_user", question="Which one?", options=["A", "B"])]]
    runner.send(main["id"], "Choose")
    await settle(runner)
    await work(runner, project, fake, "One")
    later(runner, project)
    assert not runner.is_working(main["id"]) and main_of(runner, project)["news_at"]


@pytest.mark.asyncio
async def test_a_short_message_does_not_think_first(setup):  # noqa: F811
    runner, project, fake = setup
    await work(runner, project, fake, "One")
    modes, stream = [], runner._stream

    async def watched(*args, **kwargs):
        modes.append(kwargs["thinking_mode"])
        async for event in stream(*args, **kwargs):
            yield event

    runner._stream = watched
    fake.script["main"] = [said("Done."), said("Hi.")]
    later(runner, project)
    await settle(runner)
    runner.send(main_of(runner, project)["id"], "Hello")
    await settle(runner)
    assert modes == ["off", "on"]
