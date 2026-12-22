"""Laptop meter: the Windows helper's parsing and the route that serves its file."""

import json

from routes.laptop_meter_routes import LaptopMeter, setup_laptop_meter_routes
from scripts import laptop_meter, laptop_meter_tray

RTX_SPARK = (
    "NVIDIA RTX Spark N1X (6144-core Blackwell RTX GPU), 5, 1925, 64000, 52.06\n"
    "NVIDIA NPU, 0, [N/A], [N/A], 0.00\n"
)


def test_parse_gpu_skips_the_npu_in_any_order():
    expected = {
        "name": "NVIDIA RTX Spark N1X (6144-core Blackwell RTX GPU)",
        "percent": 5,
        "used_mb": 1925,
        "total_mb": 64000,
        "temperature": 52,
    }
    assert laptop_meter.parse_gpu(RTX_SPARK) == expected
    assert laptop_meter.parse_gpu("\n".join(reversed(RTX_SPARK.splitlines()))) == expected
    assert laptop_meter.parse_gpu("NVIDIA NPU, 0, [N/A], [N/A], 0.00") is None
    assert laptop_meter.parse_gpu("") is None


def test_cpu_percent_uses_the_difference_between_two_readings():
    assert laptop_meter.cpu_percent((100, 1000), (175, 1100)) == 25
    assert laptop_meter.cpu_percent((100, 1000), (100, 1000)) == 0


def test_history_is_bounded_and_survives_a_missing_gpu():
    history = laptop_meter.new_history()
    ram = {"used_mb": 16000, "total_mb": 64000}
    for _ in range(laptop_meter.HISTORY_POINTS + 5):
        stats = laptop_meter.build_stats(10, ram, None, history)
    assert stats["gpu"] is None
    assert stats["ram"]["percent"] == 25
    assert len(stats["history"]["cpu"]) == laptop_meter.HISTORY_POINTS
    assert stats["history"]["gpu"][-1] is None


def test_write_stats_replaces_the_file(tmp_path):
    path = tmp_path / "laptop-meter.json"
    laptop_meter.write_stats(path, {"time": 1})
    laptop_meter.write_stats(path, {"time": 2})
    assert json.loads(path.read_text()) == {"time": 2}
    assert list(tmp_path.iterdir()) == [path]


def test_meter_reports_missing_fresh_and_stale(tmp_path):
    now = [100.0]
    path = tmp_path / "laptop-meter.json"
    meter = LaptopMeter(path, clock=lambda: now[0])
    assert meter.read() == {"available": False}

    path.write_text('{"time": 1}')
    assert meter.read() == {"available": True, "stale": False, "time": 1}
    now[0] += 16
    assert meter.read()["stale"] is True
    path.write_text('{"time": 2}')
    assert meter.read()["stale"] is False


def test_meter_keeps_the_last_stats_when_the_file_is_unreadable(tmp_path):
    path = tmp_path / "laptop-meter.json"
    meter = LaptopMeter(path)
    path.write_text("{")
    assert meter.read() == {"available": False}
    path.write_text('{"time": 1}')
    meter.read()
    path.write_text("{")
    assert meter.read()["time"] == 1


def test_route_is_admin_only(tmp_path):
    router = setup_laptop_meter_routes(tmp_path / "laptop-meter.json")
    route = next(r for r in router.routes if r.path == "/api/laptop-meter")
    names = [dependency.call.__name__ for dependency in route.dependant.dependencies]
    assert names == ["require_admin"]


def test_ui_hooks_are_in_place():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    assert "/static/js/laptopMeter.js" in (root / "static/index.html").read_text(encoding="utf-8")
    assert (root / "static/css/laptop-meter.css").is_file()


def tray_stats(ram_percent=39, gpu=True):
    return {
        "cpu": {"percent": 0},
        "ram": {"percent": ram_percent},
        "gpu": {"percent": 100, "memory_percent": 55} if gpu else None,
    }


def test_tray_tooltip_fits_and_copes_without_a_gpu():
    text = laptop_meter_tray.tooltip(tray_stats())
    assert text.splitlines() == ["Odysseus Companion", "CPU 0%", "GPU 100%", "RAM 39%", "GPU memory 55%"]
    assert len(text) < 128
    assert "GPU" not in laptop_meter_tray.tooltip(tray_stats(gpu=False))
    assert laptop_meter_tray.bars(tray_stats(gpu=False))[1] == (0, False)


def test_tray_icon_draws_bar_heights_and_the_warning_color():
    image = laptop_meter_tray.icon_image(laptop_meter_tray.bars(tray_stats(ram_percent=95)))
    size = laptop_meter_tray.ICON_SIZE
    assert len(image) == 40 + size * size * 4 + size * size // 8

    def pixel(x, y):
        start = 40 + ((size - 1 - y) * size + x) * 4
        blue, green, red, alpha = image[start:start + 4]
        return (red, green, blue), alpha

    assert pixel(4, 5) == (laptop_meter_tray.TRACK_COLOR, 90)
    assert pixel(4, size - 2) == (laptop_meter_tray.BAR_COLOR, 255)
    assert pixel(15, 1) == (laptop_meter_tray.BAR_COLOR, 255)
    assert pixel(26, 10) == (laptop_meter_tray.WARNING_COLOR, 255)
    assert pixel(10, 10)[1] == 0
