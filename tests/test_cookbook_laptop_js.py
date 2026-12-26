"""The parts of the Laptop tab in the Cookbook that work something out."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "static" / "js" / "cookbookLaptop.js"
GB = 1 << 30


def run(tmp_path, expression):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.startswith("import "))
    (tmp_path / "laptop.mjs").write_text(code, encoding="utf-8")
    script = f"import * as laptop from './laptop.mjs'; console.log(JSON.stringify({expression}));"
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return json.loads(result.stdout)


def test_links_and_names_become_a_repo(tmp_path):
    texts = [
        "https://huggingface.co/a/b-GGUF/tree/main",
        " a/b ",
        "hf.co/a/b?x=1",
        "qwen2.5:14b",
        "https://example.com/a/b",
        "",
    ]
    found = run(tmp_path, f"{json.dumps(texts)}.map(laptop.repoFrom)")
    assert found == ["a/b-GGUF", "a/b", "a/b", "", "", ""]


def test_memory_bar_always_adds_up_to_the_whole(tmp_path):
    models = [
        {"id": "A", "status": "loaded", "memory": 20 * GB},
        {"id": "B", "status": "loading", "memory": 8 * GB},
        {"id": "C", "status": "sleeping", "memory": 9 * GB},
    ]
    for used in (32, 10):
        gpu = {"total_mb": 64 * 1024, "used_mb": used * 1024}
        bar = run(tmp_path, f"laptop.memoryParts({json.dumps(models)}, {json.dumps(gpu)})")
        assert [part["id"] for part in bar["parts"]] == ["A", "B"]
        assert bar["other"] == max(0, used - 28) * GB
        total = sum(part["bytes"] for part in bar["parts"]) + bar["other"] + bar["free"]
        assert total == bar["total"]


def test_memory_bar_shows_hermes_and_what_windows_measured(tmp_path):
    models = [{"id": "A", "status": "loaded", "memory": 20 * GB}, {"id": "B", "status": "loaded", "memory": 10 * GB}]
    gpu = {"total_mb": 64 * 1024, "used_mb": 50 * 1024}
    use = {"ours": 24 * GB, "hermes": 22 * GB, "hermes_model": "Qwen4"}
    bar = run(tmp_path, f"laptop.memoryParts({json.dumps(models)}, {json.dumps(gpu)}, {json.dumps(use)})")
    assert [(part["name"], part["bytes"] / GB) for part in bar["parts"]] == [("A", 16), ("B", 8), ("Qwen4 in Hermes", 22)]
    assert (bar["other"], bar["free"]) == (4 * GB, 14 * GB)
    alone = run(tmp_path, f"laptop.memoryParts([], {json.dumps(gpu)}, {json.dumps({**use, 'hermes_model': ''})})")
    assert [part["name"] for part in alone["parts"]] == ["Hermes"]


def test_model_in_the_list_is_matched_with_the_one_on_the_laptop(tmp_path):
    installed = [
        {"id": "Qwen4-9B-Q4_K_M", "repo": "x/Qwen4-9B-GGUF", "quant": "Q4_K_M"},
        {"id": "Qwen4-9B-Q8_0", "repo": "x/Qwen4-9B-GGUF", "quant": "Q8_0"},
        {"id": "Qwen4-35B-A3B-UD-IQ4_XS", "repo": "", "quant": "UD-IQ4_XS"},
    ]
    wanted = [
        {"name": "Qwen/Qwen4-9B", "quant": "Q8_0", "gguf_sources": [{"repo": "x/Qwen4-9B-GGUF"}]},
        {"name": "Qwen/Qwen4-35B-A3B", "quant": "Q4_K_M"},
        {"name": "Qwen/Qwen4-35", "quant": "Q4_K_M"},
    ]
    call = f"{json.dumps(wanted)}.map((m) => laptop.installedFor(m, {json.dumps(installed)})?.id ?? '')"
    assert run(tmp_path, call) == ["Qwen4-9B-Q8_0", "Qwen4-35B-A3B-UD-IQ4_XS", ""]


def rows(tmp_path, models, installed, search="", filter_name="all"):
    """Show a list the way the page does, with the laptop as the chosen machine."""
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    code = "\n".join(line for line in lines if not line.startswith("import "))
    code += "\nexport const set = (models, installed) => { state = { models }; onlyInstalled = installed; };"
    (tmp_path / "laptop.mjs").write_text(code, encoding="utf-8")
    script = (
        "import * as laptop from './laptop.mjs';"
        f"laptop.set({json.dumps(installed)}, {json.dumps(filter_name == 'installed')});"
        f"const found = laptop.laptopRows({json.dumps(models)}, {{ laptop: true }}, {json.dumps(search)});"
        "console.log(JSON.stringify(found.map((model) => model.name)));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        cwd=tmp_path, capture_output=True, text=True, check=True, timeout=30,
    )
    return json.loads(result.stdout)


def test_models_of_the_makers_stay_in_the_list(tmp_path, monkeypatch):
    from services.hwfit import fit
    from services.hwfit.hf_discovery import _entry_from_collection_item

    names = ["openai/gpt-oss-20b", "Qwen/QwQ-32B-GGUF", "Qwen/Qwen3-8B-AWQ", "Qwen/Qwen3-8B-GPTQ-Int4"]
    catalog = [
        _entry_from_collection_item({}, {"type": "model", "id": name, "numParameters": 8_000_000_000}, {})
        for name in names
    ]
    monkeypatch.setattr(fit, "get_models", lambda: catalog)
    laptop = {"has_gpu": True, "backend": "cuda", "gpu_count": 1, "gpu_vram_gb": 62.5,
              "available_ram_gb": 38.6, "total_ram_gb": 64.0}
    ranked = fit.rank_models(laptop, limit=50)
    assert len(ranked) == 4
    ollama = {"name": "qwen3:8b", "quant": "Q4_K_M", "is_gguf": True, "_isOllama": True}
    assert sorted(rows(tmp_path, [*ranked, ollama], [])) == ["Qwen/QwQ-32B-GGUF", "openai/gpt-oss-20b"]


def test_search_also_counts_for_models_on_the_laptop(tmp_path):
    installed = [
        {"id": "Qwen4-35B-A3B-UD-IQ4_XS", "repo": "", "quant": "UD-IQ4_XS", "size": GB},
        {"id": "gemma-4-Q4_K_M", "repo": "x/gemma-4-GGUF", "quant": "Q4_K_M", "size": GB},
    ]
    assert len(rows(tmp_path, [], installed, "", "installed")) == 2
    assert rows(tmp_path, [], installed, "x gemma", "installed") == ["x/gemma-4-GGUF"]


def test_version_with_the_same_number_of_bits_is_good_too(tmp_path):
    def pick(*quants):
        versions = json.dumps([{"quant": quant} for quant in quants])
        return (run(tmp_path, f"laptop.pickVersion({versions}, 'Q4_K_M')") or {}).get("quant")

    assert pick("UD-Q4_K_XL", "Q4_K_M", "Q8_0") == "Q4_K_M"
    assert pick("Q2_K", "UD-IQ4_XS", "UD-Q4_K_XL", "Q8_0") == "UD-Q4_K_XL"
    assert pick("MXFP4") == "MXFP4"
    assert pick("Q2_K", "Q8_0") is None
    assert pick() is None


def test_time_left(tmp_path):
    found = run(tmp_path, "[20, 60, 600, 7200, null].map(laptop.timeLeft)")
    assert found == [
        "less than a minute left",
        "about 1 minute left",
        "about 10 minutes left",
        "about 2 hours left",
        "",
    ]


def test_a_loaded_model_says_what_it_got(tmp_path):
    models = [
        {"slots": {"count": 4, "context": 262144}, "cache": {"mb": 8192, "checkpoints": 32, "most": True}},
        {"slots": {"count": 1, "context": 65536}, "cache": {"mb": 2048, "checkpoints": 8, "most": False}},
        {"slots": None, "cache": None},
        {},
    ]
    assert run(tmp_path, f"{json.dumps(models)}.map(laptop.memoryOf)") == [
        "4 slots, up to 262k context each \u00b7 keeps 8.0 GB of older chats, 32 checkpoints per chat",
        "1 slot, up to 65k context each \u00b7 keeps 2.0 GB of older chats, 8 checkpoints per chat (less, because memory was short)",
        "",
        "",
    ]


def test_context_button_says_what_runs_and_what_waits(tmp_path):
    base = {"id": "A", "status": "loaded", "context": 262144, "chosen": 0, "again": False, "contexts": [{"size": 65536}]}
    models = [
        {**base, "contexts": None},
        base,
        {**base, "status": "ready"},
        {**base, "chosen": 65536, "again": True},
        {**base, "chosen": 131072, "context": 49152},
        {**base, "context": 65536, "again": True},
    ]
    found = run(tmp_path, f"{json.dumps(models)}.map(laptop.contextOf)")
    assert found[0] is None
    assert [item["label"] for item in found[1:]] == ["262k", "Automatic", "65k", "131k", "Automatic"]
    assert [item["again"] for item in found[1:]] == [False, False, True, False, True]
    assert found[1]["note"] == ""
    assert found[3]["note"].startswith("Now 262k. 65k starts when the model loads again.")
    assert found[4]["note"] == "131k did not fit in the memory, so this model runs with 49k."
    assert found[5]["note"].startswith("Now 65k. The longest that fits starts")


def test_answers_at_once_go_as_far_as_the_model_has_places(tmp_path):
    models = [{"slots": {"count": 4, "context": 262144}}, {"slots": {"count": 2, "context": 1000}},
              {"slots": {"count": 1, "context": 1000}}, {"slots": None}, {}]
    found = run(tmp_path, f"{json.dumps(models)}.map(laptop.answerChoices)")
    assert found == [[1, 2, 4], [1, 2], [1], [1, 2, 4], [1, 2, 4]]


def test_the_menu_of_answers_says_if_they_share_the_context(tmp_path):
    models = [{"context": 262144, "slots": {"count": 4, "context": 262144}}, {"slots": {"count": 4, "context": 131072}},
              {"context": 262144, "slots": {"count": 2, "context": 131072}}, {"context": 262144, "slots": None},
              {"context": 262144, "slots": {"count": 4, "context": 131072}}, {"context": 65536, "slots": {"count": 1, "context": 65536}}]
    found = run(tmp_path, f"{json.dumps(models)}.map(laptop.answersHelp)")
    assert found == [
        "Answers at the same time. They share the context of 262k, so long chats may not fit together. The speed test shows if it is faster.",
        "Answers at the same time. They share the context of 131k, so long chats may not fit together. The speed test shows if it is faster.",
        # A server that was started with a part of the context for each answer.
        "Answers at the same time. Each has its own context of 131k. The speed test shows if it is faster.",
        "Answers at the same time. The speed test shows if it is faster.",
        # Four answers of 131k do not fit in 262k, so they are not apart.
        "Answers at the same time. They share the context of 131k, so long chats may not fit together. The speed test shows if it is faster.",
        "Answers at the same time. This model makes one answer at a time.",
    ]
