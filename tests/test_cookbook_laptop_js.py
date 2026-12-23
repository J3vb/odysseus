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


def test_time_left(tmp_path):
    found = run(tmp_path, "[20, 60, 600, 7200, null].map(laptop.timeLeft)")
    assert found == [
        "less than a minute left",
        "about 1 minute left",
        "about 10 minutes left",
        "about 2 hours left",
        "",
    ]
