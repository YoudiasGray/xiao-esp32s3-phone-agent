"""Dual-mode scrolling controller: zero-inertia precise drag + ballistic fast seek."""

from __future__ import annotations

import math
from pathlib import Path
import statistics
import time
from typing import Any, Callable

import cv2
import numpy as np
from PIL import Image

DEFAULT_TOUCH_SLOP = 0.0107
SAFE_Y_MIN = 0.20
SAFE_Y_MAX = 0.82
SAFE_X_MIN = 0.14
SAFE_X_MAX = 0.86
DEFAULT_MAX_STROKE = 0.44

FAST_PRESETS: dict[str, dict[str, Any]] = {
    "light": {"span": 0.36, "duration_ms": 240},
    "medium": {"span": 0.48, "duration_ms": 190},
    "hard": {"span": 0.58, "duration_ms": 140},
}


def _to_gray_array(img_or_path: Image.Image | np.ndarray | str | Path) -> np.ndarray:
    """Convert a PIL Image, numpy array, or file path to a uint8 grayscale 2D array."""
    if isinstance(img_or_path, np.ndarray):
        arr = img_or_path
        if arr.ndim == 2:
            return arr.astype(np.uint8, copy=False)
        if arr.ndim == 3:
            if arr.shape[2] == 1:
                return arr[:, :, 0].astype(np.uint8, copy=False)
            return cv2.cvtColor(arr.astype(np.uint8, copy=False), cv2.COLOR_RGB2GRAY)
        raise ValueError(f"Unsupported image array shape: {arr.shape}")
    if isinstance(img_or_path, (str, Path)):
        with Image.open(img_or_path) as opened:
            opened.load()
            return np.asarray(opened.convert("L"), dtype=np.uint8)
    if isinstance(img_or_path, Image.Image):
        return np.asarray(img_or_path.convert("L"), dtype=np.uint8)
    raise TypeError(f"Unsupported image type: {type(img_or_path).__name__}")


def measure_vertical_shift(
    before_img: Image.Image | np.ndarray | str | Path,
    after_img: Image.Image | np.ndarray | str | Path,
    *,
    top_ignore: float = 0.16,
    bottom_ignore: float = 0.14,
    right_ignore: float = 0.06,
    min_confidence: float = 0.86,
    max_patch_mad: float = 10.0,
) -> dict[str, Any]:
    """Measure normalized vertical scroll displacement via OpenCV strip template matching.

    Positive ``dy`` means the list scrolled downward (content moved upward on screen).
    """
    before_gray = _to_gray_array(before_img)
    after_gray = _to_gray_array(after_img)
    full_h, full_w = before_gray.shape[:2]
    if full_h < 24 or full_w < 24:
        return {"matched": False, "dy": 0.0, "dy_px": 0.0, "confidence": 0.0, "strips_matched": 0}
    if after_gray.shape != before_gray.shape:
        after_gray = cv2.resize(after_gray, (full_w, full_h), interpolation=cv2.INTER_AREA)

    t_frac = max(0.0, min(0.45, float(top_ignore)))
    b_frac = max(0.0, min(0.45, float(bottom_ignore)))
    r_frac = max(0.0, min(0.45, float(right_ignore)))

    y0 = max(0, min(full_h - 4, int(round(full_h * t_frac))))
    y1 = max(y0 + 4, min(full_h, int(round(full_h * (1.0 - b_frac)))))
    x1 = max(4, min(full_w, int(round(full_w * (1.0 - r_frac)))))

    before_band = before_gray[y0:y1, 0:x1]
    after_band = after_gray[y0:y1, 0:x1]
    bh = before_band.shape[0]
    strip_h = max(20, min(64, int(round(bh * 0.07))))
    if bh <= strip_h + 2:
        return {"matched": False, "dy": 0.0, "dy_px": 0.0, "confidence": 0.0, "strips_matched": 0}

    shifts_px: list[float] = []
    confs: list[float] = []
    for frac in (0.22, 0.50, 0.78):
        sy0 = max(0, min(bh - strip_h, int(round(bh * frac - strip_h / 2.0))))
        template = before_band[sy0 : sy0 + strip_h, :]
        if float(np.std(template)) < 3.0:
            continue
        res = cv2.matchTemplate(after_band, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        conf = float(max_val) if np.isfinite(max_val) else 0.0
        match_y = int(max_loc[1])
        patch = after_band[match_y : match_y + strip_h, :]
        patch_mad = float(np.mean(np.abs(template.astype(np.float32) - patch.astype(np.float32))))
        if conf >= min_confidence and patch_mad <= max_patch_mad:
            shifts_px.append(float(sy0 - match_y))
            confs.append(conf)

    if not shifts_px:
        return {"matched": False, "dy": 0.0, "dy_px": 0.0, "confidence": 0.0, "strips_matched": 0}

    median_px = float(statistics.median(shifts_px))
    median_conf = float(statistics.median(confs))
    return {
        "matched": True,
        "dy": round(median_px / float(full_h), 5),
        "dy_px": round(median_px, 2),
        "confidence": round(median_conf, 4),
        "strips_matched": len(shifts_px),
    }


class ScrollController:
    """High-level controller supporting exact zero-inertia scroll and fast ballistic seek."""

    def __init__(
        self,
        client_or_fn: Any,
        *,
        touch_slop: float = DEFAULT_TOUCH_SLOP,
        safe_y_min: float = SAFE_Y_MIN,
        safe_y_max: float = SAFE_Y_MAX,
        default_x: float = 0.5,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        if callable(client_or_fn):
            self._request_fn = client_or_fn
        elif hasattr(client_or_fn, "request") and callable(client_or_fn.request):
            self._request_fn = client_or_fn.request
        else:
            raise TypeError("client_or_fn must be a callable or expose .request(cmd, **kwargs)")
        self.touch_slop = max(0.0, float(touch_slop))
        self.safe_y_min = max(0.05, min(0.85, float(safe_y_min)))
        self.safe_y_max = max(self.safe_y_min + 0.08, min(0.97, float(safe_y_max)))
        self.default_x = max(SAFE_X_MIN, min(SAFE_X_MAX, float(default_x)))
        self._sleep = sleep_fn

    def _send_swipe(
        self,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration_ms: int,
        profile: str,
        brake_ms: int,
        hold_end_ms: int,
    ) -> dict[str, Any]:
        timeout_sec = max(15.0, (duration_ms + brake_ms + hold_end_ms) / 1000.0 + 10.0)
        return self._request_fn(
            "swipe",
            timeout=timeout_sec,
            x1=round(float(x1), 4),
            y1=round(float(y1), 4),
            x2=round(float(x2), 4),
            y2=round(float(y2), 4),
            duration_ms=int(duration_ms),
            profile=profile,
            brake_ms=int(brake_ms),
            hold_end_ms=int(hold_end_ms),
        )

    def precise_scroll(
        self,
        dy: float,
        *,
        x: float | None = None,
        max_stroke: float = DEFAULT_MAX_STROKE,
        slop: float | None = None,
        brake_ms: int = 140,
        hold_end_ms: int = 60,
        speed: float = 0.55,
        min_duration_ms: int = 240,
        max_duration_ms: int = 950,
        inter_stroke_wait_sec: float = 0.12,
    ) -> dict[str, Any]:
        """Scroll by exact normalized distance ``dy`` using ease-out deceleration + active brake.

        ``dy > 0`` scrolls down (content moves up); ``dy < 0`` scrolls up (content moves down).
        """
        target_dy = float(dy)
        eff_slop = self.touch_slop if slop is None else max(0.0, float(slop))
        eff_x = self.default_x if x is None else max(SAFE_X_MIN, min(SAFE_X_MAX, float(x)))

        if abs(target_dy) < 0.002:
            return {
                "ok": True,
                "mode": "precise",
                "target_dy": target_dy,
                "slop": eff_slop,
                "stroke_count": 0,
                "strokes": [],
                "skipped": True,
            }

        safe_span = self.safe_y_max - self.safe_y_min
        max_net = max(0.05, min(float(max_stroke), safe_span - eff_slop))
        n_strokes = max(1, math.ceil(abs(target_dy) / max_net))
        net_per_stroke = abs(target_dy) / float(n_strokes)
        travel = min(safe_span, net_per_stroke + eff_slop)
        y_mid = 0.5 * (self.safe_y_min + self.safe_y_max)

        if target_dy > 0:
            y1 = y_mid + travel / 2.0
            y2 = y_mid - travel / 2.0
        else:
            y1 = y_mid - travel / 2.0
            y2 = y_mid + travel / 2.0

        spd = max(0.15, min(2.0, float(speed)))
        duration_ms = int(
            round(max(min_duration_ms, min(max_duration_ms, 180.0 + (travel / spd) * 650.0)))
        )

        strokes: list[dict[str, Any]] = []
        all_ok = True
        for idx in range(n_strokes):
            res = self._send_swipe(
                x1=eff_x,
                y1=y1,
                x2=eff_x,
                y2=y2,
                duration_ms=duration_ms,
                profile="ease_out",
                brake_ms=int(brake_ms),
                hold_end_ms=int(hold_end_ms),
            )
            ok = bool(res.get("ok"))
            all_ok = all_ok and ok
            strokes.append(
                {
                    "index": idx,
                    "ok": ok,
                    "x": round(eff_x, 4),
                    "y1": round(y1, 4),
                    "y2": round(y2, 4),
                    "travel": round(travel, 4),
                    "duration_ms": duration_ms,
                    "brake_ms": int(brake_ms),
                    "hold_end_ms": int(hold_end_ms),
                    "response": res,
                }
            )
            if not ok:
                break
            if idx < n_strokes - 1 and inter_stroke_wait_sec > 0:
                self._sleep(float(inter_stroke_wait_sec))

        return {
            "ok": all_ok,
            "mode": "precise",
            "target_dy": target_dy,
            "slop": eff_slop,
            "stroke_count": len(strokes),
            "strokes": strokes,
        }

    def fast_scroll(
        self,
        direction: str = "down",
        *,
        intensity: str = "medium",
        count: int = 1,
        x: float | None = None,
        y: float = 0.5,
        settle_sec: float = 0.65,
        inter_fling_sec: float = 0.14,
    ) -> dict[str, Any]:
        """Execute rapid ballistic fling scroll for quick positioning along long lists."""
        dir_norm = (direction or "").strip().lower()
        if dir_norm not in {"down", "up", "left", "right"}:
            raise ValueError(f"Unsupported direction: {direction!r}")
        level = (intensity or "").strip().lower()
        if level not in FAST_PRESETS:
            raise ValueError(f"Unsupported intensity: {intensity!r}")

        preset = FAST_PRESETS[level]
        n_flings = max(1, int(count))
        eff_x = self.default_x if x is None else max(SAFE_X_MIN, min(SAFE_X_MAX, float(x)))
        eff_y = max(self.safe_y_min, min(self.safe_y_max, float(y)))
        duration_ms = int(preset["duration_ms"])

        if dir_norm in {"down", "up"}:
            span = min(float(preset["span"]), self.safe_y_max - self.safe_y_min)
            y_mid = 0.5 * (self.safe_y_min + self.safe_y_max)
            half = span / 2.0
            x1 = x2 = eff_x
            if dir_norm == "down":
                y1, y2 = y_mid + half, y_mid - half
            else:
                y1, y2 = y_mid - half, y_mid + half
        else:
            span = min(float(preset["span"]), SAFE_X_MAX - SAFE_X_MIN)
            x_mid = 0.5 * (SAFE_X_MIN + SAFE_X_MAX)
            half = span / 2.0
            y1 = y2 = eff_y
            # "left" swipes finger right-to-left (advances pages rightward); "right" swipes left-to-right.
            if dir_norm == "left":
                x1, x2 = x_mid + half, x_mid - half
            else:
                x1, x2 = x_mid - half, x_mid + half

        flings: list[dict[str, Any]] = []
        all_ok = True
        for idx in range(n_flings):
            res = self._send_swipe(
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                duration_ms=duration_ms,
                profile="fling",
                brake_ms=0,
                hold_end_ms=0,
            )
            ok = bool(res.get("ok"))
            all_ok = all_ok and ok
            flings.append(
                {
                    "index": idx,
                    "ok": ok,
                    "x1": round(x1, 4),
                    "y1": round(y1, 4),
                    "x2": round(x2, 4),
                    "y2": round(y2, 4),
                    "duration_ms": duration_ms,
                    "response": res,
                }
            )
            if not ok:
                break
            if idx < n_flings - 1 and inter_fling_sec > 0:
                self._sleep(float(inter_fling_sec))

        if all_ok and settle_sec > 0:
            self._sleep(float(settle_sec))

        return {
            "ok": all_ok,
            "mode": "fast",
            "direction": dir_norm,
            "intensity": level,
            "count": len(flings),
            "flings": flings,
        }

    def scroll_exact(
        self,
        target_dy: float,
        capture_fn: Callable[[], Any],
        *,
        tol: float = 0.012,
        max_corrections: int = 2,
        settle_sec: float = 0.30,
        edge_threshold: float = 0.005,
        **precise_kwargs: Any,
    ) -> dict[str, Any]:
        """Closed-loop visual servoing around ``precise_scroll`` using OpenCV strip matching."""
        goal = float(target_dy)
        if abs(goal) < 0.002:
            return {
                "ok": True,
                "target_dy": goal,
                "actual_dy": 0.0,
                "error_dy": 0.0,
                "attempts": 0,
                "reached_edge": False,
                "matched": True,
                "history": [],
            }

        prev_img = capture_fn()
        total_dy = 0.0
        reached_edge = False
        history: list[dict[str, Any]] = []
        requested_step = goal
        last_matched = True

        for attempt in range(max(0, int(max_corrections)) + 1):
            scroll_res = self.precise_scroll(requested_step, **precise_kwargs)
            if not scroll_res.get("ok"):
                return {
                    "ok": False,
                    "target_dy": goal,
                    "actual_dy": round(total_dy, 5),
                    "error_dy": round(total_dy - goal, 5),
                    "attempts": attempt + 1,
                    "reached_edge": reached_edge,
                    "matched": False,
                    "history": history,
                    "error": "precise_scroll_failed",
                }
            if settle_sec > 0:
                self._sleep(float(settle_sec))
            curr_img = capture_fn()
            shift = measure_vertical_shift(prev_img, curr_img)
            last_matched = bool(shift.get("matched"))
            step_dy = float(shift.get("dy", 0.0)) if last_matched else 0.0
            total_dy += step_dy
            history.append(
                {
                    "attempt": attempt,
                    "requested_dy": round(requested_step, 5),
                    "measured": shift,
                    "cumulative_dy": round(total_dy, 5),
                }
            )
            if not last_matched:
                break
            if abs(step_dy) < edge_threshold and abs(requested_step) > max(edge_threshold * 3.0, 0.03):
                reached_edge = True
                break
            remaining = goal - total_dy
            if abs(remaining) <= tol:
                break
            prev_img = curr_img
            requested_step = remaining

        return {
            "ok": last_matched,
            "target_dy": goal,
            "actual_dy": round(total_dy, 5),
            "error_dy": round(total_dy - goal, 5),
            "attempts": len(history),
            "reached_edge": reached_edge,
            "matched": last_matched,
            "history": history,
        }

    def seek_and_align(
        self,
        check_fn: Callable[[Any], str | dict[str, Any]],
        capture_fn: Callable[[], Any],
        *,
        direction: str = "down",
        fast_intensity: str = "medium",
        max_fast_steps: int = 12,
        fine_step_dy: float = 0.22,
        max_fine_steps: int = 8,
        settle_fast_sec: float = 0.70,
        settle_fine_sec: float = 0.30,
    ) -> dict[str, Any]:
        """Coarse-to-fine list seeker switching from fast flings to exact micro-steps."""
        dir_norm = (direction or "down").strip().lower()
        if dir_norm not in {"down", "up"}:
            raise ValueError(f"seek_and_align only supports vertical directions ('down'|'up'), got {direction!r}")
        forward_sign = 1.0 if dir_norm == "down" else -1.0
        fine_mag = abs(float(fine_step_dy)) or 0.22

        fast_steps = 0
        fine_steps = 0
        in_fine_phase = False
        history: list[dict[str, Any]] = []
        last_img: Any = None
        last_verdict: Any = None

        max_iters = max(1, int(max_fast_steps) + int(max_fine_steps) + 1)
        for _ in range(max_iters):
            last_img = capture_fn()
            raw_verdict = check_fn(last_img)
            last_verdict = raw_verdict
            if isinstance(raw_verdict, dict):
                status = str(raw_verdict.get("status", "continue")).strip().lower()
                hint_dy = raw_verdict.get("dy")
            else:
                status = str(raw_verdict or "continue").strip().lower()
                hint_dy = None

            history.append({"status": status, "fast_steps": fast_steps, "fine_steps": fine_steps})
            if status == "found":
                return {
                    "ok": True,
                    "status": "found",
                    "fast_steps": fast_steps,
                    "fine_steps": fine_steps,
                    "history": history,
                    "last_image": last_img,
                    "verdict": last_verdict,
                }

            if status in {"near", "overshot"}:
                in_fine_phase = True

            if not in_fine_phase and status == "continue" and fast_steps < int(max_fast_steps):
                res = self.fast_scroll(dir_norm, intensity=fast_intensity, settle_sec=settle_fast_sec)
                fast_steps += 1
                if not res.get("ok"):
                    return {
                        "ok": False,
                        "status": "hid_error",
                        "fast_steps": fast_steps,
                        "fine_steps": fine_steps,
                        "history": history,
                        "last_image": last_img,
                        "error": res,
                    }
                continue

            if fine_steps >= int(max_fine_steps):
                break

            if hint_dy is not None:
                step_dy = float(hint_dy)
            elif status == "overshot":
                step_dy = -forward_sign * fine_mag
            else:
                step_dy = forward_sign * fine_mag

            res = self.precise_scroll(step_dy)
            fine_steps += 1
            if not res.get("ok"):
                return {
                    "ok": False,
                    "status": "hid_error",
                    "fast_steps": fast_steps,
                    "fine_steps": fine_steps,
                    "history": history,
                    "last_image": last_img,
                    "error": res,
                }
            if settle_fine_sec > 0:
                self._sleep(float(settle_fine_sec))

        return {
            "ok": False,
            "status": "not_found",
            "fast_steps": fast_steps,
            "fine_steps": fine_steps,
            "history": history,
            "last_image": last_img,
            "verdict": last_verdict,
        }
