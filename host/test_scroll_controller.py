"""Unit tests for dual-mode ScrollController and OpenCV vertical shift measurement."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from host.scroll_controller import (  # noqa: E402
    DEFAULT_TOUCH_SLOP,
    FAST_PRESETS,
    ScrollController,
    measure_vertical_shift,
)


def _make_synthetic_list_canvas(width: int = 400, total_height: int = 2400) -> np.ndarray:
    """Create a deterministic high-contrast synthetic list image with varied horizontal bands."""
    rng = np.random.default_rng(42)
    canvas = np.full((total_height, width), 240, dtype=np.uint8)
    for idx, y in enumerate(range(0, total_height - 40, 48)):
        # Distinct row bar + pseudo-text texture blocks so every strip is unique.
        canvas[y : y + 2, 16 : width - 16] = 190
        noise = rng.integers(25, 160, size=(22, 180 + (idx * 29) % 120), dtype=np.uint8)
        canvas[y + 10 : y + 32, 24 : 24 + noise.shape[1]] = noise
        tag_shade = 40 + (idx * 37) % 140
        canvas[y + 12 : y + 28, width - 80 : width - 35] = tag_shade
    return canvas


def _viewport_at(canvas: np.ndarray, offset_px: int, height: int = 1000) -> Image.Image:
    clipped = max(0, min(canvas.shape[0] - height, int(offset_px)))
    # Add static status bar (top) and home indicator (bottom) like a real phone frame.
    view = canvas[clipped : clipped + height, :].copy()
    view[0:60, :] = 255
    view[height - 50 : height, :] = 250
    return Image.fromarray(view, mode="L").convert("RGB")


class ScrollControllerTests(unittest.TestCase):
    def test_precise_scroll_single_down_up_and_tiny_noop(self) -> None:
        calls: list[tuple[str, dict]] = []
        sleeps: list[float] = []

        def _req(cmd: str, **kw):
            calls.append((cmd, kw))
            return {"ok": True, "cmd": cmd, **kw}

        sc = ScrollController(_req, sleep_fn=sleeps.append)

        # Tiny delta skips HID entirely.
        res_skip = sc.precise_scroll(0.001)
        self.assertTrue(res_skip["ok"])
        self.assertTrue(res_skip.get("skipped"))
        self.assertEqual(calls, [])

        # Single downward scroll compensates touch_slop and drags finger up (y1 > y2).
        res_down = sc.precise_scroll(0.25)
        self.assertTrue(res_down["ok"])
        self.assertEqual(res_down["stroke_count"], 1)
        self.assertEqual(len(calls), 1)
        cmd, kw = calls[0]
        self.assertEqual(cmd, "swipe")
        self.assertEqual(kw["profile"], "ease_out")
        self.assertEqual(kw["brake_ms"], 140)
        self.assertEqual(kw["hold_end_ms"], 60)
        self.assertAlmostEqual(kw["y1"] - kw["y2"], 0.25 + DEFAULT_TOUCH_SLOP, delta=0.001)
        self.assertGreaterEqual(kw["y2"], sc.safe_y_min)
        self.assertLessEqual(kw["y1"], sc.safe_y_max)

        # Single upward scroll drags finger down (y1 < y2).
        calls.clear()
        res_up = sc.precise_scroll(-0.18, slop=0.01)
        self.assertTrue(res_up["ok"])
        self.assertEqual(res_up["stroke_count"], 1)
        _, kw_up = calls[0]
        self.assertEqual(kw_up["profile"], "ease_out")
        self.assertAlmostEqual(kw_up["y2"] - kw_up["y1"], 0.19, delta=0.001)

    def test_precise_scroll_splits_large_distance_into_multiple_strokes(self) -> None:
        calls: list[dict] = []
        sleeps: list[float] = []

        def _req(cmd: str, **kw):
            calls.append({"cmd": cmd, **kw})
            return {"ok": True}

        sc = ScrollController(_req, sleep_fn=sleeps.append)
        res = sc.precise_scroll(0.80, inter_stroke_wait_sec=0.15)
        self.assertTrue(res["ok"])
        self.assertEqual(res["stroke_count"], 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [0.15])
        for c in calls:
            self.assertEqual(c["profile"], "ease_out")
            self.assertAlmostEqual(c["y1"] - c["y2"], 0.40 + DEFAULT_TOUCH_SLOP, delta=0.001)

    def test_fast_scroll_intensities_directions_and_counts(self) -> None:
        calls: list[dict] = []
        sleeps: list[float] = []

        def _req(cmd: str, **kw):
            calls.append({"cmd": cmd, **kw})
            return {"ok": True}

        sc = ScrollController(_req, sleep_fn=sleeps.append)

        for intensity, cfg in FAST_PRESETS.items():
            calls.clear()
            sleeps.clear()
            res = sc.fast_scroll("down", intensity=intensity, count=2, settle_sec=0.5, inter_fling_sec=0.1)
            self.assertTrue(res["ok"])
            self.assertEqual(res["count"], 2)
            self.assertEqual(len(calls), 2)
            self.assertEqual(sleeps, [0.1, 0.5])
            self.assertEqual(calls[0]["profile"], "fling")
            self.assertEqual(calls[0]["brake_ms"], 0)
            self.assertEqual(calls[0]["hold_end_ms"], 0)
            self.assertEqual(calls[0]["duration_ms"], cfg["duration_ms"])
            self.assertAlmostEqual(calls[0]["y1"] - calls[0]["y2"], cfg["span"], delta=0.001)

        calls.clear()
        sc.fast_scroll("up", intensity="light", settle_sec=0.0)
        self.assertGreater(calls[0]["y2"], calls[0]["y1"])

        calls.clear()
        sc.fast_scroll("left", intensity="medium", settle_sec=0.0)
        self.assertGreater(calls[0]["x1"], calls[0]["x2"])

        calls.clear()
        sc.fast_scroll("right", intensity="hard", settle_sec=0.0)
        self.assertLess(calls[0]["x1"], calls[0]["x2"])

        with self.assertRaises(ValueError):
            sc.fast_scroll("diagonal")
        with self.assertRaises(ValueError):
            sc.fast_scroll("down", intensity="turbo")

    def test_measure_vertical_shift_on_synthetic_frames(self) -> None:
        canvas = _make_synthetic_list_canvas()
        base = _viewport_at(canvas, 500, height=1000)
        down_120 = _viewport_at(canvas, 620, height=1000)
        up_180 = _viewport_at(canvas, 320, height=1000)

        m_down = measure_vertical_shift(base, down_120)
        self.assertTrue(m_down["matched"])
        self.assertAlmostEqual(m_down["dy_px"], 120.0, delta=1.5)
        self.assertAlmostEqual(m_down["dy"], 0.120, delta=0.002)

        m_up = measure_vertical_shift(base, up_180)
        self.assertTrue(m_up["matched"])
        self.assertAlmostEqual(m_up["dy_px"], -180.0, delta=1.5)
        self.assertAlmostEqual(m_up["dy"], -0.180, delta=0.002)

        m_zero = measure_vertical_shift(base, base)
        self.assertTrue(m_zero["matched"])
        self.assertAlmostEqual(m_zero["dy_px"], 0.0, delta=0.5)

    def test_scroll_exact_correction_and_edge_detection(self) -> None:
        canvas = _make_synthetic_list_canvas(total_height=2000)
        state = {"offset": 400, "scale": 0.75}

        def _req(cmd: str, **kw):
            net = max(0.0, abs(kw["y1"] - kw["y2"]) - DEFAULT_TOUCH_SLOP)
            sign = 1.0 if kw["y1"] > kw["y2"] else -1.0
            delta_px = int(round(sign * net * 1000.0 * state["scale"]))
            state["offset"] = max(0, min(1000, state["offset"] + delta_px))
            return {"ok": True}

        sc = ScrollController(_req, sleep_fn=lambda _s: None)
        res = sc.scroll_exact(0.30, lambda: _viewport_at(canvas, state["offset"], height=1000), tol=0.015, max_corrections=3)
        self.assertTrue(res["ok"])
        self.assertFalse(res["reached_edge"])
        self.assertGreaterEqual(res["attempts"], 2)
        self.assertAlmostEqual(res["actual_dy"], 0.30, delta=0.015)

        # Now clamp at bottom edge and verify reached_edge triggers immediately.
        state["offset"] = 1000
        res_edge = sc.scroll_exact(0.25, lambda: _viewport_at(canvas, state["offset"], height=1000))
        self.assertTrue(res_edge["ok"])
        self.assertTrue(res_edge["reached_edge"])
        self.assertEqual(res_edge["attempts"], 1)

    def test_seek_and_align_coarse_to_fine_and_overshot(self) -> None:
        pos = {"row": 0}
        calls: list[str] = []

        def _req(cmd: str, **kw):
            profile = kw.get("profile")
            calls.append(str(profile))
            if profile == "fling":
                pos["row"] += 5
            else:
                sign = 1 if kw["y1"] > kw["y2"] else -1
                pos["row"] += sign * 1
            return {"ok": True}

        def _check(_img) -> str:
            # Simulates target around row 11: flings 0->5->10->15 (overshot), then back 15->14->... Wait: target at row 12.
            if pos["row"] == 12:
                return "found"
            if pos["row"] > 12:
                return "overshot"
            if pos["row"] >= 10:
                return "near"
            return "continue"

        sc = ScrollController(_req, sleep_fn=lambda _s: None)
        res = sc.seek_and_align(
            _check,
            lambda: pos["row"],
            direction="down",
            max_fast_steps=5,
            max_fine_steps=5,
            settle_fast_sec=0.0,
            settle_fine_sec=0.0,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "found")
        self.assertEqual(res["fast_steps"], 2)  # 0 -> 5 -> 10 ("near")
        self.assertEqual(res["fine_steps"], 2)  # 10 -> 11 -> 12 ("found")
        self.assertEqual(calls, ["fling", "fling", "ease_out", "ease_out"])

    def test_lower_screen_wheel_corridor_bounds(self) -> None:
        calls: list[dict] = []

        def _req(cmd: str, **kw):
            calls.append(kw)
            return {"ok": True}

        sc = ScrollController(_req, safe_y_min=0.74, safe_y_max=0.94, sleep_fn=lambda _s: None)
        self.assertAlmostEqual(sc.safe_y_min, 0.74)
        self.assertAlmostEqual(sc.safe_y_max, 0.94)
        res = sc.precise_scroll(-0.33, x=0.501)
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["stroke_count"], 2)
        for c in calls:
            self.assertGreaterEqual(c["y1"], 0.74)
            self.assertLessEqual(c["y2"], 0.94)


if __name__ == "__main__":
    unittest.main()
