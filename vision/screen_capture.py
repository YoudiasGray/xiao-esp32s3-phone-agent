"""PC screen capture helpers for Android (ADB) and Windows mirror windows."""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import asdict, dataclass
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any

import numpy as np
from PIL import Image, ImageGrab

try:
    import win32gui
    import win32ui
except ImportError:  # Non-Windows CI / headless environments
    win32gui = None  # type: ignore[assignment]
    win32ui = None  # type: ignore[assignment]

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PW_CLIENTONLY = 0x1
PW_RENDERFULLCONTENT = 0x2

MIRROR_TITLE_PATTERNS = (
    "uxplay",
    "scrcpy",
    "airplay",
    "lonelyscreen",
    "airserver",
    "letsview",
    "iphone",
    "ipad",
    "mirror",
)

_DPI_AWARE_SET = False


@dataclass
class CaptureResult:
    """Structured result returned by screen capture functions."""

    ok: bool
    source: str
    target: str
    path: str
    width: int
    height: int
    raw_width: int
    raw_height: int
    crop_box: list[int]
    elapsed_ms: int
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Convert this CaptureResult into a JSON-serializable dictionary."""
        return asdict(self)


def _elapsed_ms(start: float) -> int:
    return int(round((time.perf_counter() - start) * 1000))


def _ensure_dpi_awareness() -> None:
    """Enable per-monitor DPI awareness once so Win32 rects match physical pixels."""
    global _DPI_AWARE_SET
    if _DPI_AWARE_SET:
        return
    user32 = ctypes.windll.user32
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass
    _DPI_AWARE_SET = True


def _first_existing_file(candidates: list[str | None]) -> str | None:
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def find_adb() -> str | None:
    """Locate the adb executable via PATH or standard Android SDK env vars."""
    candidates: list[str | None] = [shutil.which("adb")]
    for env_var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        sdk_root = os.environ.get(env_var)
        if sdk_root:
            candidates.append(os.path.join(sdk_root, "platform-tools", "adb.exe"))
            candidates.append(os.path.join(sdk_root, "platform-tools", "adb"))
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.append(
            os.path.join(local_appdata, "Android", "Sdk", "platform-tools", "adb.exe")
        )
    return _first_existing_file(candidates)


def find_scrcpy() -> str | None:
    """Locate the scrcpy executable on PATH."""
    return _first_existing_file([shutil.which("scrcpy")])


def find_uxplay() -> str | None:
    """Locate the UxPlay executable on PATH or MSYS2 UCRT64 default location."""
    return _first_existing_file(
        [shutil.which("uxplay"), r"C:\msys64\ucrt64\bin\uxplay.exe"]
    )


def list_android_devices() -> list[dict[str, str]]:
    """List attached Android devices parsed from `adb devices -l`."""
    adb = find_adb()
    if not adb:
        return []
    try:
        proc = subprocess.run(
            [adb, "devices", "-l"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except Exception:
        return []

    if proc.returncode != 0:
        return []

    devices: list[dict[str, str]] = []
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if (
            not line
            or line.startswith("List of devices attached")
            or line.startswith("*")
        ):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        meta: dict[str, str] = {}
        for token in parts[2:]:
            if ":" in token:
                key, val = token.split(":", 1)
                meta[key] = val
        devices.append(
            {
                "serial": parts[0],
                "state": parts[1],
                "model": meta.get("model", ""),
                "device": meta.get("device", ""),
                "transport_id": meta.get("transport_id", ""),
            }
        )
    return devices


def _resolve_out_path(out_path: str | None, prefix: str) -> Path:
    if out_path:
        path = Path(out_path)
    else:
        cache_dir = Path(tempfile.gettempdir()) / "screen_capture"
        path = cache_dir / f"{prefix}_{int(time.time() * 1000)}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _downscale_and_save(
    img: Image.Image, out_path: str | None, prefix: str, max_dim: int | None
) -> tuple[Image.Image, Path]:
    if max_dim is not None and max_dim > 0 and max(img.size) > max_dim:
        w, h = img.size
        scale = max_dim / float(max(w, h))
        new_size = (max(1, round(w * scale)), max(1, round(h * scale)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)
    target_path = _resolve_out_path(out_path, prefix)
    img.save(target_path, format="PNG")
    return img, target_path


def capture_android(
    serial: str | None = None,
    out_path: str | None = None,
    max_dim: int | None = 1280,
) -> CaptureResult:
    """Capture an Android device screen via `adb exec-out screencap -p`."""
    start = time.perf_counter()
    target = serial or "default"
    adb = find_adb()
    if not adb:
        return CaptureResult(
            ok=False,
            source="android_adb",
            target=target,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error="adb executable not found",
        )

    cmd = [adb]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(["exec-out", "screencap", "-p"])

    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=15)
    except Exception as exc:
        return CaptureResult(
            ok=False,
            source="android_adb",
            target=target,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=f"adb screencap failed: {exc}",
        )

    if proc.returncode != 0 or not proc.stdout.startswith(PNG_MAGIC):
        stderr_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        detail = stderr_msg or f"invalid PNG output (exit={proc.returncode})"
        return CaptureResult(
            ok=False,
            source="android_adb",
            target=target,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=detail,
        )

    try:
        with Image.open(io.BytesIO(proc.stdout)) as opened:
            opened.load()
            img = opened.copy()
        raw_w, raw_h = img.size
        crop_box = [0, 0, raw_w, raw_h]
        saved_img, saved_path = _downscale_and_save(img, out_path, "android", max_dim)
    except Exception as exc:
        return CaptureResult(
            ok=False,
            source="android_adb",
            target=target,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=f"failed to decode/save PNG: {exc}",
        )

    return CaptureResult(
        ok=True,
        source="android_adb",
        target=target,
        path=str(saved_path.resolve()),
        width=saved_img.width,
        height=saved_img.height,
        raw_width=raw_w,
        raw_height=raw_h,
        crop_box=crop_box,
        elapsed_ms=_elapsed_ms(start),
    )


def list_mirror_windows(include_all: bool = False) -> list[dict[str, Any]]:
    """Enumerate visible non-minimized top-level windows with positive client rects."""
    if win32gui is None:
        return []
    _ensure_dpi_awareness()
    results: list[dict[str, Any]] = []

    def _callback(hwnd: int, _extra: Any) -> bool:
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd).strip()
            if not title:
                return True
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            w = right - left
            h = bottom - top
            if w <= 20 or h <= 20:
                return True
            title_lower = title.lower()
            matched = any(pat in title_lower for pat in MIRROR_TITLE_PATTERNS)
            if include_all or matched:
                results.append(
                    {
                        "hwnd": int(hwnd),
                        "title": title,
                        "width": int(w),
                        "height": int(h),
                        "matched_mirror": matched,
                    }
                )
        except Exception:
            return True
        return True

    # Win32 EnumWindows returns FALSE (raising pywintypes.error) on headless desktops
    # with zero top-level windows or if a window closes mid-enumeration.
    try:
        win32gui.EnumWindows(_callback, None)
    except Exception:
        pass
    return results


def crop_black_borders(
    img: Image.Image, threshold: int = 12, min_content_ratio: float = 0.05
) -> tuple[Image.Image, list[int]]:
    """Remove letterbox/pillarbox black borders using 95th-percentile row/col intensity."""
    w, h = img.size
    if w == 0 or h == 0:
        return img, [0, 0, w, h]

    gray = np.asarray(img.convert("L"))
    row_p95 = np.percentile(gray, 95, axis=1)
    col_p95 = np.percentile(gray, 95, axis=0)

    active_rows = np.where(row_p95 > threshold)[0]
    active_cols = np.where(col_p95 > threshold)[0]
    if active_rows.size == 0 or active_cols.size == 0:
        return img, [0, 0, w, h]

    y0 = int(active_rows[0])
    y1 = int(active_rows[-1]) + 1
    x0 = int(active_cols[0])
    x1 = int(active_cols[-1]) + 1
    cw = x1 - x0
    ch = y1 - y0

    if (cw * ch) / float(w * h) < min_content_ratio:
        return img, [0, 0, w, h]

    return img.crop((x0, y0, x1, y1)), [x0, y0, cw, ch]


def _is_all_black(img: Image.Image) -> bool:
    return int(np.asarray(img).max()) <= 2


def _print_window_to_image(
    hwnd: int, width: int, height: int, flags: int
) -> Image.Image | None:
    hwnd_dc = 0
    save_dc = None
    save_bitmap = None
    old_bmp = None
    client_only = bool(flags & PW_CLIENTONLY)
    try:
        hwnd_dc = win32gui.GetDC(hwnd) if client_only else win32gui.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
        save_dc = mfc_dc.CreateCompatibleDC()
        save_bitmap = win32ui.CreateBitmap()
        save_bitmap.CreateCompatibleBitmap(mfc_dc, width, height)
        old_bmp = save_dc.SelectObject(save_bitmap)
        ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), flags)
        if not ok:
            return None
        bmpinfo = save_bitmap.GetInfo()
        bmpstr = save_bitmap.GetBitmapBits(True)
        return Image.frombuffer(
            "RGB",
            (bmpinfo["bmWidth"], bmpinfo["bmHeight"]),
            bmpstr,
            "raw",
            "BGRX",
            0,
            1,
        ).copy()
    except Exception:
        return None
    finally:
        if save_dc is not None and old_bmp is not None:
            try:
                save_dc.SelectObject(old_bmp)
            except Exception:
                pass
        if save_bitmap is not None:
            try:
                win32gui.DeleteObject(save_bitmap.GetHandle())
            except Exception:
                pass
        if save_dc is not None:
            try:
                save_dc.DeleteDC()
            except Exception:
                pass
        if hwnd_dc:
            try:
                win32gui.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass


def _resolve_target_window(
    title_pattern: str, hwnd: int | None
) -> tuple[int, str] | None:
    if hwnd is not None:
        try:
            if not win32gui.IsWindow(hwnd) or win32gui.IsIconic(hwnd):
                return None
            left, top, right, bottom = win32gui.GetClientRect(hwnd)
            if right - left <= 0 or bottom - top <= 0:
                return None
            return int(hwnd), win32gui.GetWindowText(hwnd).strip() or f"hwnd:{hwnd}"
        except Exception:
            return None

    windows = list_mirror_windows(include_all=True)
    needle = title_pattern.lower()
    for win in windows:
        if needle in win["title"].lower():
            return win["hwnd"], win["title"]

    try:
        regex = re.compile(title_pattern, re.IGNORECASE)
    except re.error:
        return None
    for win in windows:
        if regex.search(win["title"]):
            return win["hwnd"], win["title"]
    return None


def _grab_window_client(hwnd: int) -> Image.Image | None:
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    cw, ch = right - left, bottom - top
    if cw <= 0 or ch <= 0:
        return None

    img = _print_window_to_image(hwnd, cw, ch, PW_CLIENTONLY | PW_RENDERFULLCONTENT)
    if img is not None and not _is_all_black(img):
        return img

    wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)
    ww, wh = wr - wl, wb - wt
    cx, cy = win32gui.ClientToScreen(hwnd, (0, 0))
    if ww > 0 and wh > 0:
        full_img = _print_window_to_image(hwnd, ww, wh, PW_RENDERFULLCONTENT)
        if full_img is not None:
            ox = max(0, cx - wl)
            oy = max(0, cy - wt)
            cropped = full_img.crop((ox, oy, min(ww, ox + cw), min(wh, oy + ch)))
            if cropped.width > 0 and cropped.height > 0 and not _is_all_black(cropped):
                return cropped

    grabbed = ImageGrab.grab(bbox=(cx, cy, cx + cw, cy + ch), all_screens=True)
    return grabbed.convert("RGB")


def capture_window(
    title_pattern: str = "UxPlay",
    hwnd: int | None = None,
    auto_crop: bool = True,
    out_path: str | None = None,
    max_dim: int | None = 1280,
) -> CaptureResult:
    """Capture a Windows mirror window client area with optional border auto-crop."""
    start = time.perf_counter()
    target_label = f"hwnd:{hwnd}" if hwnd is not None else title_pattern
    if win32gui is None or win32ui is None:
        return CaptureResult(
            ok=False,
            source="window",
            target=target_label,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error="win32gui_unavailable_on_this_platform",
        )
    _ensure_dpi_awareness()

    resolved = _resolve_target_window(title_pattern, hwnd)
    if resolved is None:
        return CaptureResult(
            ok=False,
            source="window",
            target=target_label,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=f"No visible non-minimized window matching {target_label!r}",
        )

    target_hwnd, window_title = resolved
    try:
        img = _grab_window_client(target_hwnd)
        if img is None:
            raise RuntimeError("window client rect is empty or capture failed")
        raw_w, raw_h = img.size
        if auto_crop:
            img, crop_box = crop_black_borders(img)
        else:
            crop_box = [0, 0, raw_w, raw_h]
        saved_img, saved_path = _downscale_and_save(img, out_path, "window", max_dim)
    except Exception as exc:
        return CaptureResult(
            ok=False,
            source="window",
            target=window_title,
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=str(exc),
        )

    return CaptureResult(
        ok=True,
        source="window",
        target=window_title,
        path=str(saved_path.resolve()),
        width=saved_img.width,
        height=saved_img.height,
        raw_width=raw_w,
        raw_height=raw_h,
        crop_box=crop_box,
        elapsed_ms=_elapsed_ms(start),
    )


def default_live_dir() -> Path:
    """Return directory holding headless live rolling AirPlay frames."""
    env_dir = os.environ.get("XIAO_LIVE_FRAME_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return Path(__file__).resolve().parent / ".live"


def _is_complete_image(path: Path) -> bool:
    """Verify file is non-empty and ends with a complete JPEG/PNG EOI trailer."""
    try:
        size = path.stat().st_size
        if size < 32:
            return False
        suffix = path.suffix.lower()
        with path.open("rb") as fh:
            head = fh.read(8)
            fh.seek(max(0, size - 16))
            tail = fh.read(16)
        if suffix in {".jpg", ".jpeg"}:
            return head.startswith(b"\xff\xd8") and tail.endswith(b"\xff\xd9")
        if suffix == ".png":
            return head.startswith(PNG_MAGIC) and b"IEND\xaeB`\x82" in tail
        return False
    except OSError:
        return False


def find_latest_live_frame(
    live_dir: Path | str | None = None,
    max_age_sec: float = 300.0,
) -> tuple[Path | None, float | None]:
    """Return (latest_complete_frame_path, age_seconds) if within max_age_sec."""
    ldir = Path(live_dir) if live_dir is not None else default_live_dir()
    if not ldir.is_dir():
        return None, None

    candidates: list[tuple[float, Path]] = []
    for p in ldir.iterdir():
        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png"}:
            try:
                candidates.append((p.stat().st_mtime, p))
            except OSError:
                continue

    if not candidates:
        return None, None

    candidates.sort(key=lambda item: item[0], reverse=True)
    now = time.time()
    latest_age: float | None = None
    for mtime, path in candidates:
        if not _is_complete_image(path):
            continue
        age = max(0.0, round(now - mtime, 3))
        if latest_age is None:
            latest_age = age
        if age <= max_age_sec:
            return path, age
        return None, age
    return None, latest_age


def capture_live_frame(
    live_dir: Path | str | None = None,
    max_age_sec: float = 300.0,
    auto_crop: bool = True,
    out_path: str | None = None,
    max_dim: int | None = 1280,
) -> CaptureResult:
    """Load the latest complete headless live frame with optional border auto-crop."""
    start = time.perf_counter()
    ldir = Path(live_dir) if live_dir is not None else default_live_dir()
    frame_path, age_sec = find_latest_live_frame(live_dir=ldir, max_age_sec=max_age_sec)
    if frame_path is None:
        detail = (
            f"Latest live frame is stale (age={age_sec}s > {max_age_sec}s)"
            if age_sec is not None
            else f"No live frames found in {ldir}. Start `python -m vision.headless_airplay` and mirror iPhone."
        )
        return CaptureResult(
            ok=False,
            source="live_frame",
            target=str(ldir),
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=detail,
        )

    try:
        with Image.open(frame_path) as opened:
            opened.load()
            img = opened.copy()
        raw_w, raw_h = img.size
        if auto_crop:
            img, crop_box = crop_black_borders(img)
        else:
            crop_box = [0, 0, raw_w, raw_h]
        saved_img, saved_path = _downscale_and_save(img, out_path, "live", max_dim)
    except Exception as exc:
        return CaptureResult(
            ok=False,
            source="live_frame",
            target=str(frame_path),
            path="",
            width=0,
            height=0,
            raw_width=0,
            raw_height=0,
            crop_box=[0, 0, 0, 0],
            elapsed_ms=_elapsed_ms(start),
            error=f"failed to load live frame: {exc}",
        )

    return CaptureResult(
        ok=True,
        source="live_frame",
        target=str(frame_path.resolve()),
        path=str(saved_path.resolve()),
        width=saved_img.width,
        height=saved_img.height,
        raw_width=raw_w,
        raw_height=raw_h,
        crop_box=crop_box,
        elapsed_ms=_elapsed_ms(start),
    )


def list_targets(include_all_windows: bool = False) -> dict[str, Any]:
    """Discover available capture tools, live headless frames, Android devices, and mirror windows."""
    ldir = default_live_dir()
    frame_path, age_sec = find_latest_live_frame(live_dir=ldir)
    return {
        "adb_path": find_adb(),
        "scrcpy_path": find_scrcpy(),
        "uxplay_path": find_uxplay(),
        "live_frame": {
            "dir": str(ldir),
            "available": frame_path is not None,
            "latest_file": str(frame_path) if frame_path is not None else "",
            "age_sec": age_sec,
        },
        "android_devices": list_android_devices(),
        "mirror_windows": list_mirror_windows(include_all=include_all_windows),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m vision.screen_capture",
        description="PC screen capture CLI for Android ADB and mirror windows.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_targets = sub.add_parser("targets", help="List capture tools and targets.")
    p_targets.add_argument(
        "--all", action="store_true", help="Include all visible desktop windows."
    )

    p_android = sub.add_parser("android", help="Capture Android screen via ADB.")
    p_android.add_argument("--serial", default=None, help="ADB device serial.")
    p_android.add_argument("--out", default=None, help="Output PNG file path.")
    p_android.add_argument(
        "--max-dim", type=int, default=1280, help="Max width/height (<=0 disables)."
    )

    p_window = sub.add_parser("window", help="Capture a Windows mirror window.")
    p_window.add_argument(
        "--title", default="UxPlay", help="Window title substring or regex."
    )
    p_window.add_argument("--hwnd", type=int, default=None, help="Explicit window HWND.")
    p_window.add_argument(
        "--no-crop", action="store_true", help="Disable black border auto-crop."
    )
    p_window.add_argument("--out", default=None, help="Output PNG file path.")
    p_window.add_argument(
        "--max-dim", type=int, default=1280, help="Max width/height (<=0 disables)."
    )

    p_live = sub.add_parser("live", help="Capture latest frame from headless AirPlay receiver.")
    p_live.add_argument("--live-dir", default=None, help="Directory holding rolling live frames.")
    p_live.add_argument("--max-age", type=float, default=30.0, help="Max allowed frame age in seconds.")
    p_live.add_argument("--no-crop", action="store_true", help="Disable black border auto-crop.")
    p_live.add_argument("--out", default=None, help="Output PNG file path.")
    p_live.add_argument(
        "--max-dim", type=int, default=1280, help="Max width/height (<=0 disables)."
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point returning 0 on success and 1 on failure."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "targets":
        payload = list_targets(include_all_windows=args.all)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    if args.command == "android":
        max_dim = args.max_dim if args.max_dim > 0 else None
        result = capture_android(
            serial=args.serial, out_path=args.out, max_dim=max_dim
        )
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1

    if args.command == "window":
        max_dim = args.max_dim if args.max_dim > 0 else None
        result = capture_window(
            title_pattern=args.title,
            hwnd=args.hwnd,
            auto_crop=not args.no_crop,
            out_path=args.out,
            max_dim=max_dim,
        )
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1

    if args.command == "live":
        max_dim = args.max_dim if args.max_dim > 0 else None
        result = capture_live_frame(
            live_dir=args.live_dir,
            max_age_sec=args.max_age,
            auto_crop=not args.no_crop,
            out_path=args.out,
            max_dim=max_dim,
        )
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        return 0 if result.ok else 1

    return 1


if __name__ == "__main__":
    sys.exit(main())
