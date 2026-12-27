"""Read-only system diagnostics and log inspection tools for project chats and the dashboard."""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from src.problems import MOST_SHOWN, NEEDS, NOTED, SOLVED, TRYING, Problems
from src.prompt_security import GUARD_CLOSE, GUARD_OPEN, _escape_guard_markers

from .store import Store, hide_keys, redact
from .tools import ToolError, _cut, _schema, _text

_STALE_SECONDS = 15
_WALL_STALE_SECONDS = 60
_DEFAULT_LOG_LINES = 80
_MAX_LOG_LINES = 250
_MAX_LOG_READ_BYTES = 2 * 1024 * 1024
_MAX_GUARDED_CHARS = 15_000
_SEARCH_BEFORE = 2
_SEARCH_AFTER = 3
_DISK_WARN_PCT = 85.0
_DISK_WARN_TEMP_C = 50.0
_TOP_PROGRAMS = 8

_STATUS_TITLES = {
    NEEDS: "Needs the user",
    TRYING: "Odysseus is trying again",
    NOTED: "Errors in the log, may not matter",
    SOLVED: "Solved",
}

_WHAT_ALIASES = {
    "": "overview",
    "overview": "overview",
    "summary": "overview",
    "all": "overview",
    "problems": "problems",
    "issues": "problems",
    "errors": "problems",
    "problem": "problem",
    "issue": "problem",
    "error": "problem",
    "health": "health",
    "services": "health",
    "search": "health",
    "laptop": "laptop",
    "gpu": "laptop",
    "models": "laptop",
    "local": "laptop",
    "unraid": "unraid",
    "nas": "unraid",
    "network": "network",
    "lan": "network",
    "devices": "network",
}

_SOURCE_ALIASES = {
    "app": "app",
    "odysseus": "app",
    "app.log": "app",
    "application": "app",
    "model_server": "model_server",
    "model-server": "model_server",
    "llama": "model_server",
    "llama.cpp": "model_server",
    "companion": "model_server",
    "server.log": "model_server",
    "server": "model_server",
    "models": "model_server",
    "project": "project",
    "thread": "project",
    "threads": "project",
    "events": "project",
    "activity": "project",
}

INSPECT_SYSTEM = _schema(
    "inspect_system",
    "Inspect the live status and problems of Odysseus, the laptop and its local models/GPU, "
    "background services (such as web search), Unraid, and the home network. Use what='problem' "
    "with problem_id to read the full error traceback and timeline of one problem.",
    {
        "what": {
            "type": "string",
            "enum": ["overview", "problems", "problem", "health", "laptop", "unraid", "network"],
            "description": "What to inspect (default 'overview').",
        },
        "problem_id": {
            "type": "integer",
            "description": "Problem id from what='problems' (required when what='problem').",
        },
    },
    (),
)

READ_LOGS = _schema(
    "read_logs",
    "Read or search recent lines from Odysseus's own application log (app.log), the local model "
    "server log (Companion llama.cpp server.log), or a project/thread activity log. Passwords and keys are redacted.",
    {
        "source": {
            "type": "string",
            "enum": ["app", "model_server", "project"],
            "description": "Which log to read: 'app', 'model_server', or 'project'.",
        },
        "search": _text("Optional case-insensitive text filter; includes 2 lines before and 3 lines after each match"),
        "lines": {"type": "integer", "description": f"Recent lines or events to return (default {_DEFAULT_LOG_LINES}, 1..{_MAX_LOG_LINES})"},
        "project": _text("Optional project name or id when source='project'"),
        "thread_id": _text("Optional thread id when source='project'"),
    },
    ("source",),
)

DIAGNOSTIC_TOOLS = [INSPECT_SYSTEM, READ_LOGS]


def _fmt_time(ts: Any) -> str:
    if not ts:
        return "unknown"
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return "unknown"


def _fmt_bytes(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "n/a"
    if size >= 1024**4:
        return f"{size / 1024**4:.2f} TB"
    if size >= 1024**3:
        return f"{size / 1024**3:.1f} GB"
    if size >= 1024**2:
        return f"{size / 1024**2:.0f} MB"
    return f"{size:.0f} B"


def _fmt_mb(value: Any) -> str:
    if value is None:
        return "n/a"
    try:
        mb = float(value)
    except (TypeError, ValueError):
        return "n/a"
    return f"{mb:,.0f} MB ({mb / 1024:.1f} GB)"


def _guard(text: str) -> str:
    if len(text) > _MAX_GUARDED_CHARS:
        text = "[older output cut off]\n" + text[-_MAX_GUARDED_CHARS:]
    return f"{GUARD_OPEN}\n{_escape_guard_markers(text)}\n{GUARD_CLOSE}"


def _read_json_file(path: Path) -> tuple[Optional[dict], bool]:
    """Read a JSON dict and return (data, stale) without mutating disk state."""
    try:
        stat = path.stat()
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None, False
    if not isinstance(data, dict):
        return None, False
    now = time.time()
    ts = data.get("time")
    wall_stale = isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts > 1_000_000_000 and (now - ts > _WALL_STALE_SECONDS)
    mtime_stale = (now - stat.st_mtime) > _STALE_SECONDS
    stale = bool(data.get("stale")) or wall_stale or mtime_stale
    return data, stale


def _read_tail_lines(path: Path) -> list[str]:
    """Read lines from the tail of a log file safely, bounded by _MAX_LOG_READ_BYTES."""
    size = path.stat().st_size
    with open(path, "rb") as handle:
        if size > _MAX_LOG_READ_BYTES:
            handle.seek(size - _MAX_LOG_READ_BYTES)
            raw = handle.read()
            newline = raw.find(b"\n")
            if newline != -1:
                raw = raw[newline + 1:]
        else:
            raw = handle.read()
    return raw.decode("utf-8", errors="replace").splitlines()


def _filter_with_context(lines: list[str], search: str, limit: int) -> tuple[list[str], int]:
    """Return matching lines with 2-before/3-after context merged into hunks, capped to the latest `limit` lines."""
    needle = search.casefold()
    hits = [idx for idx, line in enumerate(lines) if needle in line.casefold()]
    if not hits:
        return [], 0
    ranges: list[list[int]] = []
    for idx in hits:
        start = max(0, idx - _SEARCH_BEFORE)
        end = min(len(lines), idx + _SEARCH_AFTER + 1)
        if ranges and start <= ranges[-1][1]:
            ranges[-1][1] = max(ranges[-1][1], end)
        else:
            ranges.append([start, end])
    out: list[str] = []
    for hunk_idx, (start, end) in enumerate(ranges):
        if hunk_idx > 0:
            out.append("---")
        out.extend(lines[start:end])
    if len(out) > limit:
        out = out[-limit:]
    return out, len(hits)


class _ReadOnlyProblems:
    """Read-only view over an existing problems.db without running schema migrations or chmod."""

    def __init__(self, path: str) -> None:
        self._path = path

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(f"file:{self._path}?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def list(self) -> dict[str, list[dict]]:
        try:
            db = self._connect()
        except sqlite3.Error:
            return {status: [] for status in (NEEDS, TRYING, NOTED, SOLVED)}
        try:
            return {
                status: [
                    Problems._show(row)
                    for row in db.execute(
                        Problems._FULL + "WHERE p.status = ? ORDER BY MAX(p.last_at, p.solved_at) DESC LIMIT ?",
                        (status, MOST_SHOWN),
                    )
                ]
                for status in (NEEDS, TRYING, NOTED, SOLVED)
            }
        except sqlite3.Error:
            return {status: [] for status in (NEEDS, TRYING, NOTED, SOLVED)}
        finally:
            db.close()

    def get(self, problem_id: int) -> Optional[dict]:
        try:
            db = self._connect()
        except sqlite3.Error:
            return None
        try:
            row = db.execute(Problems._FULL + "WHERE p.id = ?", (problem_id,)).fetchone()
            if row is None:
                return None
            times = db.execute(
                "SELECT at, kind, text, project_id, chat_id FROM times WHERE problem_id = ? AND at >= ? "
                "ORDER BY at DESC, id DESC LIMIT 20",
                (problem_id, row["opened_at"]),
            ).fetchall()
            return {**Problems._show(row), "detail": row["detail"], "times": [dict(item) for item in reversed(times)]}
        except sqlite3.Error:
            return None
        finally:
            db.close()


class Diagnostics:
    """Read-only system diagnostics and redacted log inspection tools."""

    names = frozenset({"inspect_system", "read_logs"})

    def __init__(self, runner, data_dir: Optional[str] = None) -> None:
        self._runner = runner
        self._store: Store = runner.store
        self._data_dir = data_dir
        self.problems_source: Optional[Problems] = None

    def _data_path(self) -> Path:
        if self._data_dir is not None:
            return Path(self._data_dir)
        from src.constants import DATA_DIR
        return Path(DATA_DIR)

    def _known_secrets(self) -> tuple[str, ...]:
        found = list(getattr(self._store, "known_secrets", ()) or ())
        fn = getattr(self._runner, "known_secrets", None)
        if callable(fn):
            try:
                found.extend(fn() or ())
            except Exception:
                pass
        return tuple(dict.fromkeys(str(item) for item in found if item))

    def _clean(self, text: str) -> str:
        known = self._known_secrets()
        return redact(hide_keys(text, known), known)

    def _problems(self):
        if self.problems_source is not None:
            return self.problems_source
        from src.problem_watch import problems_path
        path = problems_path(str(self._data_path()))
        if not os.path.isfile(path):
            return None
        return _ReadOnlyProblems(path)

    async def call(self, project: dict, name: str, arguments: dict) -> str:
        if name == "inspect_system":
            return _cut(self._clean(await self._inspect_system(arguments)))
        if name == "read_logs":
            return _cut(self._read_logs(project, arguments))
        raise ToolError(f"Tool {name} does not exist here")

    # ── inspect_system ──

    async def _inspect_system(self, arguments: dict) -> str:
        raw_what = arguments.get("what")
        if raw_what is None:
            key = ""
        elif not isinstance(raw_what, str):
            raise ToolError("what must be text")
        else:
            key = raw_what.strip().lower()
        what = _WHAT_ALIASES.get(key)
        if what is None:
            raise ToolError("what must be one of: overview, problems, problem, health, laptop, unraid, network")

        if what == "problems":
            return await asyncio.to_thread(self._problems_list)
        if what == "problem":
            return await asyncio.to_thread(self._problem_detail, arguments.get("problem_id"))
        if what == "laptop":
            return await asyncio.to_thread(self._laptop_status)
        if what == "health":
            return await self._health_status()
        if what == "unraid":
            return await self._unraid_report()
        if what == "network":
            return await self._network_report()
        return await self._overview_report()

    @staticmethod
    def _problem_line(item: dict) -> str:
        when = _fmt_time(item.get("last_at"))
        count = item.get("count", 0)
        extra = " ".join(part for part in (
            item.get("why") or "",
            item.get("solved_how") or "",
            "[muted]" if item.get("muted") else "",
        ) if part).strip()
        base = f"- [#{item['id']}] {when}, {item['source']}: {item['title']} ({count} times)."
        return f"{base} {extra}" if extra else base

    def _problems_list(self) -> str:
        source = self._problems()
        if source is None:
            return "[nothing went wrong in the last 30 days]"
        groups = source.list()
        parts: list[str] = []
        any_items = False
        for status in (NEEDS, TRYING, NOTED, SOLVED):
            items = groups.get(status) or []
            if not items:
                continue
            any_items = True
            lines = [self._problem_line(item) for item in items]
            parts.append(f"{_STATUS_TITLES[status]}:\n" + "\n".join(lines))
        if not any_items:
            return "[nothing went wrong in the last 30 days]"
        parts.append("Use inspect_system with what='problem' and problem_id=<number> for the full error traceback and timeline.")
        return "\n\n".join(parts)

    def _problem_detail(self, raw_id: Any) -> str:
        if raw_id is None or isinstance(raw_id, bool):
            raise ToolError("problem_id is required and must be a positive integer")
        try:
            problem_id = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise ToolError("problem_id must be a positive integer") from exc
        if problem_id <= 0:
            raise ToolError("problem_id must be a positive integer")
        source = self._problems()
        item = source.get(problem_id) if source is not None else None
        if item is None:
            raise ToolError(f"Problem #{problem_id} was not found")

        lines = [
            f"Problem #{item['id']}: {item['title']}",
            f"Status: {item['status']}" + (" (muted)" if item.get("muted") else ""),
            f"Source: {item['source']}",
            f"Occurrences: {item.get('count', 0)}",
            f"Opened: {_fmt_time(item.get('opened_at'))}",
            f"Last seen: {_fmt_time(item.get('last_at'))}",
        ]
        if item.get("solved_at"):
            lines.append(f"Solved: {_fmt_time(item['solved_at'])}" + (f" — {item['solved_how']}" if item.get("solved_how") else ""))
        if item.get("action") or item.get("target"):
            lines.append(f"Action / target: {item.get('action') or '-'} / {item.get('target') or '-'}")
        if item.get("why"):
            lines.append(f"Why: {item['why']}")
        if item.get("detail"):
            lines.append(f"\nDetail:\n{item['detail']}")
        times = item.get("times") or []
        if times:
            lines.append("\nTimeline:")
            for entry in times:
                refs = [f"{k}={entry[k]}" for k in ("project_id", "chat_id") if entry.get(k)]
                ref_str = f" ({', '.join(refs)})" if refs else ""
                lines.append(f"- {_fmt_time(entry.get('at'))} [{entry.get('kind', '')}]{ref_str}: {entry.get('text', '')}")
        return "\n".join(lines)

    def _laptop_status(self) -> str:
        data_dir = self._data_path()
        meter, meter_stale = _read_json_file(data_dir / "laptop-meter.json")
        models_state, models_stale = _read_json_file(data_dir / "laptop-models" / "state.json")
        programs, programs_stale = _read_json_file(data_dir / "laptop-programs.json")

        sections: list[str] = []

        # Hardware / meter
        if meter is None:
            sections.append("Laptop hardware (laptop-meter.json): not available (Companion may not be running).")
        else:
            hw = ["Laptop hardware" + (" [STALE — Companion may be stopped]" if meter_stale else "") + ":"]
            cpu = meter.get("cpu") or {}
            if cpu:
                cores = f" ({cpu['cores']} cores)" if cpu.get("cores") else ""
                hw.append(f"- CPU: {cpu.get('percent', 'n/a')}%{cores}")
            ram = meter.get("ram") or {}
            if ram and ram.get("total_mb"):
                used_mb = ram.get("used_mb", 0)
                total_mb = ram["total_mb"]
                free_mb = max(0, total_mb - used_mb)
                pct = ram.get("percent")
                pct_str = f" ({pct}%)" if pct is not None else ""
                hw.append(f"- RAM: {used_mb:,} MB used, {free_mb:,} MB free, {total_mb:,} MB total{pct_str}")
            gpu = meter.get("gpu")
            if gpu and gpu.get("total_mb"):
                used_mb = gpu.get("used_mb", 0)
                total_mb = gpu["total_mb"]
                free_mb = max(0, total_mb - used_mb)
                temp_str = f", {gpu['temperature']}°C" if gpu.get("temperature") is not None else ""
                mem_pct = gpu.get("memory_percent")
                mem_str = f" ({mem_pct}%)" if mem_pct is not None else ""
                hw.append(
                    f"- GPU ({gpu.get('name', 'GPU')}): {gpu.get('percent', 'n/a')}% util{temp_str}; "
                    f"VRAM {used_mb:,} MB used, {free_mb:,} MB free, {total_mb:,} MB total{mem_str}"
                )
            elif "gpu" in meter:
                hw.append("- GPU: not detected")
            disk = meter.get("disk") or {}
            if disk.get("total"):
                hw.append(f"- Disk: {_fmt_bytes(disk.get('free'))} free / {_fmt_bytes(disk.get('total'))} total")
            sections.append("\n".join(hw))

        # Companion llama.cpp server & local models
        if models_state is None:
            sections.append("Local model server (laptop-models/state.json): not available.")
        else:
            srv = ["Companion llama.cpp server" + (" [STALE]" if models_stale else "") + ":"]
            server_status = models_state.get("server") or "unknown"
            build = models_state.get("build") or "unknown"
            port = models_state.get("port")
            port_str = f", port {port}" if port else ""
            srv.append(f"- State: {server_status} (build {build}{port_str})")
            power = models_state.get("power") or "unknown"
            screen = models_state.get("screen")
            if screen is None and "screen_on" in models_state:
                screen = "on" if models_state.get("screen_on") else "off"
            srv.append(f"- Power: {power} | Screen: {screen or 'unknown'}")
            free_b = models_state.get("free_bytes")
            room_b = models_state.get("room_bytes")
            srv.append(f"- Free disk: {_fmt_bytes(free_b)} | Model memory room: {_fmt_bytes(room_b)}")
            if models_state.get("error"):
                srv.append(f"- Server error: {models_state['error']}")
            if models_state.get("notice"):
                srv.append(f"- Server notice: {models_state['notice']}")

            model_list = models_state.get("models") or []
            if model_list:
                srv.append("- Models:")
                for m in model_list:
                    bits = [f"{m.get('id', '?')} [{m.get('status', '?')}]"]
                    if m.get("quant"):
                        bits.append(f"quant={m['quant']}")
                    ctx = m.get("context")
                    chosen = m.get("chosen")
                    if ctx is not None or chosen:
                        bits.append(f"context={ctx or 'auto'}" + (f" (chosen={chosen})" if chosen else ""))
                    slots = m.get("slots")
                    if isinstance(slots, dict):
                        bits.append(f"slots={slots.get('count', '?')} (n_ctx={slots.get('context', '?')})")
                    cache = m.get("cache")
                    if isinstance(cache, dict):
                        bits.append(f"cache={cache.get('mb', '?')} MB ({cache.get('checkpoints', '?')} checkpoints)")
                    if "images" in m:
                        bits.append(f"images={'yes' if m.get('images') else 'no'}")
                    if m.get("error"):
                        bits.append(f"error={m['error']}")
                    srv.append("  * " + " | ".join(bits))
            else:
                srv.append("- Models: none installed")
            sections.append("\n".join(srv))

        # Top GPU/RAM programs
        if programs is None:
            sections.append("Running programs (laptop-programs.json): not available.")
        else:
            all_progs: list[tuple[str, dict]] = []
            for group in programs.get("groups") or []:
                gid = group.get("id") or ""
                for prog in group.get("programs") or []:
                    all_progs.append((gid, prog))
            all_progs.sort(
                key=lambda item: (item[1].get("gpu_memory") or 0, item[1].get("memory") or 0),
                reverse=True,
            )
            prog_lines = ["Top GPU/RAM programs" + (" [STALE]" if programs_stale else "") + ":"]
            shown = [item for item in all_progs if (item[1].get("gpu_memory") or 0) > 0 or (item[1].get("memory") or 0) > 0][:_TOP_PROGRAMS]
            if not shown:
                prog_lines.append("- No significant programs recorded.")
            for gid, prog in shown:
                name = prog.get("name") or "Unknown"
                proj = f" ({prog['project']})" if prog.get("project") else ""
                gpu_mem = _fmt_bytes(prog.get("gpu_memory") or 0)
                ram_mem = _fmt_bytes(prog.get("memory") or 0)
                cpu_p = prog.get("cpu")
                gpu_p = prog.get("gpu")
                load = f", CPU {cpu_p}%, GPU {gpu_p}%" if cpu_p is not None or gpu_p is not None else ""
                prog_lines.append(f"- [{gid}] {name}{proj}: GPU {gpu_mem}, RAM {ram_mem}{load}")
            sections.append("\n".join(prog_lines))

        return "\n\n".join(sections)

    async def _health_status(self) -> str:
        from src import service_health
        report = await service_health.collect_service_health()
        lines = [f"Service health: {report.get('overall', 'unknown')}"]
        for svc in report.get("services") or []:
            lines.append(f"- {svc.get('name', '?')}: {svc.get('status', '?')} — {svc.get('detail', '')}")
        return "\n".join(lines)

    async def _unraid_report(self) -> str:
        from routes import dashboard_routes
        url = dashboard_routes._unraid_url()
        api_key = dashboard_routes.get_parameter("UNRAID_API_KEY")
        if not url or not api_key:
            return (
                "Unraid is not configured yet. Configure UNRAID_URL and UNRAID_API_KEY "
                "(and UNRAID_CERTIFICATE if using a self-signed HTTPS certificate) in "
                "Settings -> Integrations -> Parameters."
            )
        cert = dashboard_routes.get_parameter("UNRAID_CERTIFICATE")
        status = await dashboard_routes._unraid_status(url, api_key, cert)
        if not status.get("connected"):
            reason = status.get("reason") or "Unknown connection error."
            return f"Unraid ({url}): not connected — {reason}"

        lines = []
        version = (status.get("system") or {}).get("version") or "unknown"
        lines.append(f"Unraid {version} ({status.get('url') or url}): connected")

        load = status.get("load") or {}
        if load:
            cpu = f"{load['cpu']:.1f}%" if load.get("cpu") is not None else "n/a"
            mem = f"{load['memory']:.1f}%" if load.get("memory") is not None else "n/a"
            lines.append(f"Load: CPU {cpu} | RAM {mem}")

        array = status.get("array") or {}
        if array:
            used, total = array.get("used"), array.get("total")
            pct = f" ({100.0 * used / total:.1f}%)" if used is not None and total else ""
            lines.append(f"Array: {array.get('state', 'unknown')} — {_fmt_bytes(used)} / {_fmt_bytes(total)}{pct}")

        parity = status.get("parity")
        if isinstance(parity, dict):
            lines.append(
                f"Parity check: {parity.get('status', 'unknown')} "
                f"(progress {parity.get('progress', 0)}%, errors {parity.get('errors', 0)})"
            )

        disks = array.get("disks") or []
        if disks:
            lines.append("Disks:")
            for disk in disks:
                temp = disk.get("temp")
                temp_str = f"{temp:.0f}°C" if temp is not None else "n/a"
                size, d_used = disk.get("size"), disk.get("used")
                pct_val = (100.0 * d_used / size) if (d_used is not None and size) else None
                usage_str = f"{pct_val:.1f}% full ({_fmt_bytes(d_used)} / {_fmt_bytes(size)})" if pct_val is not None else "usage n/a"
                flags: list[str] = []
                if pct_val is not None and pct_val >= _DISK_WARN_PCT:
                    flags.append(f"HIGH USAGE >= {_DISK_WARN_PCT:.0f}%")
                if temp is not None and temp >= _DISK_WARN_TEMP_C:
                    flags.append(f"HIGH TEMP >= {_DISK_WARN_TEMP_C:.0f}°C")
                warn = f" [WARNING: {', '.join(flags)}]" if flags else ""
                lines.append(f"- {disk.get('name', '?')} ({disk.get('kind', '?')}, {disk.get('status', '?')}): temp {temp_str}, {usage_str}{warn}")

        docker = status.get("docker")
        if docker is not None:
            lines.append("Docker containers:" if docker else "Docker containers: none")
            for container in docker:
                lines.append(f"- {container.get('name', '?')}: {container.get('state', '?')} ({container.get('status', '')})")

        vms = status.get("vms")
        if vms is not None:
            lines.append("VMs:" if vms else "VMs: none")
            for vm in vms:
                lines.append(f"- {vm.get('name', '?')}: {vm.get('state', '?')}")

        missing = status.get("missing") or {}
        if missing:
            lines.append("Unavailable sections:")
            for part, reason in missing.items():
                lines.append(f"- {part}: {reason}")

        return "\n".join(lines)

    async def _network_report(self) -> str:
        from routes import dashboard_routes
        devices = self._store.home_addresses()
        if not devices:
            return "Home network: no devices configured yet. Add them in a project's settings under Commands -> Can be reached."
        results = await asyncio.gather(*(dashboard_routes._ping_device(d) for d in devices))
        online = sum(1 for item in results if item.get("online") is True)
        offline = sum(1 for item in results if item.get("online") is False)
        lines = [f"Home network: {online}/{len(results)} online ({offline} offline)"]
        for item in results:
            state = "online" if item.get("online") is True else "offline" if item.get("online") is False else f"unchecked ({item.get('note') or 'range'})"
            label = item.get("name") or item.get("address") or "?"
            lines.append(f"- {label} ({item.get('address', '?')}): {state}")
        return "\n".join(lines)

    async def _overview_report(self) -> str:
        from routes import dashboard_routes
        from src import service_health

        unraid_url = dashboard_routes._unraid_url()
        unraid_key = dashboard_routes.get_parameter("UNRAID_API_KEY")
        unraid_cert = dashboard_routes.get_parameter("UNRAID_CERTIFICATE") if (unraid_url and unraid_key) else ""
        devices = self._store.home_addresses()

        async def _check_unraid():
            if not unraid_url or not unraid_key:
                return None
            return await dashboard_routes._unraid_status(unraid_url, unraid_key, unraid_cert)

        async def _check_network():
            if not devices:
                return []
            return await asyncio.gather(*(dashboard_routes._ping_device(d) for d in devices))

        health_res, unraid_res, net_res = await asyncio.gather(
            service_health.collect_service_health(),
            _check_unraid(),
            _check_network(),
            return_exceptions=True,
        )

        sections: list[str] = []

        # 1. Open problems
        source = self._problems()
        if source is None:
            sections.append("Open problems: none recorded")
        else:
            groups = source.list()
            open_items = [*(groups.get(NEEDS) or []), *(groups.get(TRYING) or [])]
            if open_items:
                p_lines = [f"Open problems ({len(open_items)}):"]
                for item in open_items[:10]:
                    p_lines.append(f"- [#{item['id']}] {item['status']}: {item['source']}: {item['title']} ({item.get('count', 0)} times)")
                if len(open_items) > 10:
                    p_lines.append(f"- ... and {len(open_items) - 10} more (use what='problems')")
                sections.append("\n".join(p_lines))
            else:
                sections.append("Open problems: none")

        # 2. Laptop GPU + active local models
        data_dir = self._data_path()
        meter, meter_stale = _read_json_file(data_dir / "laptop-meter.json")
        models_state, models_stale = _read_json_file(data_dir / "laptop-models" / "state.json")
        laptop_bits: list[str] = []
        if meter and meter.get("gpu") and meter["gpu"].get("total_mb"):
            gpu = meter["gpu"]
            free_mb = max(0, gpu["total_mb"] - gpu.get("used_mb", 0))
            stale_note = " [STALE]" if meter_stale else ""
            laptop_bits.append(f"GPU{stale_note}: {gpu.get('name', 'GPU')} {gpu.get('used_mb', 0):,} MB used, {free_mb:,} MB free / {gpu['total_mb']:,} MB")
        elif meter:
            laptop_bits.append("GPU: not detected" + (" [STALE]" if meter_stale else ""))
        else:
            laptop_bits.append("Laptop meter: unavailable")
        if models_state:
            srv = models_state.get("server", "unknown")
            stale_note = " [STALE]" if models_stale else ""
            active = [
                f"{m['id']} ({m['status']}, ctx={m.get('context') or '?'})"
                for m in (models_state.get("models") or [])
                if m.get("status") in ("loaded", "loading", "sleeping")
            ]
            laptop_bits.append(f"Local model server{stale_note}: {srv}; active models: {', '.join(active) if active else 'none'}")
        else:
            laptop_bits.append("Local model server: unavailable")
        sections.append("Laptop:\n- " + "\n- ".join(laptop_bits))

        # 3. Services health
        if isinstance(health_res, BaseException):
            sections.append(f"Services: probe error ({health_res})")
        else:
            overall = health_res.get("overall", "unknown")
            bad = [svc for svc in (health_res.get("services") or []) if svc.get("status") in ("degraded", "down")]
            if bad:
                bad_lines = [f"- {svc['name']}: {svc['status']} — {svc.get('detail', '')}" for svc in bad]
                sections.append(f"Services: {overall}\n" + "\n".join(bad_lines))
            else:
                sections.append(f"Services: {overall} (no degraded or down services)")

        # 4. Unraid headline
        if unraid_res is None:
            sections.append("Unraid: not configured")
        elif isinstance(unraid_res, BaseException):
            sections.append(f"Unraid: check failed ({unraid_res})")
        elif not unraid_res.get("connected"):
            sections.append(f"Unraid: disconnected — {unraid_res.get('reason', 'unknown error')}")
        else:
            ver = (unraid_res.get("system") or {}).get("version") or "?"
            load = unraid_res.get("load") or {}
            array = unraid_res.get("array") or {}
            cpu = f"{load['cpu']:.0f}%" if load.get("cpu") is not None else "n/a"
            mem = f"{load['memory']:.0f}%" if load.get("memory") is not None else "n/a"
            headline = f"Unraid {ver}: connected, CPU {cpu}, RAM {mem}, array {array.get('state', '?')} ({_fmt_bytes(array.get('used'))} / {_fmt_bytes(array.get('total'))})"
            warnings: list[str] = []
            for disk in array.get("disks") or []:
                size, d_used, temp = disk.get("size"), disk.get("used"), disk.get("temp")
                if d_used is not None and size and (100.0 * d_used / size) >= _DISK_WARN_PCT:
                    warnings.append(f"{disk['name']} {100.0 * d_used / size:.0f}% full")
                if temp is not None and temp >= _DISK_WARN_TEMP_C:
                    warnings.append(f"{disk['name']} {temp:.0f}°C")
            if warnings:
                headline += f" [WARNINGS: {', '.join(warnings)}]"
            sections.append(headline)

        # 5. Home network
        if isinstance(net_res, BaseException):
            sections.append(f"Home network: check failed ({net_res})")
        elif not net_res:
            sections.append("Home network: no devices configured")
        else:
            online = sum(1 for d in net_res if d.get("online") is True)
            offline_names = [d.get("name") or d.get("address") for d in net_res if d.get("online") is False]
            line = f"Home network: {online}/{len(net_res)} online, {len(offline_names)} offline"
            if offline_names:
                line += f" (offline: {', '.join(offline_names)})"
            sections.append(line)

        return "\n\n".join(sections)

    # ── read_logs ──

    def _read_logs(self, project: dict, arguments: dict) -> str:
        raw_source = arguments.get("source")
        if raw_source is None:
            key = ""
        elif not isinstance(raw_source, str):
            raise ToolError("source must be text")
        else:
            key = raw_source.strip().lower()
        source = _SOURCE_ALIASES.get(key)
        if source is None:
            raise ToolError("source must be one of: app, model_server, project")

        raw_lines = arguments.get("lines")
        if raw_lines is None:
            limit = _DEFAULT_LOG_LINES
        elif isinstance(raw_lines, bool):
            raise ToolError("lines must be a number")
        else:
            try:
                limit = max(1, min(int(raw_lines), _MAX_LOG_LINES))
            except (TypeError, ValueError) as exc:
                raise ToolError("lines must be a number") from exc

        raw_search = arguments.get("search")
        if raw_search is None:
            search = ""
        elif not isinstance(raw_search, str):
            raise ToolError("search must be text")
        else:
            search = raw_search.strip()

        if source == "project":
            proj_arg = arguments.get("project")
            thread_arg = arguments.get("thread_id")
            if proj_arg is not None and not isinstance(proj_arg, str):
                raise ToolError("project must be text")
            if thread_arg is not None and not isinstance(thread_arg, str):
                raise ToolError("thread_id must be text")
            body = self._read_project_log(
                project,
                (proj_arg or "").strip(),
                (thread_arg or "").strip(),
                search,
                limit,
            )
        else:
            rel_path = ("logs", "app.log") if source == "app" else ("laptop-models", "server.log")
            body = self._read_file_log(self._data_path().joinpath(*rel_path), "/".join(rel_path), search, limit)

        return _guard(self._clean(body))

    def _read_file_log(self, path: Path, label: str, search: str, limit: int) -> str:
        if not path.is_file():
            return f"[{label} does not exist yet]"
        try:
            all_lines = _read_tail_lines(path)
        except OSError as exc:
            raise ToolError(f"Could not read {label}: {exc}") from exc
        if not all_lines:
            return f"[{label} is empty]"

        if search:
            matched, hits = _filter_with_context(all_lines, search, limit)
            if not matched:
                return f"[no matches for {search!r} in {label} ({len(all_lines)} lines searched)]"
            header = f"[{label}: {hits} match(es) for {search!r}, showing {len(matched)} line(s) with context]"
            return header + "\n" + "\n".join(matched)

        tail = all_lines[-limit:]
        header = f"[{label}: last {len(tail)} of {len(all_lines)} line(s)]"
        return header + "\n" + "\n".join(tail)

    def _resolve_owned_project(self, caller_project: dict, project_arg: str, thread_id: str) -> tuple[list[dict], Optional[dict]]:
        """Resolve projects strictly within caller_project['owner']."""
        owner = caller_project["owner"]
        if thread_id and not project_arg:
            chat = self._store.get_chat(thread_id)
            if chat is None:
                raise ToolError(f"Thread {thread_id!r} was not found")
            owned = self._store.get_project(chat["project_id"], owner)
            if owned is None:
                raise ToolError(f"Thread {thread_id!r} was not found")
            return [owned], chat

        if project_arg:
            wanted = project_arg.casefold()
            target = self._store.get_project(project_arg, owner)
            if target is None:
                candidates = self._store.list_projects(owner)
                dash = self._store.dashboard_of(owner)
                if dash is not None:
                    candidates = [*candidates, dash]
                target = next((p for p in candidates if p["name"].casefold() == wanted or p["id"] == project_arg), None)
            if target is None:
                raise ToolError(f"Project {project_arg!r} was not found")
            if thread_id:
                chat = self._store.get_chat(thread_id)
                if chat is None or chat["project_id"] != target["id"]:
                    raise ToolError(f"Thread {thread_id!r} was not found in project {target['name']}")
                return [target], chat
            return [target], None

        if not caller_project.get("is_dashboard"):
            if thread_id:
                chat = self._store.get_chat(thread_id)
                if chat is None or chat["project_id"] != caller_project["id"]:
                    raise ToolError(f"Thread {thread_id!r} was not found in project {caller_project['name']}")
                return [caller_project], chat
            return [caller_project], None

        # Dashboard without explicit project: include all non-archived/owned projects + dashboard
        projects = list(self._store.list_projects(owner))
        dash = self._store.dashboard_of(owner)
        if dash is not None:
            projects.append(dash)
        return projects, None

    def _read_project_log(self, caller_project: dict, project_arg: str, thread_id: str, search: str, limit: int) -> str:
        targets, chat = self._resolve_owned_project(caller_project, project_arg, thread_id)
        if not targets:
            return "[no projects found]"

        fetch_limit = max(limit * 5, 500) if search else limit
        events: list[tuple[str, dict]] = []
        for proj in targets:
            for ev in self._store.list_log(proj["id"], chat["id"] if chat else "", limit=fetch_limit):
                events.append((proj["name"], ev))

        events.sort(key=lambda pair: (pair[1].get("created_at", 0), pair[1].get("id", 0)))
        multi = len(targets) > 1

        formatted: list[str] = []
        needle = search.casefold()
        for proj_name, ev in events:
            data_str = json.dumps(ev.get("data") or {}, ensure_ascii=False)
            prefix = f"{proj_name} | " if multi else ""
            line = (
                f"{_fmt_time(ev.get('created_at'))} [{'OK' if ev.get('ok') else 'FAIL'}] "
                f"{prefix}{ev.get('kind', '')} (chat={ev.get('chat_id') or '-'}): {data_str}"
            )
            if not needle or needle in line.casefold():
                formatted.append(line)

        if not formatted:
            scope = f"thread {thread_id}" if thread_id else (targets[0]["name"] if len(targets) == 1 else "projects")
            return f"[no matching log events in {scope}]"

        tail = formatted[-limit:]
        scope = f"thread {thread_id}" if thread_id else (targets[0]["name"] if len(targets) == 1 else "all your projects")
        header = f"[project log ({scope}): showing {len(tail)} event(s)]"
        return header + "\n" + "\n".join(tail)
