"""Screen capture utilities for Android ADB and Windows mirror windows."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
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

__all__ = [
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
    "list_android_devices",
    "list_mirror_windows",
    "list_targets",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from vision import screen_capture

        return getattr(screen_capture, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
