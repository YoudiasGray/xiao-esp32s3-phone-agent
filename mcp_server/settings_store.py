"""Thread-safe JSON-backed platform settings store with strict type and range clamping."""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import threading
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS_PATH = REPO_ROOT / "logs" / "platform_settings.json"

DEFAULT_PLATFORM_SETTINGS: dict[str, dict[str, Any]] = {
    "keep_awake": {
        "enabled": False,
        "auto_on_session": True,
        "mode": "key_ctrl",
        "interval_sec": 18,
        "ttl_sec": 0,
        "jitter": 48,
    },
    "hid": {
        "tap_wake_nudge": True,
        "tap_pre_delay_ms": 80,
        "tap_hold_ms": 55,
        "swipe_hold_end_ms": 120,
    },
    "scroll_capture": {
        "step_ratio": 0.44,
        "duration_ms": 520,
        "settle_sec": 0.85,
        "min_overlap_ratio": 0.08,
        "max_pages": 30,
    },
    "monitor": {
        "refresh_ms": 700,
        "show_overlay_default": True,
    },
    "recovery": {
        "uxplay_auto_restart": True,
        "uxplay_max_restarts": 5,
        "stale_frame_timeout_sec": 15,
        "step_timeout_sec": 45,
        "task_timeout_sec": 300,
        "recovery_wait_timeout_sec": 120,
        "auto_hid_reconnect_airplay": False,
        "require_target_verification": True,
        "airplay_target_name": "XIAO-Phone-Agent",
        "cc_swipe_start_x": 0.85,
        "cc_swipe_start_y": 0.02,
        "cc_swipe_end_y": 0.35,
        "cc_mirror_x": 0.38,
        "cc_mirror_y": 0.43,
    },
}


def default_settings_path() -> Path:
    """Return path to platform_settings.json (overridable via XIAO_SETTINGS_PATH)."""
    env = os.environ.get("XIAO_SETTINGS_PATH", "").strip()
    return Path(env) if env else DEFAULT_SETTINGS_PATH


def _coerce_bool(val: Any, fallback: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        if math.isnan(val):
            return fallback
        return bool(val)
    if isinstance(val, str):
        norm = val.strip().lower()
        if norm in {"true", "1", "yes", "on"}:
            return True
        if norm in {"false", "0", "no", "off"}:
            return False
    return fallback


def _clamp_int(val: Any, lo: int, hi: int, fallback: int) -> int:
    if isinstance(val, bool):
        return fallback
    try:
        num = float(val)
        if not math.isfinite(num):
            return fallback
        iv = int(round(num))
    except (TypeError, ValueError):
        return fallback
    return max(lo, min(hi, iv))


def _clamp_float(val: Any, lo: float, hi: float, fallback: float) -> float:
    if isinstance(val, bool):
        return fallback
    try:
        num = float(val)
        if not math.isfinite(num):
            return fallback
    except (TypeError, ValueError):
        return fallback
    clamped = max(lo, min(hi, num))
    return round(clamped, 4)


def sanitize_platform_settings(
    raw: dict[str, Any] | None,
    base: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    """Merge raw nested patch onto base (or defaults) and clamp every field."""
    seed = copy.deepcopy(base if base is not None else DEFAULT_PLATFORM_SETTINGS)
    src = raw if isinstance(raw, dict) else {}

    ka_in = src.get("keep_awake") if isinstance(src.get("keep_awake"), dict) else {}
    ka_base = seed["keep_awake"]
    raw_ka_mode = str(ka_in.get("mode", ka_base.get("mode", "key_ctrl")) or "").strip().lower()
    ka_mode = raw_ka_mode if raw_ka_mode in {"key_ctrl", "key_f15", "mouse", "both"} else str(ka_base.get("mode", "key_ctrl"))
    ka = {
        "enabled": _coerce_bool(ka_in.get("enabled", ka_base["enabled"]), bool(ka_base["enabled"])),
        "auto_on_session": _coerce_bool(
            ka_in.get("auto_on_session", ka_base["auto_on_session"]),
            bool(ka_base["auto_on_session"]),
        ),
        "mode": ka_mode,
        "interval_sec": _clamp_int(
            ka_in.get("interval_sec", ka_base["interval_sec"]),
            5,
            300,
            int(ka_base["interval_sec"]),
        ),
        "ttl_sec": _clamp_int(
            ka_in.get("ttl_sec", ka_base["ttl_sec"]),
            0,
            86400,
            int(ka_base["ttl_sec"]),
        ),
        "jitter": _clamp_int(
            ka_in.get("jitter", ka_base["jitter"]),
            1,
            256,
            int(ka_base["jitter"]),
        ),
    }

    hid_in = src.get("hid") if isinstance(src.get("hid"), dict) else {}
    hid_base = seed["hid"]
    hid = {
        "tap_wake_nudge": _coerce_bool(
            hid_in.get("tap_wake_nudge", hid_base["tap_wake_nudge"]),
            bool(hid_base["tap_wake_nudge"]),
        ),
        "tap_pre_delay_ms": _clamp_int(
            hid_in.get("tap_pre_delay_ms", hid_base["tap_pre_delay_ms"]),
            10,
            500,
            int(hid_base["tap_pre_delay_ms"]),
        ),
        "tap_hold_ms": _clamp_int(
            hid_in.get("tap_hold_ms", hid_base["tap_hold_ms"]),
            15,
            500,
            int(hid_base["tap_hold_ms"]),
        ),
        "swipe_hold_end_ms": _clamp_int(
            hid_in.get("swipe_hold_end_ms", hid_base["swipe_hold_end_ms"]),
            0,
            1000,
            int(hid_base["swipe_hold_end_ms"]),
        ),
    }

    sc_in = src.get("scroll_capture") if isinstance(src.get("scroll_capture"), dict) else {}
    sc_base = seed["scroll_capture"]
    scroll_capture = {
        "step_ratio": _clamp_float(
            sc_in.get("step_ratio", sc_base["step_ratio"]),
            0.15,
            0.75,
            float(sc_base["step_ratio"]),
        ),
        "duration_ms": _clamp_int(
            sc_in.get("duration_ms", sc_base["duration_ms"]),
            150,
            1500,
            int(sc_base["duration_ms"]),
        ),
        "settle_sec": _clamp_float(
            sc_in.get("settle_sec", sc_base["settle_sec"]),
            0.2,
            3.0,
            float(sc_base["settle_sec"]),
        ),
        "min_overlap_ratio": _clamp_float(
            sc_in.get("min_overlap_ratio", sc_base["min_overlap_ratio"]),
            0.02,
            0.40,
            float(sc_base["min_overlap_ratio"]),
        ),
        "max_pages": _clamp_int(
            sc_in.get("max_pages", sc_base["max_pages"]),
            1,
            100,
            int(sc_base["max_pages"]),
        ),
    }

    mon_in = src.get("monitor") if isinstance(src.get("monitor"), dict) else {}
    mon_base = seed["monitor"]
    monitor = {
        "refresh_ms": _clamp_int(
            mon_in.get("refresh_ms", mon_base["refresh_ms"]),
            250,
            5000,
            int(mon_base["refresh_ms"]),
        ),
        "show_overlay_default": _coerce_bool(
            mon_in.get("show_overlay_default", mon_base["show_overlay_default"]),
            bool(mon_base["show_overlay_default"]),
        ),
    }

    rec_in = src.get("recovery") if isinstance(src.get("recovery"), dict) else {}
    rec_base = seed["recovery"]
    raw_target = rec_in.get("airplay_target_name", rec_base["airplay_target_name"])
    target_name = str(raw_target).strip()[:64] if raw_target is not None else ""
    if not target_name:
        target_name = str(rec_base["airplay_target_name"])

    recovery = {
        "uxplay_auto_restart": _coerce_bool(
            rec_in.get("uxplay_auto_restart", rec_base["uxplay_auto_restart"]),
            bool(rec_base["uxplay_auto_restart"]),
        ),
        "uxplay_max_restarts": _clamp_int(
            rec_in.get("uxplay_max_restarts", rec_base["uxplay_max_restarts"]),
            1,
            20,
            int(rec_base["uxplay_max_restarts"]),
        ),
        "stale_frame_timeout_sec": _clamp_int(
            rec_in.get("stale_frame_timeout_sec", rec_base["stale_frame_timeout_sec"]),
            5,
            120,
            int(rec_base["stale_frame_timeout_sec"]),
        ),
        "step_timeout_sec": _clamp_int(
            rec_in.get("step_timeout_sec", rec_base["step_timeout_sec"]),
            10,
            300,
            int(rec_base["step_timeout_sec"]),
        ),
        "task_timeout_sec": _clamp_int(
            rec_in.get("task_timeout_sec", rec_base["task_timeout_sec"]),
            30,
            3600,
            int(rec_base["task_timeout_sec"]),
        ),
        "recovery_wait_timeout_sec": _clamp_int(
            rec_in.get("recovery_wait_timeout_sec", rec_base["recovery_wait_timeout_sec"]),
            15,
            900,
            int(rec_base["recovery_wait_timeout_sec"]),
        ),
        "auto_hid_reconnect_airplay": _coerce_bool(
            rec_in.get("auto_hid_reconnect_airplay", rec_base["auto_hid_reconnect_airplay"]),
            bool(rec_base["auto_hid_reconnect_airplay"]),
        ),
        "require_target_verification": _coerce_bool(
            rec_in.get("require_target_verification", rec_base["require_target_verification"]),
            bool(rec_base["require_target_verification"]),
        ),
        "airplay_target_name": target_name,
        "cc_swipe_start_x": _clamp_float(
            rec_in.get("cc_swipe_start_x", rec_base["cc_swipe_start_x"]),
            0.50,
            0.98,
            float(rec_base["cc_swipe_start_x"]),
        ),
        "cc_swipe_start_y": _clamp_float(
            rec_in.get("cc_swipe_start_y", rec_base["cc_swipe_start_y"]),
            0.01,
            0.12,
            float(rec_base["cc_swipe_start_y"]),
        ),
        "cc_swipe_end_y": _clamp_float(
            rec_in.get("cc_swipe_end_y", rec_base["cc_swipe_end_y"]),
            0.20,
            0.60,
            float(rec_base["cc_swipe_end_y"]),
        ),
        "cc_mirror_x": _clamp_float(
            rec_in.get("cc_mirror_x", rec_base["cc_mirror_x"]),
            0.05,
            0.95,
            float(rec_base["cc_mirror_x"]),
        ),
        "cc_mirror_y": _clamp_float(
            rec_in.get("cc_mirror_y", rec_base["cc_mirror_y"]),
            0.10,
            0.90,
            float(rec_base["cc_mirror_y"]),
        ),
    }

    return {
        "keep_awake": ka,
        "hid": hid,
        "scroll_capture": scroll_capture,
        "monitor": monitor,
        "recovery": recovery,
    }


def extract_device_settings_patch(resp: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Extract normalized keep_awake and hid settings patches from a chip response."""
    if not isinstance(resp, dict):
        return {}
    patch: dict[str, dict[str, Any]] = {}
    ka_map = {
        "keep_awake_enabled": "enabled",
        "keep_awake_mode": "mode",
        "keep_awake_interval_sec": "interval_sec",
        "keep_awake_ttl_sec": "ttl_sec",
        "keep_awake_jitter": "jitter",
    }
    ka_patch = {
        dst: resp[src]
        for src, dst in ka_map.items()
        if src in resp and resp[src] is not None
    }
    if ka_patch:
        patch["keep_awake"] = ka_patch

    hid_map = {
        "hid_tap_wake_nudge": "tap_wake_nudge",
        "hid_tap_pre_delay_ms": "tap_pre_delay_ms",
        "hid_tap_hold_ms": "tap_hold_ms",
        "hid_swipe_hold_end_ms": "swipe_hold_end_ms",
    }
    hid_patch = {
        dst: resp[src]
        for src, dst in hid_map.items()
        if src in resp and resp[src] is not None
    }
    if hid_patch:
        patch["hid"] = hid_patch
    return patch


class PlatformSettingsStore:
    """Thread-safe persistent store for runtime platform settings."""

    def __init__(self, settings_path: Path | str | None = None) -> None:
        self._explicit_path = Path(settings_path) if settings_path is not None else None
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._explicit_path if self._explicit_path is not None else default_settings_path()

    def _read_unlocked(self) -> dict[str, dict[str, Any]]:
        p = self.path
        if not p.is_file():
            return copy.deepcopy(DEFAULT_PLATFORM_SETTINGS)
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return copy.deepcopy(DEFAULT_PLATFORM_SETTINGS)
        return sanitize_platform_settings(raw if isinstance(raw, dict) else {})

    def _write_unlocked(self, data: dict[str, dict[str, Any]]) -> None:
        p = self.path
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        tmp.replace(p)

    def get(self) -> dict[str, dict[str, Any]]:
        """Return sanitized copy of current platform settings."""
        with self._lock:
            return copy.deepcopy(self._read_unlocked())

    def update(self, patch: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
        """Merge a partial nested patch, clamp all bounds, persist atomically, and return result."""
        with self._lock:
            current = self._read_unlocked()
            updated = sanitize_platform_settings(patch or {}, base=current)
            self._write_unlocked(updated)
            return copy.deepcopy(updated)

    def reset(self) -> dict[str, dict[str, Any]]:
        """Reset all settings to defaults, persist atomically, and return result."""
        with self._lock:
            defaults = copy.deepcopy(DEFAULT_PLATFORM_SETTINGS)
            self._write_unlocked(defaults)
            return copy.deepcopy(defaults)
