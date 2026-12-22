"""Screen capture utilities for Android ADB and Windows mirror windows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vision.human_yield_guard import (
        AUTH_GATE_KEYWORDS,
        HumanYieldGuard,
        HumanYieldResumed,
        frame_mae,
        is_blank_frame,
    )
    from vision.screen_capture import (
        MIRROR_TITLE_PATTERNS,
        CaptureResult,
        capture_android,
        capture_live_frame,
        capture_window,
        crop_black_borders,
        default_live_dir,
        find_adb,
        find_latest_live_frame,
        find_scrcpy,
        find_uxplay,
        list_android_devices,
        list_mirror_windows,
        list_targets,
    )

_YIELD_EXPORTS = {
    "AUTH_GATE_KEYWORDS",
    "HumanYieldGuard",
    "HumanYieldResumed",
    "frame_mae",
    "is_blank_frame",
}

__all__ = [
    "AUTH_GATE_KEYWORDS",
    "HumanYieldGuard",
    "HumanYieldResumed",
    "MIRROR_TITLE_PATTERNS",
    "CaptureResult",
    "capture_android",
    "capture_live_frame",
    "capture_window",
    "crop_black_borders",
    "default_live_dir",
    "find_adb",
    "find_latest_live_frame",
    "find_scrcpy",
    "find_uxplay",
    "frame_mae",
    "is_blank_frame",
    "list_android_devices",
    "list_mirror_windows",
    "list_targets",
]


def __getattr__(name: str) -> Any:
    if name in _YIELD_EXPORTS:
        from vision import human_yield_guard

        return getattr(human_yield_guard, name)
    if name in __all__:
        from vision import screen_capture

        return getattr(screen_capture, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
