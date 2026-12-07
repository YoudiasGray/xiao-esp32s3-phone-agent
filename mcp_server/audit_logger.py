"""Structured execution audit logger and session report generator."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any
import uuid

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LOG_DIR = REPO_ROOT / "logs"

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_log_dir() -> Path:
    env = os.environ.get("XIAO_AUDIT_LOG_DIR", "").strip()
    return Path(env) if env else DEFAULT_LOG_DIR


def _safe_copy_json(data: Any) -> Any:
    return json.loads(json.dumps(data, ensure_ascii=False, default=str))


def _summarize_result(action: str, result: Any) -> tuple[bool, str]:
    if isinstance(result, dict):
        ok = bool(result.get("ok", True))
        if not ok:
            return False, str(result.get("error") or result.get("hint") or "failed")[:240]
        if action == "capture_screen":
            return True, f"{result.get('source', '')} {result.get('width', 0)}x{result.get('height', 0)}".strip()
        if action == "scroll_capture_series":
            return True, (
                f"pages={result.get('page_count', 0)} "
                f"backtracks={result.get('backtrack_count', 0)} "
                f"reason={result.get('bottom_reason', '')}"
            ).strip()
        if action == "phone_keep_awake":
            return True, (
                f"enabled={result.get('keep_awake_enabled', '')} "
                f"interval={result.get('keep_awake_interval_sec', '')}s"
            ).strip()
        if action in ("platform_settings_get", "platform_settings_update"):
            return True, action
        if action == "phone_spotlight_run":
            return True, (
                f"query={result.get('query', '')} "
                f"enters={result.get('enter_count', 0)}"
            ).strip()
        if action == "phone_check_connection":
            ap = result.get("airplay") or {}
            ble = result.get("ble") or {}
            return True, (
                f"ble={ble.get('connected', False)} "
                f"airplay={ap.get('status', 'unknown')}"
            ).strip()
        if action == "android_list_apps":
            return True, f"count={result.get('count', 0)}"
        if action == "playbook_search":
            hits = result.get("results") or []
            top_id = hits[0].get("id") if hits else "none"
            return True, f"match={result.get('match_level', 'none')} top={top_id}"
        return True, "ok"
    return True, "ok"


def _build_overlay(action: str, args: dict[str, Any]) -> dict[str, Any] | None:
    if action == "phone_tap" and "x" in args and "y" in args:
        return {
            "type": "tap",
            "x": float(args["x"]),
            "y": float(args["y"]),
            "label": f"TAP ({float(args['x']):.3f}, {float(args['y']):.3f})",
        }
    if action == "phone_long_press" and "x" in args and "y" in args:
        return {
            "type": "long_press",
            "x": float(args["x"]),
            "y": float(args["y"]),
            "ms": int(args.get("ms", 700)),
            "label": f"LONG PRESS ({float(args['x']):.3f}, {float(args['y']):.3f})",
        }
    if action == "phone_swipe" and all(k in args for k in ("x1", "y1", "x2", "y2")):
        return {
            "type": "swipe",
            "x1": float(args["x1"]),
            "y1": float(args["y1"]),
            "x2": float(args["x2"]),
            "y2": float(args["y2"]),
            "label": (
                f"SWIPE ({float(args['x1']):.2f},{float(args['y1']):.2f})"
                f" -> ({float(args['x2']):.2f},{float(args['y2']):.2f})"
            ),
        }
    if action == "phone_goto" and "x" in args and "y" in args:
        return {
            "type": "goto",
            "x": float(args["x"]),
            "y": float(args["y"]),
            "label": f"GOTO ({float(args['x']):.3f}, {float(args['y']):.3f})",
        }
    if action == "phone_key_tap":
        mods = "+".join(args.get("mods") or [])
        key = str(args.get("key") or "")
        combo = f"{mods}+{key}" if mods else key
        return {"type": "key", "label": f"KEY {combo}".strip()}
    if action == "phone_type_text":
        txt = str(args.get("text") or "")
        preview = txt if len(txt) <= 24 else f"{txt[:21]}..."
        return {"type": "key", "label": f"TYPE {preview}"}
    return None


def _render_report_markdown(session: dict[str, Any]) -> str:
    lines = [
        f"# 执行审计报告：{session.get('session_id', '')}",
        "",
        f"- **请求内容**：{session.get('request', '') or '-'}",
        f"- **目标平台**：`{session.get('platform', 'ios')}`",
        f"- **关联 Playbook**：`{session.get('playbook_id', '') or '无'}`",
        f"- **状态**：`{session.get('status', 'running')}`",
        f"- **开始时间**：{session.get('started_at', '')}",
        f"- **结束时间**：{session.get('ended_at', '') or '-'}",
        f"- **总步数**：{session.get('step_count', 0)}",
        "",
        "## 分析与决策",
        session.get("analysis") or "（未填写分析说明）",
        "",
        "## 执行计划",
        session.get("plan") or "（按上下文动态决策执行）",
        "",
        "## 逐步执行明细",
    ]
    steps = session.get("steps") or []
    if not steps:
        lines.append("- （暂无动作记录）")
    for st in steps:
        status_str = "OK" if st.get("ok") else "FAIL"
        args_json = json.dumps(st.get("args") or {}, ensure_ascii=False)
        line = (
            f"{st.get('seq')}. `[{status_str}]` **{st.get('action')}** "
            f"({st.get('elapsed_ms', 0)} ms) | 参数: `{args_json}` | 结果: {st.get('summary', '')}"
        )
        if st.get("frame_file"):
            line += f" | 截图: `frames/{st['frame_file']}`"
        if st.get("note"):
            line += f" | 备注: {st['note']}"
        lines.append(line)

    lines.extend(
        [
            "",
            "## 实际结果与复盘",
            f"- **实际结果**：{session.get('actual_outcome') or '（待补充）'}",
            f"- **经验沉淀**：{session.get('lessons') or '（无）'}",
            "",
        ]
    )
    return "\n".join(lines)


class AuditLogger:
    """Thread-safe structured audit trail for every AI request and HID action."""

    def __init__(self, log_dir: Path | str | None = None) -> None:
        self._explicit_dir = Path(log_dir) if log_dir is not None else None
        self._lock = threading.Lock()
        self._active_session_id: str | None = None

    @property
    def log_dir(self) -> Path:
        return self._explicit_dir if self._explicit_dir is not None else default_log_dir()

    @property
    def sessions_dir(self) -> Path:
        return self.log_dir / "sessions"

    @property
    def latest_action_path(self) -> Path:
        return self.log_dir / "latest_action.json"

    def _session_dir(self, session_id: str) -> Path:
        if not SAFE_ID_RE.match(session_id) or ".." in session_id:
            raise ValueError(f"invalid session_id: {session_id}")
        return self.sessions_dir / session_id

    def _write_json(self, path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(path)

    def _create_session_unlocked(
        self,
        request: str,
        platform: str = "ios",
        analysis: str = "",
        plan: str = "",
        playbook_id: str = "",
        status: str = "running",
    ) -> dict[str, Any]:
        ts_prefix = datetime.now().strftime("%Y%m%d_%H%M%S")
        short = uuid.uuid4().hex[:6]
        session_id = f"{ts_prefix}_{short}"
        sdir = self._session_dir(session_id)
        (sdir / "frames").mkdir(parents=True, exist_ok=True)

        session: dict[str, Any] = {
            "session_id": session_id,
            "request": request,
            "platform": (platform or "ios").strip().lower(),
            "analysis": analysis,
            "plan": plan,
            "playbook_id": playbook_id,
            "status": status,
            "actual_outcome": "",
            "lessons": "",
            "started_at": _now_iso(),
            "ended_at": "",
            "step_count": 0,
            "steps": [],
        }
        self._write_json(sdir / "session.json", session)
        (sdir / "events.jsonl").write_text("", encoding="utf-8")
        self._active_session_id = session_id
        return session

    def start_session(
        self,
        request: str,
        platform: str = "ios",
        analysis: str = "",
        plan: str = "",
        playbook_id: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            session = self._create_session_unlocked(
                request=request,
                platform=platform,
                analysis=analysis,
                plan=plan,
                playbook_id=playbook_id,
            )
            return {
                "ok": True,
                "session_id": session["session_id"],
                "session_dir": str(self._session_dir(session["session_id"])),
                "session": _safe_copy_json(session),
            }

    def log_action(
        self,
        action: str,
        args: dict[str, Any] | None,
        result: Any,
        elapsed_ms: int = 0,
        frame_path: str | Path | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        clean_args = _safe_copy_json(args or {})
        clean_result = _safe_copy_json(result)
        ok, summary = _summarize_result(action, clean_result)
        overlay = _build_overlay(action, clean_args)

        with self._lock:
            if self._active_session_id is None:
                self._create_session_unlocked(
                    request=f"隐式会话 ({action})",
                    platform="ios",
                    analysis="未提前调用 session_start，已自动开启记录。",
                )
            sid = self._active_session_id or ""
            sdir = self._session_dir(sid)
            sjson_path = sdir / "session.json"
            session = json.loads(sjson_path.read_text(encoding="utf-8"))

            seq = int(session.get("step_count", 0)) + 1
            copied_frame_name = ""
            if frame_path:
                src = Path(frame_path)
                if src.is_file():
                    ext = src.suffix.lower() or ".png"
                    copied_frame_name = f"step_{seq:03d}{ext}"
                    dst = sdir / "frames" / copied_frame_name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

            now = _now_iso()
            event = {
                "seq": seq,
                "timestamp": now,
                "action": action,
                "args": clean_args,
                "ok": ok,
                "summary": summary,
                "elapsed_ms": int(elapsed_ms),
                "frame_file": copied_frame_name,
                "note": note,
                "overlay": overlay,
                "result": clean_result,
            }

            with (sdir / "events.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")

            session["step_count"] = seq
            session.setdefault("steps", []).append(event)
            self._write_json(sjson_path, session)

            latest_payload = {
                "timestamp": now,
                "session_id": sid,
                "action": action,
                "args": clean_args,
                "ok": ok,
                "summary": summary,
                "elapsed_ms": int(elapsed_ms),
                "frame_file": copied_frame_name,
                "overlay": overlay,
            }
            self._write_json(self.latest_action_path, latest_payload)
            return event

    def finish_session(
        self,
        status: str = "completed",
        actual_outcome: str = "",
        lessons: str = "",
        session_id: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            sid = (session_id or "").strip() or (self._active_session_id or "")
            if not sid:
                return {"ok": False, "error": "no_active_session"}
            sdir = self._session_dir(sid)
            sjson_path = sdir / "session.json"
            if not sjson_path.is_file():
                return {"ok": False, "error": f"session_not_found: {sid}"}

            session = json.loads(sjson_path.read_text(encoding="utf-8"))
            session["status"] = (status or "completed").strip()
            if actual_outcome:
                session["actual_outcome"] = actual_outcome
            if lessons:
                session["lessons"] = lessons
            session["ended_at"] = _now_iso()
            self._write_json(sjson_path, session)

            report_path = sdir / "report.md"
            report_path.write_text(_render_report_markdown(session), encoding="utf-8")

            if self._active_session_id == sid:
                self._active_session_id = None

            return {
                "ok": True,
                "session_id": sid,
                "report_path": str(report_path.resolve()),
                "session": _safe_copy_json(session),
            }

    def list_sessions(self, limit: int = 15) -> list[dict[str, Any]]:
        sroot = self.sessions_dir
        if not sroot.is_dir():
            return []
        dirs = [d for d in sroot.iterdir() if d.is_dir() and (d / "session.json").is_file()]
        dirs.sort(key=lambda d: d.name, reverse=True)
        items: list[dict[str, Any]] = []
        for d in dirs[: max(1, int(limit or 15))]:
            try:
                raw = json.loads((d / "session.json").read_text(encoding="utf-8"))
                items.append(
                    {
                        "session_id": raw.get("session_id", d.name),
                        "request": raw.get("request", ""),
                        "platform": raw.get("platform", ""),
                        "playbook_id": raw.get("playbook_id", ""),
                        "status": raw.get("status", ""),
                        "started_at": raw.get("started_at", ""),
                        "ended_at": raw.get("ended_at", ""),
                        "step_count": raw.get("step_count", 0),
                        "actual_outcome": raw.get("actual_outcome", ""),
                    }
                )
            except Exception:
                continue
        return items

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        sid = (session_id or "").strip()
        if not sid:
            return None
        try:
            sdir = self._session_dir(sid)
        except ValueError:
            return None
        sjson_path = sdir / "session.json"
        if not sjson_path.is_file():
            return None
        data = json.loads(sjson_path.read_text(encoding="utf-8"))
        frames_dir = sdir / "frames"
        frame_files = (
            sorted(p.name for p in frames_dir.iterdir() if p.is_file())
            if frames_dir.is_dir()
            else []
        )
        data["frame_files"] = frame_files
        report_path = sdir / "report.md"
        data["report_path"] = str(report_path.resolve()) if report_path.is_file() else ""
        return data

    def get_latest_action(self) -> dict[str, Any]:
        p = self.latest_action_path
        if not p.is_file():
            return {}
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
