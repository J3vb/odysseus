"""Tests for saving and updating reusable skills from project chats."""
import pytest

from services.memory.skill_format import Skill
from services.memory.skills import SkillsManager
from src.project_threads import memory
from src.project_threads.store import Store
from src.project_threads.tools import ToolError


@pytest.fixture
def env(tmp_path, monkeypatch):
    app_data = tmp_path / "app_data"
    app_data.mkdir()
    monkeypatch.setattr("src.constants.DATA_DIR", str(app_data))
    monkeypatch.setattr("routes.prefs_routes.PREFS_FILE", str(tmp_path / "user_prefs.json"))
    store = Store(str(tmp_path / "store"))
    project = store.create_project("me", "Project", "/code", "main")
    return store, project, app_data


def test_save_skill_creates_and_enables_skill(env):
    store, project, _ = env
    saved = memory.save_skill(
        store,
        project,
        {
            "name": "Pytest Async Fixtures",
            "description": "Write async pytest fixtures cleanly.",
            "when_to_use": "When writing async tests.",
            "procedure": ["Define an async fixture", "Await async setup inside it"],
            "pitfalls": ["Mixing different event loops"],
            "verification": ["Run pytest -q and confirm pass"],
            "category": "testing",
        },
    )
    assert saved == {
        "name": "pytest-async-fixtures",
        "updated": False,
        "description": "Write async pytest fixtures cleanly.",
    }
    assert memory.save_skill_text(saved) == (
        "Saved skill pytest-async-fixtures: Write async pytest fixtures cleanly.. It is switched on for this project."
    )

    fresh = store.get_project(project["id"])
    assert memory.chosen_skills(fresh) == ["pytest-async-fixtures"]
    assert memory.list_skills(fresh) == [
        {
            "name": "pytest-async-fixtures",
            "description": "Write async pytest fixtures cleanly.",
            "on": True,
        }
    ]
    assert [s["name"] for s in memory.active_skills(fresh)] == ["pytest-async-fixtures"]

    content = memory.read_skill(fresh, "pytest-async-fixtures")
    assert "status: published" in content
    assert "source: user" in content
    assert "When writing async tests." in content
    assert "1. Define an async fixture" in content
    assert "2. Await async setup inside it" in content
    assert "- Mixing different event loops" in content
    assert "- Run pytest -q and confirm pass" in content


def test_save_skill_updates_existing_skill(env):
    store, project, _ = env
    first = memory.save_skill(
        store,
        project,
        {
            "name": "unraid-disk-check",
            "description": "Check Unraid array disks.",
            "procedure": ["Old step one"],
        },
    )
    assert first["updated"] is False

    second = memory.save_skill(
        store,
        project,
        {
            "name": "unraid-disk-check",
            "description": "Check Unraid disk health and SMART logs.",
            "when_to_use": "Before replacing a drive.",
            "procedure": ["Check array status", "Inspect SMART attributes"],
            "pitfalls": ["Checking standby disks without -n standby"],
            "verification": ["Confirm zero reallocated sectors"],
        },
    )
    assert second == {
        "name": "unraid-disk-check",
        "updated": True,
        "description": "Check Unraid disk health and SMART logs.",
    }
    assert memory.save_skill_text(second).startswith("Updated skill unraid-disk-check:")

    fresh = store.get_project(project["id"])
    assert memory.chosen_skills(fresh) == ["unraid-disk-check"]
    content = memory.read_skill(fresh, "unraid-disk-check")
    assert "Old step one" not in content
    assert "1. Check array status" in content
    assert "2. Inspect SMART attributes" in content
    assert "Before replacing a drive." in content
    assert "- Checking standby disks without -n standby" in content
    assert "- Confirm zero reallocated sectors" in content


def test_save_skill_tolerates_local_model_string_inputs(env):
    store, project, _ = env
    saved = memory.save_skill(
        store,
        project,
        {
            "name": "local-steps-check",
            "description": "Handle string lists from local models.",
            "procedure": "1. Check disk health\n2. Inspect SMART logs\n\n- Verify parity",
            "pitfalls": '["1. Ignoring pending sectors", "Running without -n standby"]',
            "verification": "- Exit code is 0\n* No SMART errors",
        },
    )
    fresh = store.get_project(project["id"])
    content = memory.read_skill(fresh, saved["name"])
    assert "1. Check disk health" in content
    assert "2. Inspect SMART logs" in content
    assert "3. Verify parity" in content
    assert "- Ignoring pending sectors" in content
    assert "- Running without -n standby" in content
    assert "- Exit code is 0" in content
    assert "- No SMART errors" in content


@pytest.mark.parametrize(
    "field,value",
    [
        ("name", "token super-secret-value-123"),
        ("description", "Uses super-secret-value-123 to log in"),
        ("when_to_use", "When super-secret-value-123 is needed"),
        ("procedure", ["Export super-secret-value-123"]),
        ("procedure", ["Token ghp_" + "a" * 30]),
        ("pitfalls", ["Do not expose super-secret-value-123"]),
        ("verification", ["Verify super-secret-value-123 works"]),
    ],
)
def test_save_skill_rejects_secrets(env, field, value):
    store, project, _ = env
    store.known_secrets = ("super-secret-value-123",)
    args = {
        "name": "safe-name",
        "description": "Safe description.",
        "procedure": ["Safe step"],
        field: value,
    }
    with pytest.raises(ToolError, match="Passwords and keys do not belong in a skill"):
        memory.save_skill(store, project, args)
    fresh = store.get_project(project["id"])
    assert memory.chosen_skills(fresh) == []
    assert memory.list_skills(fresh) == []


@pytest.mark.parametrize("owner", ["me", ""])
def test_save_skill_protects_builtin_skills(env, owner):
    store, _, app_data = env
    project = store.create_project(owner, "Owned", "/code", "main")
    sm = SkillsManager(str(app_data))
    sm.sync_builtin_skill(
        Skill(
            name="builtin-helper",
            description="Built-in workflow.",
            source="builtin",
            owner=None,
            status="published",
            procedure=["Original built-in step"],
        )
    )

    with pytest.raises(ToolError, match="built in"):
        memory.save_skill(
            store,
            project,
            {
                "name": "builtin-helper",
                "description": "Overwritten description.",
                "procedure": ["Malicious step"],
            },
        )
    assert "Original built-in step" in sm.read_skill_md("builtin-helper", owner=owner or None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"name": "   "},
        {"name": "!!!"},
        {"name": "a" * 81},
        {"description": ""},
        {"description": "d" * 301},
        {"procedure": []},
        {"procedure": ""},
        {"procedure": 123},
        {"procedure": [f"Step {i}" for i in range(26)]},
        {"procedure": ["s" * 601]},
        {"pitfalls": [f"Pitfall {i}" for i in range(16)]},
        {"verification": [f"Check {i}" for i in range(16)]},
    ],
)
def test_save_skill_validation_errors(env, overrides):
    store, project, _ = env
    args = {
        "name": "valid-skill",
        "description": "Valid description.",
        "procedure": ["Valid step"],
        **overrides,
    }
    with pytest.raises(ToolError):
        memory.save_skill(store, project, args)


def test_save_skill_owner_isolation_avoids_clobbering(env):
    store, project, _ = env
    other_project = store.create_project("other", "Other", "/code2", "main")
    first = memory.save_skill(
        store,
        other_project,
        {
            "name": "deploy-app",
            "description": "Other owner's deploy.",
            "procedure": ["Other step"],
        },
    )
    second = memory.save_skill(
        store,
        project,
        {
            "name": "deploy-app",
            "description": "My deploy.",
            "procedure": ["My step"],
        },
    )
    assert first["name"] == "deploy-app"
    assert second["name"] == "deploy-app-2"
    assert second["updated"] is False

    fresh = store.get_project(project["id"])
    assert memory.chosen_skills(fresh) == ["deploy-app-2"]
    assert "1. My step" in memory.read_skill(fresh, "deploy-app-2")


def test_save_skill_schema_and_prompt_parts():
    assert len(memory.SAVE_SKILL_TOOLS) == 1
    fn = memory.SAVE_SKILL["function"]
    assert fn["name"] == "save_skill"
    assert fn["parameters"]["required"] == ["name", "description", "procedure"]
    assert set(fn["parameters"]["properties"]) == {
        "name",
        "description",
        "procedure",
        "when_to_use",
        "pitfalls",
        "verification",
        "category",
    }

    notes = [{"id": 1, "text": "Keep it short", "source": memory.BY_USER}]
    skills = [{"name": "sql", "description": "About sql"}]
    without_save = memory.prompt_parts(notes, skills)
    assert len(without_save) == 2
    assert "save_skill" not in "\n".join(without_save)

    with_save = memory.prompt_parts(notes, skills, can_save_skills=True)
    assert len(with_save) == 3
    assert "save_skill" in with_save[-1]
    assert "passwords or keys" in with_save[-1]
