"""Offline unit tests for generic `vision.human_yield_guard`."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from vision.human_yield_guard import HumanYieldGuard


class TestHumanYieldGuard(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tdir = Path(self._tmp.name)
        self.fake_img = self.tdir / "f.jpg"
        self.fake_img.write_bytes(b"img")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_target_active_and_unchanged_passes_immediately(self) -> None:
        events: list[str] = []
        guard = HumanYieldGuard(target_keywords=("TargetApp", "Home"), poll_interval_sec=0.01)
        guard.on_event = lambda ev, _: events.append(ev)
        yielded, boxes = guard.ensure_ready(
            lambda p: (self.fake_img, [{"text": "TargetApp"}]),
            scratch_dir=self.tdir,
            sleep_fn=lambda _: None,
            blank_fn=lambda _: False,
            mae_fn=lambda a, b: 0.2,
        )
        self.assertFalse(yielded)
        self.assertEqual(boxes[0]["text"], "TargetApp")
        self.assertEqual(events, [])
        self.assertEqual(guard.status()["yield_count"], 0)

    def test_foreign_app_pauses_and_resumes_after_stable_polls(self) -> None:
        seq = [[{"text": "OtherApp"}], [{"text": "OtherApp"}], [{"text": "Target"}], [{"text": "Target"}]]
        idx = {"i": 0}
        events: list[str] = []

        def cap(p: Path) -> tuple[Path, list[dict[str, str]]]:
            out = seq[min(idx["i"], len(seq) - 1)]
            idx["i"] += 1
            p.write_bytes(b"ok")
            return p, out

        guard = HumanYieldGuard(target_keywords=("Target",), poll_interval_sec=0.01, stable_polls=2)
        guard.on_event = lambda ev, _: events.append(ev)
        yielded, _ = guard.ensure_ready(
            cap, scratch_dir=self.tdir, sleep_fn=lambda _: None, blank_fn=lambda _: False, mae_fn=lambda a, b: 0.3
        )
        self.assertTrue(yielded)
        self.assertEqual(idx["i"], 4)
        self.assertEqual(events, ["human_yield_pause", "human_yield_resume"])
        self.assertEqual(guard.status()["yield_count"], 1)
        self.assertFalse(guard.status()["yielded"])

    def test_unexpected_user_change_pauses_until_stable(self) -> None:
        after_f = self.tdir / "_yield_last_after.jpg"
        after_f.write_bytes(b"after")
        guard = HumanYieldGuard(target_keywords=("Target",), poll_interval_sec=0.01, stable_polls=2)
        guard._last_after_frame = after_f
        calls = {"n": 0}

        def mae(a: Path, b: Path) -> float:
            calls["n"] += 1
            return 18.0 if a == after_f else 0.4

        def cap(p: Path) -> tuple[Path, list[dict[str, str]]]:
            p.write_bytes(b"new")
            return p, [{"text": "Target"}]

        yielded, _ = guard.ensure_ready(
            cap, scratch_dir=self.tdir, sleep_fn=lambda _: None, blank_fn=lambda _: False, mae_fn=mae
        )
        self.assertTrue(yielded)
        self.assertGreaterEqual(calls["n"], 2)

    def test_auth_gate_notifies_once_and_resumes(self) -> None:
        seq = [[{"text": "面容 ID"}], [{"text": "滑块"}], [{"text": "Target"}], [{"text": "Target"}]]
        idx = {"i": 0}
        notifs: list[str] = []

        def cap(p: Path) -> tuple[Path, list[dict[str, str]]]:
            out = seq[min(idx["i"], len(seq) - 1)]
            idx["i"] += 1
            p.write_bytes(b"ok")
            return p, out

        guard = HumanYieldGuard(
            target_keywords=("Target",),
            poll_interval_sec=0.01,
            stable_polls=2,
            on_auth_notify=lambda msg: notifs.append(msg),
        )
        yielded, _ = guard.ensure_ready(
            cap, scratch_dir=self.tdir, sleep_fn=lambda _: None, blank_fn=lambda _: False, mae_fn=lambda a, b: 0.2
        )
        self.assertTrue(yielded)
        self.assertEqual(len(notifs), 1)

    def test_blank_frame_triggers_yield_until_visible(self) -> None:
        blank_seq = [True, True, False, False]
        idx = {"i": 0}

        def is_blank(_: Path) -> bool:
            val = blank_seq[min(idx["i"], len(blank_seq) - 1)]
            idx["i"] += 1
            return val

        def cap(p: Path) -> tuple[Path, list[dict[str, str]]]:
            p.write_bytes(b"ok")
            return p, [{"text": "Target"}]

        guard = HumanYieldGuard(target_keywords=("Target",), poll_interval_sec=0.01, stable_polls=2)
        yielded, _ = guard.ensure_ready(
            cap, scratch_dir=self.tdir, sleep_fn=lambda _: None, blank_fn=is_blank, mae_fn=lambda a, b: 0.2
        )
        self.assertTrue(yielded)
        self.assertEqual(idx["i"], 4)

    def test_yield_state_change_callback_fires_pause_and_resume(self) -> None:
        seq = [[{"text": "Foreign"}], [{"text": "Target"}], [{"text": "Target"}]]
        idx = {"i": 0}
        transitions: list[tuple[bool, str]] = []

        def cap(p: Path) -> tuple[Path, list[dict[str, str]]]:
            out = seq[min(idx["i"], len(seq) - 1)]
            idx["i"] += 1
            p.write_bytes(b"ok")
            return p, out

        guard = HumanYieldGuard(
            target_keywords=("Target",),
            poll_interval_sec=0.01,
            stable_polls=2,
            on_yield_state_change=lambda yielded, reason: transitions.append((yielded, reason)),
        )
        yielded, _ = guard.ensure_ready(
            cap, scratch_dir=self.tdir, sleep_fn=lambda _: None, blank_fn=lambda _: False, mae_fn=lambda a, b: 0.2
        )
        self.assertTrue(yielded)
        self.assertEqual(transitions, [(True, "foreign_app"), (False, "resumed")])


if __name__ == "__main__":
    unittest.main()
