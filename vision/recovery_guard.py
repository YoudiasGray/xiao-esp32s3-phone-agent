"""Recovery guard, deterministic step/task timeouts, and target-verified AirPlay reconnect.

Safety invariants:
1. Never blind-click an AirPlay receiver row when visual/OCR target verification
   is unavailable (`require_target_verification=True` by default -> "可以不做，不能做错").
2. Every step, recovery wait, and entire task enforces deterministic deadlines and
   surfaces an interactive confirmation modal (`InterventionStore`) so tasks exit
   cleanly rather than hanging silently.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, TypeVar
import uuid

from mcp_server.audit_logger import default_log_dir
from mcp_server.settings_store import DEFAULT_PLATFORM_SETTINGS, PlatformSettingsStore
from vision.screen_capture import find_latest_live_frame

T = TypeVar("T")

LOCK_SCREEN_PHRASES = (
    "向上轻扫以解锁",
    "滑动来解锁",
    "轻扫以解锁",
    "输入密码",
    "使用面容",
    "面容id",
    "swipe up to unlock",
    "enter passcode",
    "face id",
)

VALID_INTERVENTION_DECISIONS = {"retry", "extend", "abort", "hid_open_mirror"}


class TaskTimeoutError(RuntimeError):
    """Raised when overall task execution or recovery wait exceeds its deadline."""


class StepTimeoutError(TaskTimeoutError):
    """Raised when a single guarded step exceeds `step_timeout_sec`."""


class TaskAbortedByUserError(RuntimeError):
    """Raised when the user aborts a paused/blocked task from the Web monitor."""


def detect_lock_screen(tokens: list[Any] | None) -> bool:
    """Return True if OCR tokens match standard iOS Lock Screen text cues."""
    if not tokens:
        return False
    joined_parts: list[str] = []
    for tok in tokens:
        if isinstance(tok, str):
            joined_parts.append(tok)
        elif isinstance(tok, dict):
            joined_parts.append(str(tok.get("text") or tok.get("t") or ""))
        else:
            joined_parts.append(str(getattr(tok, "text", "")))
    compact = "".join(joined_parts).replace(" ", "").lower()
    return any(phrase.replace(" ", "").lower() in compact for phrase in LOCK_SCREEN_PHRASES)


def default_intervention_path(log_dir: Path | str | None = None) -> Path:
    base = Path(log_dir) if log_dir is not None else default_log_dir()
    return base / "runtime_intervention.json"


class InterventionStore:
    """Thread-safe JSON persistence for interactive pause/recovery confirmation modals."""

    def __init__(
        self,
        *,
        log_dir: Path | str | None = None,
        file_path: Path | str | None = None,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self._explicit_path = (
            Path(file_path)
            if file_path is not None
            else (Path(log_dir) / "runtime_intervention.json" if log_dir is not None else None)
        )
        self._lock = threading.Lock()
        self._now = now_fn or time.time

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else default_intervention_path()

    def _read_unlocked(self) -> dict[str, Any] | None:
        p = self.path
        if not p.is_file():
            return None
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(p)

    def _with_expiry_check(self, rec: dict[str, Any] | None) -> dict[str, Any] | None:
        if rec is None:
            return None
        out = dict(rec)
        if out.get("status") == "pending":
            now = float(self._now())
            expires_at = float(out.get("expires_at", 0.0))
            rem = max(0, int(round(expires_at - now)))
            out["remaining_sec"] = rem
            if now >= expires_at:
                out["status"] = "timed_out"
                out["remaining_sec"] = 0
                out["resolved_at"] = now
                out["resolution_note"] = "等待用户确认超时，已自动退出。"
                self._write_unlocked(out)
        else:
            out["remaining_sec"] = 0
        return out

    def open_intervention(
        self,
        *,
        kind: str,
        title: str,
        detail: str,
        step_name: str = "",
        timeout_sec: int = 120,
        options: list[str] | None = None,
        task_name: str = "",
    ) -> dict[str, Any]:
        """Create or replace the active pending confirmation prompt."""
        with self._lock:
            now = float(self._now())
            ttl = max(1, int(timeout_sec))
            rec: dict[str, Any] = {
                "id": f"int_{uuid.uuid4().hex[:10]}",
                "status": "pending",
                "kind": kind,
                "task_name": task_name,
                "step_name": step_name,
                "title": title,
                "detail": detail,
                "options": list(options or ["retry", "extend", "hid_open_mirror", "abort"]),
                "decision": None,
                "decision_note": "",
                "created_at": now,
                "updated_at": now,
                "expires_at": now + ttl,
                "remaining_sec": ttl,
            }
            self._write_unlocked(rec)
            return dict(rec)

    def get_active(self) -> dict[str, Any] | None:
        """Return active pending (or recently timed-out) intervention with remaining_sec."""
        with self._lock:
            rec = self._read_unlocked()
            return self._with_expiry_check(rec)

    def submit_decision(
        self,
        intervention_id: str | None,
        decision: str,
        *,
        extend_sec: int = 120,
        note: str = "",
    ) -> dict[str, Any]:
        """Record user confirmation decision (`retry` | `extend` | `abort` | `hid_open_mirror`)."""
        norm = str(decision or "").strip().lower()
        if norm not in VALID_INTERVENTION_DECISIONS:
            raise ValueError(f"Unsupported intervention decision: {decision!r}")

        with self._lock:
            rec = self._with_expiry_check(self._read_unlocked())
            if rec is None:
                raise LookupError("No active intervention found")
            if intervention_id and rec.get("id") != intervention_id:
                raise LookupError(f"Intervention ID mismatch: {intervention_id}")
            if rec.get("status") != "pending":
                raise RuntimeError(f"Intervention already closed with status={rec.get('status')}")

            now = float(self._now())
            rec["decision"] = norm
            rec["decision_note"] = note
            rec["updated_at"] = now
            if norm == "extend":
                extra = max(15, min(900, int(extend_sec)))
                rec["expires_at"] = max(float(rec.get("expires_at", now)), now) + extra
                rec["remaining_sec"] = int(round(rec["expires_at"] - now))
            elif norm == "abort":
                rec["status"] = "aborted"
                rec["remaining_sec"] = 0
                rec["resolved_at"] = now
            self._write_unlocked(rec)
            return dict(rec)

    def update_detail(self, intervention_id: str, detail: str, *, clear_decision: bool = False) -> dict[str, Any] | None:
        with self._lock:
            rec = self._read_unlocked()
            if rec is None or rec.get("id") != intervention_id:
                return None
            rec["detail"] = detail
            rec["updated_at"] = float(self._now())
            if clear_decision:
                rec["decision"] = None
            self._write_unlocked(rec)
            return self._with_expiry_check(rec)

    def resolve(self, intervention_id: str, *, outcome: str = "resolved", detail: str = "") -> dict[str, Any] | None:
        """Close an intervention cleanly once recovered, aborted, or timed out."""
        with self._lock:
            rec = self._read_unlocked()
            if rec is None or (intervention_id and rec.get("id") != intervention_id):
                return None
            now = float(self._now())
            rec["status"] = outcome
            rec["remaining_sec"] = 0
            rec["resolved_at"] = now
            rec["updated_at"] = now
            if detail:
                rec["resolution_note"] = detail
            self._write_unlocked(rec)
            return dict(rec)


@dataclass
class AirPlayReconnectResult:
    ok: bool
    stage: str
    reason: str
    action_taken: str
    ble_connected: bool = False
    ble_encrypted: bool = False
    frame_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _snapshot_latest_frame(live_dir: Path) -> tuple[str, float]:
    latest, age = find_latest_live_frame(live_dir=live_dir)
    if latest is None:
        return "", -1.0
    try:
        return str(latest), latest.stat().st_mtime
    except OSError:
        return str(latest), -1.0


def attempt_safe_airplay_reconnect(
    transport: Any,
    live_dir: Path | str,
    recovery_cfg: dict[str, Any] | None = None,
    *,
    verify_target_fn: Callable[[str], tuple[float, float] | None] | None = None,
    probe_sec: float = 2.5,
    open_picker_even_if_blind: bool = True,
    sleep_fn: Callable[[float], None] | None = None,
) -> AirPlayReconnectResult:
    """Safely check BLE, probe live AirPlay frames, and optionally open/click Control Center Mirroring.

    Never clicks any receiver row blindly if `require_target_verification` is True
    and `verify_target_fn` cannot visually confirm `airplay_target_name`.
    """
    cfg = {
        **DEFAULT_PLATFORM_SETTINGS["recovery"],
        **(recovery_cfg or {}),
    }
    target_dir = Path(live_dir)
    slp = sleep_fn or time.sleep
    target_name = str(cfg.get("airplay_target_name") or "XIAO-Phone-Agent").strip()
    require_verify = bool(cfg.get("require_target_verification", True))

    # 1. Hardware BLE security gate (never operate HID over unencrypted/dropped link).
    ble_cfg = transport.request("config_get")
    ble_conn = bool(ble_cfg.get("ble_connected"))
    ble_enc = bool(ble_cfg.get("ble_encrypted"))
    if not ble_cfg.get("ok") or not ble_conn or not ble_enc:
        return AirPlayReconnectResult(
            ok=False,
            stage="ble_check",
            reason="ble_disconnected_or_unencrypted",
            action_taken="none",
            ble_connected=ble_conn,
            ble_encrypted=ble_enc,
        )

    # 2. Harmless wake probe to verify whether AirPlay is simply sleeping/static.
    before_path, before_mtime = _snapshot_latest_frame(target_dir)
    transport.request("mouse_goto", x=0.52, y=0.50)
    probe_deadline = time.monotonic() + max(0.2, float(probe_sec))
    while time.monotonic() < probe_deadline:
        cur_path, cur_mtime = _snapshot_latest_frame(target_dir)
        if cur_path and (cur_path != before_path or cur_mtime > before_mtime):
            return AirPlayReconnectResult(
                ok=True,
                stage="probe",
                reason="frame_resumed_on_wake_probe",
                action_taken="mouse_goto_probe",
                ble_connected=True,
                ble_encrypted=True,
                frame_path=cur_path,
            )
        slp(0.25)

    # 3. Require explicit opt-in before operating Control Center via HID.
    if not bool(cfg.get("auto_hid_reconnect_airplay", False)):
        return AirPlayReconnectResult(
            ok=False,
            stage="policy_check",
            reason="auto_hid_reconnect_disabled",
            action_taken="wake_probe_only",
            ble_connected=True,
            ble_encrypted=True,
        )

    if verify_target_fn is None and require_verify and not open_picker_even_if_blind:
        return AirPlayReconnectResult(
            ok=False,
            stage="target_verification",
            reason="target_unverifiable_blind",
            action_taken="refused_before_hid",
            ble_connected=True,
            ble_encrypted=True,
        )

    # 4. Pull down Control Center and open Screen Mirroring picker using compact (<90B) HID calls.
    sx = float(cfg.get("cc_swipe_start_x", 0.85))
    sy = float(cfg.get("cc_swipe_start_y", 0.02))
    ey = float(cfg.get("cc_swipe_end_y", 0.35))
    mx = float(cfg.get("cc_mirror_x", 0.38))
    my = float(cfg.get("cc_mirror_y", 0.43))

    transport.request("swipe", x1=sx, y1=sy, x2=sx, y2=ey, duration_ms=340, hold_end_ms=120)
    slp(0.8)
    transport.request("mouse_goto", x=round(min(0.95, mx + 0.06), 3), y=round(my, 3))
    slp(0.08)
    transport.request(
        "tap",
        x=round(mx, 3),
        y=round(my, 3),
        wake_nudge=False,
        pre_delay_ms=180,
        hold_ms=100,
    )
    slp(0.9)

    # 5. Strict target-verification gate ("可以不做，不能做错").
    if verify_target_fn is None:
        reason = "target_unverifiable_blind" if require_verify else "no_target_verifier"
        return AirPlayReconnectResult(
            ok=False,
            stage="target_verification",
            reason=reason,
            action_taken="opened_mirror_picker_only",
            ble_connected=True,
            ble_encrypted=True,
        )

    coords = verify_target_fn(target_name)
    if coords is None:
        return AirPlayReconnectResult(
            ok=False,
            stage="target_verification",
            reason="target_not_found_in_picker",
            action_taken="opened_mirror_picker_only",
            ble_connected=True,
            ble_encrypted=True,
        )

    tx, ty = float(coords[0]), float(coords[1])
    transport.request("mouse_goto", x=round(min(0.95, tx + 0.06 if tx < 0.85 else tx - 0.06), 3), y=round(ty, 3))
    slp(0.08)
    transport.request(
        "tap",
        x=round(tx, 3),
        y=round(ty, 3),
        wake_nudge=False,
        pre_delay_ms=180,
        hold_ms=100,
    )

    wait_deadline = time.monotonic() + 6.0
    while time.monotonic() < wait_deadline:
        cur_path, cur_mtime = _snapshot_latest_frame(target_dir)
        if cur_path and (cur_path != before_path or cur_mtime > before_mtime):
            # Dismiss Control Center overlay once verified AirPlay stream is flowing.
            transport.request("tap", x=0.50, y=0.90, wake_nudge=True, pre_delay_ms=110, hold_ms=65)
            slp(0.6)
            return AirPlayReconnectResult(
                ok=True,
                stage="target_verified_click",
                reason="reconnected_after_target_verification",
                action_taken="connected_verified_target",
                ble_connected=True,
                ble_encrypted=True,
                frame_path=cur_path,
            )
        slp(0.3)

    return AirPlayReconnectResult(
        ok=False,
        stage="stream_wait",
        reason="stream_did_not_start_after_target_click",
        action_taken="clicked_verified_target",
        ble_connected=True,
        ble_encrypted=True,
    )


class TaskGuard:
    """Enforces task/step deadlines and pause/confirm/resume recovery around vision loops."""

    def __init__(
        self,
        *,
        task_name: str,
        settings: dict[str, Any] | None = None,
        settings_store: PlatformSettingsStore | None = None,
        intervention_store: InterventionStore | None = None,
        live_dir: Path | str | None = None,
        log_dir: Path | str | None = None,
        now_fn: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.task_name = task_name
        self._now = now_fn or time.time
        self._sleep = sleep_fn or time.sleep
        self.settings_store = settings_store or PlatformSettingsStore()
        self._explicit_settings = settings
        self.recovery_cfg = self._load_recovery_cfg()
        self.intervention_store = intervention_store or InterventionStore(
            log_dir=log_dir, now_fn=self._now
        )
        self.live_dir = Path(live_dir) if live_dir is not None else None
        self.started_at = float(self._now())
        self.task_deadline = self.started_at + int(self.recovery_cfg["task_timeout_sec"])

    def _load_recovery_cfg(self) -> dict[str, Any]:
        if self._explicit_settings is not None:
            raw = self._explicit_settings.get("recovery", self._explicit_settings)
            return {**DEFAULT_PLATFORM_SETTINGS["recovery"], **(raw if isinstance(raw, dict) else {})}
        return self.settings_store.get()["recovery"]

    def check_task_timeout(self, step_name: str = "") -> float:
        remaining = self.task_deadline - float(self._now())
        if remaining <= 0:
            ctx = f" (at {step_name})" if step_name else ""
            raise TaskTimeoutError(
                f"Task '{self.task_name}' exceeded task_timeout_sec={self.recovery_cfg['task_timeout_sec']}s{ctx}"
            )
        return remaining

    def run_step_with_timeout(
        self,
        step_name: str,
        fn: Callable[[], T],
        *,
        timeout_sec: float | None = None,
    ) -> T:
        rem_task = self.check_task_timeout(step_name)
        step_cap = float(timeout_sec if timeout_sec is not None else self.recovery_cfg["step_timeout_sec"])
        eff_timeout = min(rem_task, step_cap)
        ex = ThreadPoolExecutor(max_workers=1)
        fut = ex.submit(fn)
        try:
            return fut.result(timeout=eff_timeout)
        except FuturesTimeoutError as exc:
            raise StepTimeoutError(
                f"Step '{step_name}' timed out after {round(eff_timeout, 1)}s"
            ) from exc
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _unpack_capture(cap_result: Any) -> tuple[bool, str, str]:
        if isinstance(cap_result, dict):
            return (
                bool(cap_result.get("ok")),
                str(cap_result.get("path") or ""),
                str(cap_result.get("error") or ""),
            )
        return (
            bool(getattr(cap_result, "ok", False)),
            str(getattr(cap_result, "path", "") or ""),
            str(getattr(cap_result, "error", "") or ""),
        )

    def _probe_screen(
        self,
        capture_fn: Callable[[], Any],
        ocr_fn: Callable[[str], Any] | None,
    ) -> tuple[bool, Any, list[Any], str, str]:
        cap = capture_fn()
        ok, fpath, err = self._unpack_capture(cap)
        if not ok or not fpath:
            return False, cap, [], "airplay_disconnected", err or "未检测到实时 AirPlay 画面"
        tokens: list[Any] = []
        if ocr_fn is not None:
            ocr_out = ocr_fn(fpath)
            if isinstance(ocr_out, tuple) and len(ocr_out) == 2:
                _, tokens = ocr_out
            else:
                tokens = list(ocr_out or [])
            if detect_lock_screen(tokens):
                return False, cap, tokens, "lock_screen", "检测到 iPhone 处于锁屏界面，请解锁后继续"
        return True, cap, tokens, "", ""

    def ensure_ready(
        self,
        capture_fn: Callable[[], Any],
        *,
        ocr_fn: Callable[[str], Any] | None = None,
        transport: Any = None,
        verify_target_fn: Callable[[str], tuple[float, float] | None] | None = None,
        step_name: str = "",
        poll_interval_sec: float = 1.0,
    ) -> tuple[Any, list[Any]]:
        """Verify live unlocked frame; pause with interactive Web modal & resume or exit cleanly."""
        self.recovery_cfg = self._load_recovery_cfg()
        rem = self.check_task_timeout(step_name)
        healthy, cap, tokens, issue_kind, issue_detail = self._probe_screen(capture_fn, ocr_fn)
        if healthy:
            return cap, tokens

        # One automatic safe reconnect attempt when AirPlay dropped and opt-in is enabled.
        reconnect_note = ""
        if issue_kind == "airplay_disconnected" and transport is not None and self.live_dir is not None:
            if bool(self.recovery_cfg.get("auto_hid_reconnect_airplay", False)):
                rc = attempt_safe_airplay_reconnect(
                    transport,
                    self.live_dir,
                    self.recovery_cfg,
                    verify_target_fn=verify_target_fn,
                    open_picker_even_if_blind=True,
                    sleep_fn=self._sleep,
                )
                if rc.ok:
                    healthy, cap, tokens, issue_kind, issue_detail = self._probe_screen(capture_fn, ocr_fn)
                    if healthy:
                        return cap, tokens
                reconnect_note = (
                    f"（自动重连策略反馈：{rc.reason} / 动作：{rc.action_taken}）"
                )

        wait_sec = min(int(self.recovery_cfg["recovery_wait_timeout_sec"]), max(1, int(rem)))
        title = (
            "手机已锁屏，等待人工解锁"
            if issue_kind == "lock_screen"
            else "AirPlay 画面中断，等待重连"
        )
        inv = self.intervention_store.open_intervention(
            kind=issue_kind,
            title=title,
            detail=f"{issue_detail}{reconnect_note}",
            step_name=step_name,
            timeout_sec=wait_sec,
            options=["retry", "extend", "hid_open_mirror", "abort"],
            task_name=self.task_name,
        )
        inv_id = inv["id"]

        while True:
            cur = self.intervention_store.get_active()
            if cur is None or cur.get("status") == "timed_out":
                raise TaskTimeoutError(
                    f"Recovery wait timed out for '{self.task_name}' at '{step_name}': {issue_kind}"
                )
            if cur.get("status") == "aborted" or cur.get("decision") == "abort":
                self.intervention_store.resolve(inv_id, outcome="aborted", detail="用户主动中止任务")
                raise TaskAbortedByUserError(
                    f"Task '{self.task_name}' aborted by user during '{step_name}'"
                )

            decision = cur.get("decision")
            if decision == "extend":
                new_exp = float(cur.get("expires_at", self._now()))
                if new_exp > self.task_deadline:
                    self.task_deadline = new_exp + 30.0
                self.intervention_store.update_detail(
                    inv_id,
                    f"{issue_detail}（已延长等待）",
                    clear_decision=True,
                )
            elif decision == "hid_open_mirror":
                if transport is not None and self.live_dir is not None:
                    manual_cfg = {**self.recovery_cfg, "auto_hid_reconnect_airplay": True}
                    rc = attempt_safe_airplay_reconnect(
                        transport,
                        self.live_dir,
                        manual_cfg,
                        verify_target_fn=verify_target_fn,
                        probe_sec=1.0,
                        open_picker_even_if_blind=True,
                        sleep_fn=self._sleep,
                    )
                    msg = f"手动安全镜像操作：{rc.action_taken}（{rc.reason}）"
                else:
                    msg = "当前运行模式未连接控制通道，请在手机控制中心手动点击镜像。"
                self.intervention_store.update_detail(inv_id, msg, clear_decision=True)
            elif decision == "retry":
                self.intervention_store.update_detail(inv_id, issue_detail, clear_decision=True)

            healthy, cap, tokens, next_kind, next_detail = self._probe_screen(capture_fn, ocr_fn)
            if healthy:
                self.intervention_store.resolve(
                    inv_id, outcome="resolved", detail="画面与解锁状态已恢复，继续执行"
                )
                return cap, tokens
            issue_kind = next_kind or issue_kind
            issue_detail = next_detail or issue_detail

            if float(self._now()) >= self.task_deadline:
                self.intervention_store.resolve(inv_id, outcome="timed_out", detail="达到任务总超时上限")
                raise TaskTimeoutError(f"Task '{self.task_name}' exceeded task_timeout_sec")

            self._sleep(max(0.05, float(poll_interval_sec)))
