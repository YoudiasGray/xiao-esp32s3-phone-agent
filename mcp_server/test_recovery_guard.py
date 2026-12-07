"""Unit tests for recovery_guard, settings_store recovery clamping, and monitor modal APIs."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from PIL import Image  # noqa: E402

from mcp_server.settings_store import PlatformSettingsStore  # noqa: E402
from vision.monitor_server import start_monitor_thread  # noqa: E402
from vision.recovery_guard import (  # noqa: E402
    InterventionStore,
    TaskAbortedByUserError,
    TaskGuard,
    TaskTimeoutError,
    StepTimeoutError,
    attempt_safe_airplay_reconnect,
    detect_lock_screen,
)


def _write_valid_jpeg(path: Path) -> None:
    Image.new("RGB", (32, 32), (10, 20, 30)).save(path, format="JPEG")


def _http_json(url: str, method: str = "GET", body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = Request(url, data=data, method=method, headers=headers)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class _FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def sleep(self, sec: float) -> None:
        self.t += sec


class _MockTransport:
    def __init__(self, *, ble_connected: bool = True, ble_encrypted: bool = True, on_call=None) -> None:
        self.ble_connected = ble_connected
        self.ble_encrypted = ble_encrypted
        self.on_call = on_call
        self.calls: list[tuple[str, dict]] = []

    def request(self, cmd: str, timeout: float = 18.0, **params):
        self.calls.append((cmd, params))
        if self.on_call:
            self.on_call(cmd, params)
        if cmd == "config_get":
            return {
                "ok": True,
                "ble_connected": self.ble_connected,
                "ble_encrypted": self.ble_encrypted,
            }
        return {"ok": True, "cmd": cmd, **params}


class RecoveryGuardTests(unittest.TestCase):
    def test_settings_store_recovery_defaults_and_clamping(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = PlatformSettingsStore(settings_path=Path(tmpdir) / "settings.json")
            defaults = store.get()["recovery"]
            self.assertTrue(defaults["uxplay_auto_restart"])
            self.assertEqual(defaults["uxplay_max_restarts"], 5)
            self.assertFalse(defaults["auto_hid_reconnect_airplay"])
            self.assertTrue(defaults["require_target_verification"])
            self.assertEqual(defaults["airplay_target_name"], "XIAO-Phone-Agent")

            updated = store.update(
                {
                    "recovery": {
                        "uxplay_max_restarts": 999,
                        "stale_frame_timeout_sec": 1,
                        "step_timeout_sec": 5000,
                        "task_timeout_sec": 5,
                        "recovery_wait_timeout_sec": 9999,
                        "auto_hid_reconnect_airplay": "true",
                        "require_target_verification": False,
                        "airplay_target_name": "   ",
                        "cc_mirror_x": 0.0,
                    }
                }
            )["recovery"]
            self.assertEqual(updated["uxplay_max_restarts"], 20)
            self.assertEqual(updated["stale_frame_timeout_sec"], 5)
            self.assertEqual(updated["step_timeout_sec"], 300)
            self.assertEqual(updated["task_timeout_sec"], 30)
            self.assertEqual(updated["recovery_wait_timeout_sec"], 900)
            self.assertTrue(updated["auto_hid_reconnect_airplay"])
            self.assertFalse(updated["require_target_verification"])
            self.assertEqual(updated["airplay_target_name"], "XIAO-Phone-Agent")
            self.assertEqual(updated["cc_mirror_x"], 0.05)

    def test_detect_lock_screen(self) -> None:
        self.assertTrue(detect_lock_screen([{"text": "16:20"}, {"text": "向上轻扫以解锁"}]))
        self.assertTrue(detect_lock_screen(["Swipe up to unlock"]))
        self.assertFalse(detect_lock_screen([{"text": "自动化"}, {"text": "个人"}]))

    def test_safe_airplay_reconnect_guards_and_verified_click(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            live = Path(tmpdir)
            rec_cfg = {
                "auto_hid_reconnect_airplay": True,
                "require_target_verification": True,
                "airplay_target_name": "XIAO-Phone-Agent",
            }

            # 1. Refuses when BLE is disconnected or unencrypted
            t_no_ble = _MockTransport(ble_connected=False, ble_encrypted=False)
            res_no_ble = attempt_safe_airplay_reconnect(
                t_no_ble, live, rec_cfg, probe_sec=0.1, sleep_fn=lambda _s: None
            )
            self.assertFalse(res_no_ble.ok)
            self.assertEqual(res_no_ble.reason, "ble_disconnected_or_unencrypted")
            self.assertEqual(len(t_no_ble.calls), 1)

            # 2. Wake probe succeeds when a fresh valid JPEG frame arrives
            def _emit_on_goto(cmd: str, _params: dict) -> None:
                if cmd == "mouse_goto":
                    _write_valid_jpeg(live / "frame_00001.jpg")

            t_probe = _MockTransport(on_call=_emit_on_goto)
            res_probe = attempt_safe_airplay_reconnect(
                t_probe, live, rec_cfg, probe_sec=0.5, sleep_fn=lambda _s: None
            )
            self.assertTrue(res_probe.ok)
            self.assertEqual(res_probe.stage, "probe")
            self.assertEqual(res_probe.action_taken, "mouse_goto_probe")

            # Remove frame so probe does not trigger next
            (live / "frame_00001.jpg").unlink()

            # 3. Strict blind-click refusal when verify_target_fn is None
            t_blind = _MockTransport()
            res_blind = attempt_safe_airplay_reconnect(
                t_blind,
                live,
                rec_cfg,
                verify_target_fn=None,
                probe_sec=0.05,
                open_picker_even_if_blind=True,
                sleep_fn=lambda _s: None,
            )
            self.assertFalse(res_blind.ok)
            self.assertEqual(res_blind.reason, "target_unverifiable_blind")
            self.assertEqual(res_blind.action_taken, "opened_mirror_picker_only")
            cmds_blind = [c[0] for c in t_blind.calls]
            self.assertEqual(cmds_blind, ["config_get", "mouse_goto", "swipe", "mouse_goto", "tap"])

            # 4. Verified target click reconnects cleanly and dismisses Control Center
            def _on_verified_call(cmd: str, params: dict) -> None:
                if cmd == "tap" and abs(params.get("y", 0) - 0.61) < 0.02:
                    _write_valid_jpeg(live / "frame_00002.jpg")

            t_ok = _MockTransport(on_call=_on_verified_call)
            res_ok = attempt_safe_airplay_reconnect(
                t_ok,
                live,
                rec_cfg,
                verify_target_fn=lambda name: (0.42, 0.61) if name == "XIAO-Phone-Agent" else None,
                probe_sec=0.05,
                sleep_fn=lambda _s: None,
            )
            self.assertTrue(res_ok.ok)
            self.assertEqual(res_ok.stage, "target_verified_click")
            self.assertEqual(res_ok.action_taken, "connected_verified_target")

    def test_task_guard_pause_resume_extend_abort_and_timeouts(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            clk = _FakeClock()
            inv_store = InterventionStore(log_dir=tmp, now_fn=clk.now)

            # A. Lock screen -> pause -> user unlocks on poll 3 -> auto-resumes!
            calls = {"n": 0}

            def _capture_unlock():
                calls["n"] += 1
                return {"ok": True, "path": str(tmp / "f.png")}

            def _ocr_unlock(_p: str):
                if calls["n"] < 3:
                    return None, [{"text": "向上轻扫以解锁"}]
                return None, [{"text": "自动化"}]

            guard = TaskGuard(
                task_name="test-resume",
                settings={"recovery": {"recovery_wait_timeout_sec": 30, "task_timeout_sec": 120, "step_timeout_sec": 10}},
                intervention_store=inv_store,
                now_fn=clk.now,
                sleep_fn=clk.sleep,
            )
            cap, toks = guard.ensure_ready(
                _capture_unlock, ocr_fn=_ocr_unlock, step_name="STEP_1", poll_interval_sec=1.0
            )
            self.assertTrue(cap["ok"])
            self.assertEqual(toks[0]["text"], "自动化")
            self.assertEqual(inv_store.get_active()["status"], "resolved")

            # B. User abort decision raises TaskAbortedByUserError immediately
            def _capture_fail():
                inv = inv_store.get_active()
                if inv and inv.get("status") == "pending":
                    inv_store.submit_decision(inv["id"], "abort", note="cancel now")
                return {"ok": False, "error": "no frame"}

            guard_abort = TaskGuard(
                task_name="test-abort",
                settings={"recovery": {"recovery_wait_timeout_sec": 30, "task_timeout_sec": 120, "step_timeout_sec": 10}},
                intervention_store=inv_store,
                now_fn=clk.now,
                sleep_fn=clk.sleep,
            )
            with self.assertRaises(TaskAbortedByUserError):
                guard_abort.ensure_ready(_capture_fail, step_name="ABORT_STEP", poll_interval_sec=1.0)

            # C. Extend increases deadline, then expiry exits deterministically with TaskTimeoutError
            extended = {"done": False}

            def _capture_extend_then_timeout():
                inv = inv_store.get_active()
                if inv and inv.get("status") == "pending" and not extended["done"]:
                    extended["done"] = True
                    inv_store.submit_decision(inv["id"], "extend", extend_sec=15)
                return {"ok": False, "error": "still disconnected"}

            guard_to = TaskGuard(
                task_name="test-timeout",
                settings={"recovery": {"recovery_wait_timeout_sec": 20, "task_timeout_sec": 60, "step_timeout_sec": 10}},
                intervention_store=inv_store,
                now_fn=clk.now,
                sleep_fn=clk.sleep,
            )
            with self.assertRaises(TaskTimeoutError):
                guard_to.ensure_ready(_capture_extend_then_timeout, step_name="TO_STEP", poll_interval_sec=5.0)

            # D. Per-step timeout enforcement
            guard_step = TaskGuard(
                task_name="test-step-to",
                settings={"recovery": {"step_timeout_sec": 10, "task_timeout_sec": 60}},
                intervention_store=inv_store,
            )
            with self.assertRaises(StepTimeoutError):
                guard_step.run_step_with_timeout("slow_step", lambda: time.sleep(0.3), timeout_sec=0.05)

    def test_monitor_health_and_intervention_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            live_dir = tmp / "live"
            log_dir = tmp / "logs"
            live_dir.mkdir()
            log_dir.mkdir()
            settings_path = log_dir / "platform_settings.json"
            _write_valid_jpeg(live_dir / "frame_00001.jpg")

            srv = start_monitor_thread(
                host="127.0.0.1",
                port=0,
                live_dir=live_dir,
                log_dir=log_dir,
                settings_path=settings_path,
                health_provider=lambda: {"status": "running", "restart_count": 1},
                reconnect_fn=lambda payload: {
                    "ok": False,
                    "stage": "target_verification",
                    "reason": "target_unverifiable_blind",
                    "action_taken": "opened_mirror_picker_only",
                    "target": payload["recovery"]["airplay_target_name"],
                },
            )
            try:
                base = f"http://127.0.0.1:{srv.server_address[1]}"
                code_h, data_h = _http_json(base + "/api/health")
                self.assertEqual(code_h, 200)
                self.assertEqual(data_h["airplay"]["status"], "live")
                self.assertEqual(data_h["airplay"]["supervisor"]["restart_count"], 1)

                # Post recovery settings update
                code_s, data_s = _http_json(
                    base + "/api/settings",
                    method="POST",
                    body={"recovery": {"step_timeout_sec": 60, "auto_hid_reconnect_airplay": True}},
                )
                self.assertEqual(code_s, 200)
                self.assertEqual(data_s["settings"]["recovery"]["step_timeout_sec"], 60)
                self.assertTrue(data_s["settings"]["recovery"]["auto_hid_reconnect_airplay"])

                # Trigger safe reconnect endpoint (must not blind-click)
                code_rc, data_rc = _http_json(base + "/api/reconnect_airplay", method="POST", body={})
                self.assertEqual(code_rc, 200)
                self.assertFalse(data_rc["ok"])
                self.assertEqual(data_rc["reconnect"]["reason"], "target_unverifiable_blind")

                # Open intervention and submit hid_open_mirror then abort decision via HTTP
                inv_store = InterventionStore(log_dir=log_dir)
                inv = inv_store.open_intervention(
                    kind="lock_screen",
                    title="等待解锁",
                    detail="请解锁手机",
                    step_name="STEP_X",
                    timeout_sec=120,
                )
                code_h2, data_h2 = _http_json(base + "/api/health")
                self.assertEqual(code_h2, 200)
                self.assertEqual(data_h2["intervention"]["id"], inv["id"])

                code_dec1, data_dec1 = _http_json(
                    base + "/api/intervention/decision",
                    method="POST",
                    body={"id": inv["id"], "decision": "hid_open_mirror"},
                )
                self.assertEqual(code_dec1, 200)
                self.assertEqual(data_dec1["reconnect"]["reason"], "target_unverifiable_blind")

                code_dec2, data_dec2 = _http_json(
                    base + "/api/intervention/decision",
                    method="POST",
                    body={"id": inv["id"], "decision": "abort"},
                )
                self.assertEqual(code_dec2, 200)
                self.assertEqual(data_dec2["intervention"]["status"], "aborted")

                with urlopen(base + "/settings", timeout=5) as sresp:
                    shtml = sresp.read().decode("utf-8")
                    self.assertIn("连接恢复、安全重连与超时保护", shtml)
                with urlopen(base + "/", timeout=5) as mresp:
                    mhtml = mresp.read().decode("utf-8")
                    self.assertIn("interventionModal", mhtml)
            finally:
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
