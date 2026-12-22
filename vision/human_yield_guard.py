"""Passive, strictly read-only Human-Yield Guard for physical phone agents.

Whenever the user switches away to another app, locks the screen, triggers an
auth/CAPTCHA prompt, or manually scrolls/navigates between two automated HID
actions, `HumanYieldGuard` immediately freezes all HID output and polls live
mirror frames read-only until the user returns to the target app and the screen
stays still for `stable_polls` consecutive polls.

Zero app-specific or personal data lives here; callers supply `target_keywords`
and optional callbacks (`on_auth_notify`, `on_event`, `on_yield_state_change`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Callable

AUTH_GATE_KEYWORDS: tuple[str, ...] = (
    "面容",
    "密码登录",
    "滑块",
    "验证码",
    "刷脸",
    "请登录",
    "重新登录",
    "登录失效",
    "安全验证",
)


class HumanYieldResumed(RuntimeError):
    """Raised when `HumanYieldGuard` paused for user activity and resumed on a fresh screen."""

    def __init__(self, boxes: list[Any], reason: str = "resumed") -> None:
        super().__init__(f"HUMAN_YIELD_RESUMED:{reason}")
        self.boxes = boxes
        self.reason = reason


def _extract_text(tok: Any) -> str:
    if isinstance(tok, str):
        return tok
    if isinstance(tok, dict):
        return str(tok.get("text") or tok.get("t") or "")
    return str(getattr(tok, "text", ""))


def frame_mae(p1: Path, p2: Path) -> float:
    """Mean absolute RGB diff ignoring top status bar and right scrollbar edge."""
    from PIL import Image, ImageChops, ImageStat

    with Image.open(p1) as im1, Image.open(p2) as im2:
        w, h = im1.size
        box = (0, int(h * 0.08), int(w * 0.94), int(h * 0.96))
        c1 = im1.crop(box).convert("RGB").resize((160, 280))
        c2 = im2.crop(box).convert("RGB").resize((160, 280))
        stat = ImageStat.Stat(ImageChops.difference(c1, c2))
        return sum(stat.mean) / 3.0


def is_blank_frame(img_path: Path) -> bool:
    """Detect locked / black / privacy-blanked mirror screen."""
    from PIL import Image, ImageStat

    with Image.open(img_path) as im:
        stat = ImageStat.Stat(im.convert("L").resize((80, 140)))
        return stat.mean[0] < 8.0 or stat.stddev[0] < 4.0


@dataclass
class HumanYieldGuard:
    """Generic passive foreground yield guard reusable across all apps and MCP tools."""

    target_keywords: tuple[str, ...] = ()
    poll_interval_sec: float = 4.0
    stable_polls: int = 2
    unexpected_mae_thresh: float = 12.0
    stable_mae_thresh: float = 1.6
    max_wait_sec: float = 900.0
    auth_keywords: tuple[str, ...] = AUTH_GATE_KEYWORDS
    on_auth_notify: Callable[[str], None] | None = None
    on_event: Callable[[str, dict[str, Any]], None] | None = None
    on_yield_state_change: Callable[[bool, str], None] | None = None
    _last_after_frame: Path | None = None
    _yielded: bool = field(default=False, init=False)
    _last_reason: str = field(default="ok", init=False)
    _yield_count: int = field(default=0, init=False)

    def status(self) -> dict[str, Any]:
        return {
            "yielded": self._yielded,
            "last_reason": self._last_reason,
            "yield_count": self._yield_count,
            "target_keywords": list(self.target_keywords),
            "poll_interval_sec": self.poll_interval_sec,
            "stable_polls": self.stable_polls,
            "unexpected_mae_thresh": self.unexpected_mae_thresh,
            "stable_mae_thresh": self.stable_mae_thresh,
        }

    def _emit(self, event: str, info: dict[str, Any]) -> None:
        if self.on_event is not None:
            try:
                self.on_event(event, info)
            except Exception:
                pass

    def _set_yielded(self, yielded: bool, reason: str) -> None:
        changed = (yielded != self._yielded) or (reason != self._last_reason)
        self._yielded = yielded
        self._last_reason = reason
        if changed and self.on_yield_state_change is not None:
            try:
                self.on_yield_state_change(yielded, reason)
            except Exception:
                pass

    def _has_any(self, boxes: list[Any], keywords: tuple[str, ...]) -> str | None:
        joined = " ".join(_extract_text(b) for b in boxes)
        for kw in keywords:
            if kw in joined:
                return kw
        return None

    def _classify(
        self,
        frame_path: Path,
        boxes: list[Any],
        *,
        check_unexpected: bool,
        blank_fn: Callable[[Path], bool],
        mae_fn: Callable[[Path, Path], float],
    ) -> tuple[bool, str, bool]:
        """Return (is_ready, reason, is_auth_gate)."""
        if blank_fn(frame_path):
            return False, "blank_or_locked", False
        auth_kw = self._has_any(boxes, self.auth_keywords)
        if auth_kw:
            return False, f"auth_gate:{auth_kw}", True
        if self.target_keywords and not self._has_any(boxes, self.target_keywords):
            return False, "foreign_app", False
        if check_unexpected and self._last_after_frame is not None and self._last_after_frame.is_file():
            diff = mae_fn(self._last_after_frame, frame_path)
            if diff >= self.unexpected_mae_thresh:
                return False, f"unexpected_user_change:mae={diff:.2f}", False
        return True, "ok", False

    def ensure_ready(
        self,
        capture_ocr_fn: Callable[[Path], tuple[Path, list[Any]]],
        *,
        action_name: str = "hid",
        scratch_dir: Path | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        blank_fn: Callable[[Path], bool] = is_blank_frame,
        mae_fn: Callable[[Path, Path], float] = frame_mae,
    ) -> tuple[bool, list[Any]]:
        """Check screen readiness; if user is active, pause HID and poll read-only until return."""
        base_dir = Path(scratch_dir) if scratch_dir else Path(tempfile.gettempdir()) / "xiao_yield_guard"
        base_dir.mkdir(parents=True, exist_ok=True)
        probe_a = base_dir / "yield_probe_a.jpg"
        probe_b = base_dir / "yield_probe_b.jpg"

        cur_path, boxes = capture_ocr_fn(probe_a)
        ready, reason, is_auth = self._classify(
            cur_path, boxes, check_unexpected=True, blank_fn=blank_fn, mae_fn=mae_fn
        )
        if ready:
            self._last_reason = "ok"
            return False, boxes

        start_ts = clock_fn()
        self._yield_count += 1
        self._set_yielded(True, reason)
        print(
            f"[YIELD] pause before {action_name}: {reason} (read-only poll every {self.poll_interval_sec:.1f}s)",
            flush=True,
        )
        self._emit("human_yield_pause", {"action": action_name, "reason": reason})

        auth_notified = False
        if is_auth and self.on_auth_notify is not None:
            auth_notified = True
            self.on_auth_notify(f"检测到登录/验证({reason})，请完成验证后自动继续")

        stable_count = 0
        prev_poll_path: Path | None = None
        use_b = True

        while True:
            if (clock_fn() - start_ts) >= self.max_wait_sec:
                self._emit(
                    "human_yield_timeout",
                    {"action": action_name, "waited_sec": round(clock_fn() - start_ts, 1)},
                )
                raise TimeoutError(f"HUMAN_YIELD_TIMEOUT:{reason}")

            sleep_fn(self.poll_interval_sec)
            dst = probe_b if use_b else probe_a
            use_b = not use_b
            cur_path, boxes = capture_ocr_fn(dst)
            ok, poll_reason, poll_auth = self._classify(
                cur_path, boxes, check_unexpected=False, blank_fn=blank_fn, mae_fn=mae_fn
            )
            if poll_auth:
                stable_count = 0
                prev_poll_path = None
                self._set_yielded(True, poll_reason)
                if not auth_notified and self.on_auth_notify is not None:
                    auth_notified = True
                    self.on_auth_notify(f"检测到登录/验证({poll_reason})，请完成验证后自动继续")
                continue
            if not ok:
                stable_count = 0
                prev_poll_path = None
                self._set_yielded(True, poll_reason)
                continue

            auth_notified = False
            if prev_poll_path is not None and prev_poll_path.is_file():
                diff = mae_fn(prev_poll_path, cur_path)
                if diff < self.stable_mae_thresh:
                    stable_count += 1
                else:
                    stable_count = 1
            else:
                stable_count = 1
            prev_poll_path = cur_path

            if stable_count >= self.stable_polls:
                waited = round(clock_fn() - start_ts, 1)
                self._set_yielded(False, "resumed")
                print(
                    f"[YIELD] resumed before {action_name} after {waited}s ({stable_count} stable polls)",
                    flush=True,
                )
                self._emit(
                    "human_yield_resume",
                    {"action": action_name, "waited_sec": waited, "reason": reason},
                )
                self.record_after_frame(cur_path)
                return True, boxes

    def record_after_frame(self, frame_path: Path) -> None:
        if frame_path.is_file():
            dst = frame_path.parent / "_yield_last_after.jpg"
            try:
                if frame_path.resolve() != dst.resolve():
                    shutil.copy2(frame_path, dst)
                self._last_after_frame = dst
            except Exception:
                self._last_after_frame = frame_path


def make_live_capture_ocr_fn(
    live_dir: Path | None = None,
    ocr: Any = None,
) -> Callable[[Path], tuple[Path, list[dict[str, Any]]]]:
    """Create a read-only capture+OCR callable backed by the live AirPlay frame buffer."""
    from vision.screen_capture import default_live_dir, find_latest_live_frame

    eff_live_dir = Path(live_dir) if live_dir is not None else default_live_dir()
    ocr_holder: dict[str, Any] = {"engine": ocr}

    def _capture_ocr(dest: Path) -> tuple[Path, list[dict[str, Any]]]:
        src = find_latest_live_frame(eff_live_dir)
        if src is None:
            raise RuntimeError("NO_LIVE_FRAMES")
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        if ocr_holder["engine"] is None:
            from rapidocr_onnxruntime import RapidOCR

            ocr_holder["engine"] = RapidOCR(det_limit_type="max", det_limit_side_len=1024, use_cls=False)
        res, _ = ocr_holder["engine"](str(dest))
        boxes: list[dict[str, Any]] = []
        for row in res or []:
            text = str(row[1]).strip()
            if text:
                boxes.append({"text": text, "score": float(row[2])})
        return dest, boxes

    return _capture_ocr
