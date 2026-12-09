"""Decoupled long-list scroll-and-capture pipeline with middle-band overlap and auto-bottom checks."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable
import uuid

import cv2
import numpy as np
from PIL import Image

from vision.screen_capture import (
    CaptureResult,
    capture_android,
    capture_live_frame,
    capture_window,
    list_targets,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CAPTURE_ROOT = REPO_ROOT / "logs" / "captures"


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_capture_root() -> Path:
    """Return root directory for immutable scroll-capture batches."""
    env = os.environ.get("XIAO_CAPTURE_DIR", "").strip()
    return Path(env) if env else DEFAULT_CAPTURE_ROOT


def _default_capture(
    source: str = "auto",
    target: str = "",
    auto_crop: bool = True,
    max_dim: int | None = 1280,
) -> CaptureResult:
    """Capture a single screen frame using vision.screen_capture backends."""
    src = (source or "auto").strip().lower()
    tgt = (target or "").strip()

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
        tmp_path = tf.name

    try:
        if src == "live":
            res = capture_live_frame(
                live_dir=tgt or None,
                auto_crop=auto_crop,
                out_path=tmp_path,
                max_dim=max_dim,
            )
        elif src == "android":
            res = capture_android(
                serial=tgt or None,
                out_path=tmp_path,
                max_dim=max_dim,
            )
        elif src == "window":
            res = capture_window(
                title_pattern=tgt or "UxPlay",
                auto_crop=auto_crop,
                out_path=tmp_path,
                max_dim=max_dim,
            )
        elif src == "auto":
            targets = list_targets()
            android_online = [
                d for d in targets.get("android_devices", []) if d.get("state") == "device"
            ]
            windows = targets.get("mirror_windows", [])
            live_ready = bool(targets.get("live_frame", {}).get("available"))

            if tgt:
                matched_win = next(
                    (w for w in windows if tgt.lower() in w["title"].lower()), None
                )
                matched_adb = next(
                    (d for d in android_online if d["serial"] == tgt), None
                )
                if matched_win is not None:
                    res = capture_window(
                        hwnd=matched_win["hwnd"],
                        title_pattern=matched_win["title"],
                        auto_crop=auto_crop,
                        out_path=tmp_path,
                        max_dim=max_dim,
                    )
                elif matched_adb is not None:
                    res = capture_android(
                        serial=matched_adb["serial"],
                        out_path=tmp_path,
                        max_dim=max_dim,
                    )
                else:
                    res = capture_window(
                        title_pattern=tgt,
                        auto_crop=auto_crop,
                        out_path=tmp_path,
                        max_dim=max_dim,
                    )
            elif live_ready:
                res = capture_live_frame(
                    auto_crop=auto_crop, out_path=tmp_path, max_dim=max_dim
                )
            elif android_online and not windows:
                res = capture_android(
                    serial=android_online[0]["serial"],
                    out_path=tmp_path,
                    max_dim=max_dim,
                )
            elif windows:
                res = capture_window(
                    hwnd=windows[0]["hwnd"],
                    title_pattern=windows[0]["title"],
                    auto_crop=auto_crop,
                    out_path=tmp_path,
                    max_dim=max_dim,
                )
            else:
                res = CaptureResult(
                    ok=False,
                    source="auto",
                    target=tgt,
                    path="",
                    width=0,
                    height=0,
                    raw_width=0,
                    raw_height=0,
                    crop_box=[0, 0, 0, 0],
                    elapsed_ms=0,
                    error="no_capture_target_found",
                )
        else:
            res = CaptureResult(
                ok=False,
                source=src,
                target=tgt,
                path="",
                width=0,
                height=0,
                raw_width=0,
                raw_height=0,
                crop_box=[0, 0, 0, 0],
                elapsed_ms=0,
                error=f"invalid_source: {source}",
            )

        if res.ok and res.path and Path(res.path).is_file():
            with Image.open(res.path) as opened:
                opened.load()
                img = opened.copy().convert("RGB")
            # Attach loaded image on result object dynamically to avoid keeping temp file.
            res_dict = res.to_dict()
            res_dict["_image"] = img
            return res_dict  # type: ignore[return-value]
        return res
    finally:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass


def _default_swipe(
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    duration_ms: int = 420,
    hold_end_ms: int = 150,
) -> dict[str, Any]:
    from mcp_server.transport import XiaoTransport

    transport = XiaoTransport()
    return transport.request(
        "swipe",
        x1=x1,
        y1=y1,
        x2=x2,
        y2=y2,
        duration_ms=duration_ms,
        profile="ease_out",
        brake_ms=140,
        hold_end_ms=hold_end_ms,
    )


def _coerce_captured_image(raw: Any) -> tuple[Image.Image | None, str]:
    """Convert capture_fn return value into an in-memory RGB PIL Image."""
    if isinstance(raw, Image.Image):
        return raw.convert("RGB"), ""
    if isinstance(raw, (str, Path)):
        p = Path(raw)
        if not p.is_file():
            return None, f"capture_file_not_found: {p}"
        with Image.open(p) as opened:
            opened.load()
            return opened.copy().convert("RGB"), ""
    if isinstance(raw, CaptureResult):
        if not raw.ok:
            return None, raw.error or "capture_failed"
        p = Path(raw.path)
        if not p.is_file():
            return None, f"capture_file_not_found: {p}"
        with Image.open(p) as opened:
            opened.load()
            return opened.copy().convert("RGB"), ""
    if isinstance(raw, dict):
        if not raw.get("ok", True):
            return None, str(raw.get("error") or "capture_failed")
        if isinstance(raw.get("_image"), Image.Image):
            return raw["_image"].convert("RGB"), ""
        if raw.get("path"):
            p = Path(str(raw["path"]))
            if not p.is_file():
                return None, f"capture_file_not_found: {p}"
            with Image.open(p) as opened:
                opened.load()
                return opened.copy().convert("RGB"), ""
    return None, f"unsupported_capture_return: {type(raw).__name__}"


def extract_middle_band(
    img: Image.Image,
    top_ignore: float = 0.10,
    bottom_ignore: float = 0.14,
    right_ignore: float = 0.06,
) -> np.ndarray:
    """Crop out status bar, bottom search/home bar, and right index scrubber into uint8 grayscale."""
    gray = np.asarray(img.convert("L"), dtype=np.uint8)
    h, w = gray.shape
    if h <= 4 or w <= 4:
        return gray

    t_frac = max(0.0, min(0.45, float(top_ignore)))
    b_frac = max(0.0, min(0.45, float(bottom_ignore)))
    r_frac = max(0.0, min(0.45, float(right_ignore)))

    y0 = max(0, min(h - 2, int(round(h * t_frac))))
    y1 = max(y0 + 2, min(h, int(round(h * (1.0 - b_frac)))))
    x1 = max(2, min(w, int(round(w * (1.0 - r_frac)))))
    return gray[y0:y1, 0:x1]


def _match_band_shape(prev_band: np.ndarray, curr_band: np.ndarray) -> np.ndarray:
    if curr_band.shape == prev_band.shape:
        return curr_band
    return cv2.resize(
        curr_band,
        (prev_band.shape[1], prev_band.shape[0]),
        interpolation=cv2.INTER_AREA,
    )


def compare_middle_bands(
    prev_band: np.ndarray,
    curr_band: np.ndarray,
    diff_threshold: float = 1.5,
    corr_threshold: float = 0.995,
) -> tuple[bool, float, float]:
    """Compare consecutive middle-bands using mean-abs-diff and normalized correlation."""
    curr_aligned = _match_band_shape(prev_band, curr_band)
    diff = float(
        np.mean(
            np.abs(prev_band.astype(np.float32) - curr_aligned.astype(np.float32))
        )
    )
    prev_std = float(np.std(prev_band))
    curr_std = float(np.std(curr_aligned))
    if prev_std < 1e-3 and curr_std < 1e-3:
        corr = 1.0 if diff <= diff_threshold else 0.0
    elif prev_std < 1e-3 or curr_std < 1e-3:
        corr = 0.0
    else:
        res = cv2.matchTemplate(curr_aligned, prev_band, cv2.TM_CCOEFF_NORMED)
        corr = float(res[0, 0])
        if not np.isfinite(corr):
            corr = 0.0

    is_same = (diff <= diff_threshold) or (corr >= corr_threshold)
    return is_same, round(diff, 4), round(corr, 6)


def estimate_middle_band_overlap(
    prev_band: np.ndarray,
    curr_band: np.ndarray,
    scroll_down: bool = True,
    min_confidence: float = 0.90,
    max_patch_mad: float = 6.0,
) -> dict[str, Any]:
    """Estimate vertical overlap ratio between consecutive middle-bands via cv2.matchTemplate."""
    curr_aligned = _match_band_shape(prev_band, curr_band)
    bh, _bw = prev_band.shape
    strip_h = max(16, min(56, int(round(bh * 0.06))))
    if bh <= strip_h + 4:
        return {"overlap_ratio": 0.0, "confidence": 0.0, "matched": False}

    step = max(4, strip_h // 2)
    max_shift = max(0, bh // 4)

    if scroll_down:
        prev_y0 = bh - strip_h
        chosen_y0 = prev_y0
        for off in range(0, max_shift + 1, step):
            cand_y0 = prev_y0 - off
            if cand_y0 < 0:
                break
            if float(np.std(prev_band[cand_y0 : cand_y0 + strip_h, :])) >= 2.0:
                chosen_y0 = cand_y0
                break
        template = prev_band[chosen_y0 : chosen_y0 + strip_h, :]
        if float(np.std(template)) < 1e-3:
            return {"overlap_ratio": 0.0, "confidence": 0.0, "matched": False}

        # Search in the upper portion of curr_band where forward scroll keeps match_y <= chosen_y0.
        search_end = min(bh, chosen_y0 + strip_h)
        search_region = curr_aligned[0:search_end, :]
        if search_region.shape[0] < strip_h:
            return {"overlap_ratio": 0.0, "confidence": 0.0, "matched": False}

        res = cv2.matchTemplate(search_region, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        conf = float(max_val) if np.isfinite(max_val) else 0.0
        match_y = int(max_loc[1])
        patch = search_region[match_y : match_y + strip_h, :]
        patch_mad = float(
            np.mean(np.abs(template.astype(np.float32) - patch.astype(np.float32)))
        )
        if conf < min_confidence or patch_mad > max_patch_mad:
            return {
                "overlap_ratio": 0.0,
                "confidence": round(conf, 4),
                "matched": False,
            }
        overlap_px = match_y + (bh - chosen_y0)
        ratio = max(0.0, min(1.0, overlap_px / float(bh)))
        return {
            "overlap_ratio": round(ratio, 4),
            "confidence": round(conf, 4),
            "matched": True,
        }

    # Scroll up: content shifts downward; top strip of prev_band matches lower part of curr_band.
    chosen_y0 = 0
    for off in range(0, max_shift + 1, step):
        if off + strip_h > bh:
            break
        if float(np.std(prev_band[off : off + strip_h, :])) >= 2.0:
            chosen_y0 = off
            break
    template = prev_band[chosen_y0 : chosen_y0 + strip_h, :]
    if float(np.std(template)) < 1e-3:
        return {"overlap_ratio": 0.0, "confidence": 0.0, "matched": False}

    search_region = curr_aligned[chosen_y0:, :]
    if search_region.shape[0] < strip_h:
        return {"overlap_ratio": 0.0, "confidence": 0.0, "matched": False}

    res = cv2.matchTemplate(search_region, template, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    conf = float(max_val) if np.isfinite(max_val) else 0.0
    delta = int(max_loc[1])
    patch = search_region[delta : delta + strip_h, :]
    patch_mad = float(
        np.mean(np.abs(template.astype(np.float32) - patch.astype(np.float32)))
    )
    if conf < min_confidence or patch_mad > max_patch_mad:
        return {
            "overlap_ratio": 0.0,
            "confidence": round(conf, 4),
            "matched": False,
        }
    overlap_px = bh - delta
    ratio = max(0.0, min(1.0, overlap_px / float(bh)))
    return {
        "overlap_ratio": round(ratio, 4),
        "confidence": round(conf, 4),
        "matched": True,
    }


def _invoke_swipe(
    swipe_fn: Callable[..., Any],
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    duration_ms: int,
    hold_end_ms: int,
) -> dict[str, Any]:
    res = swipe_fn(x1, y1, x2, y2, duration_ms=duration_ms, hold_end_ms=hold_end_ms)
    if isinstance(res, dict):
        return res
    return {"ok": True}


def scroll_capture_series(
    *,
    out_dir: str | Path | None = None,
    source: str = "auto",
    target: str = "",
    note: str = "",
    max_pages: int = 20,
    x1: float = 0.5,
    y1: float = 0.72,
    x2: float = 0.5,
    y2: float = 0.30,
    duration_ms: int = 420,
    hold_end_ms: int = 150,
    settle_sec: float = 0.55,
    top_ignore: float = 0.10,
    bottom_ignore: float = 0.14,
    right_ignore: float = 0.06,
    bottom_diff_threshold: float = 1.5,
    bottom_corr_threshold: float = 0.995,
    bottom_confirm_steps: int = 1,
    min_overlap_ratio: float = 0.08,
    max_backtracks: int = 2,
    backtrack_ratio: float = 0.45,
    auto_crop: bool = True,
    max_dim: int | None = 1280,
    capture_fn: Callable[[], Any] | None = None,
    swipe_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Capture an immutable paginated screenshot batch with auto-bottom detection and backtrack recovery."""
    t0 = time.perf_counter()
    max_pages = max(1, int(max_pages))
    bottom_confirm_steps = max(1, int(bottom_confirm_steps))
    max_backtracks = max(0, int(max_backtracks))
    scroll_down = y2 <= y1

    if out_dir:
        out_path = Path(out_dir)
        batch_id = out_path.name or f"capture_{uuid.uuid4().hex[:6]}"
    else:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        batch_id = f"{ts}_{uuid.uuid4().hex[:6]}"
        out_path = default_capture_root() / batch_id
    out_path.mkdir(parents=True, exist_ok=True)
    out_path = out_path.resolve()

    cap_cb = capture_fn or (
        lambda: _default_capture(
            source=source, target=target, auto_crop=auto_crop, max_dim=max_dim
        )
    )
    swp_cb = swipe_fn or _default_swipe
    slp_cb = sleep_fn or time.sleep

    pages: list[dict[str, Any]] = []
    backtrack_count = 0
    stagnant_streak = 0
    bottom_reached = False
    bottom_reason = ""
    error_msg = ""

    def _save_page(
        img: Image.Image,
        *,
        is_backtrack: bool,
        overlap_ratio: float | None,
        overlap_confidence: float | None,
        mean_abs_diff: float | None,
        norm_corr: float | None,
        scroll_meta: dict[str, Any] | None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        idx = len(pages) + 1
        fname = f"page_{idx:03d}.png"
        fpath = out_path / fname
        img.save(fpath, format="PNG")
        entry: dict[str, Any] = {
            "page_index": idx,
            "filename": fname,
            "path": str(fpath),
            "width": img.width,
            "height": img.height,
            "is_backtrack": is_backtrack,
            "overlap_ratio": overlap_ratio,
            "overlap_confidence": overlap_confidence,
            "mean_abs_diff": mean_abs_diff,
            "norm_corr": norm_corr,
            "scroll": scroll_meta,
            "captured_at": _now_iso(),
        }
        if extra:
            entry.update(extra)
        pages.append(entry)
        return entry

    # Initial frame (page_001.png)
    first_img, first_err = _coerce_captured_image(cap_cb())
    if first_img is None:
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        manifest = {
            "batch_id": batch_id,
            "out_dir": str(out_path),
            "created_at": _now_iso(),
            "note": note,
            "source": source,
            "target": target,
            "parameters": {
                "max_pages": max_pages,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "duration_ms": duration_ms,
                "hold_end_ms": hold_end_ms,
                "settle_sec": settle_sec,
                "top_ignore": top_ignore,
                "bottom_ignore": bottom_ignore,
                "right_ignore": right_ignore,
                "bottom_diff_threshold": bottom_diff_threshold,
                "bottom_corr_threshold": bottom_corr_threshold,
                "bottom_confirm_steps": bottom_confirm_steps,
                "min_overlap_ratio": min_overlap_ratio,
                "max_backtracks": max_backtracks,
                "backtrack_ratio": backtrack_ratio,
            },
            "pages": [],
            "page_count": 0,
            "backtrack_count": 0,
            "bottom_reached": False,
            "bottom_reason": "initial_capture_failed",
            "error": first_err,
            "elapsed_ms": elapsed_ms,
        }
        manifest_path = out_path / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        return {
            "ok": False,
            "error": first_err or "initial_capture_failed",
            "batch_id": batch_id,
            "out_dir": str(out_path),
            "manifest_path": str(manifest_path),
            "page_count": 0,
            "pages": [],
            "backtrack_count": 0,
            "bottom_reached": False,
            "bottom_reason": "initial_capture_failed",
            "elapsed_ms": elapsed_ms,
        }

    prev_band = extract_middle_band(
        first_img,
        top_ignore=top_ignore,
        bottom_ignore=bottom_ignore,
        right_ignore=right_ignore,
    )
    _save_page(
        first_img,
        is_backtrack=False,
        overlap_ratio=None,
        overlap_confidence=None,
        mean_abs_diff=None,
        norm_corr=None,
        scroll_meta=None,
    )

    while len(pages) < max_pages:
        swp_res = _invoke_swipe(
            swp_cb, x1, y1, x2, y2, duration_ms=duration_ms, hold_end_ms=hold_end_ms
        )
        if not swp_res.get("ok", True):
            bottom_reason = "swipe_failed"
            error_msg = str(swp_res.get("error") or "swipe_failed")
            break
        if settle_sec > 0:
            slp_cb(settle_sec)

        curr_img, cap_err = _coerce_captured_image(cap_cb())
        if curr_img is None:
            bottom_reason = "capture_failed"
            error_msg = cap_err or "capture_failed"
            break

        curr_band = extract_middle_band(
            curr_img,
            top_ignore=top_ignore,
            bottom_ignore=bottom_ignore,
            right_ignore=right_ignore,
        )
        is_same, diff_val, corr_val = compare_middle_bands(
            prev_band,
            curr_band,
            diff_threshold=bottom_diff_threshold,
            corr_threshold=bottom_corr_threshold,
        )
        if is_same:
            stagnant_streak += 1
            if stagnant_streak >= bottom_confirm_steps:
                bottom_reached = True
                bottom_reason = (
                    f"middle_band_stagnant(diff={diff_val}, corr={corr_val})"
                )
                break
            continue

        stagnant_streak = 0
        overlap = estimate_middle_band_overlap(
            prev_band, curr_band, scroll_down=scroll_down
        )
        overlap_ratio = float(overlap["overlap_ratio"])
        overlap_conf = float(overlap["confidence"])

        scroll_meta = {
            "direction": "forward",
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "duration_ms": duration_ms,
            "hold_end_ms": hold_end_ms,
        }
        needs_backtrack = (
            overlap_ratio < min_overlap_ratio
            and backtrack_count < max_backtracks
            and (len(pages) + 1) < max_pages
        )
        saved_entry = _save_page(
            curr_img,
            is_backtrack=False,
            overlap_ratio=overlap_ratio,
            overlap_confidence=overlap_conf,
            mean_abs_diff=diff_val,
            norm_corr=corr_val,
            scroll_meta=scroll_meta,
            extra={"overshoot_detected": overlap_ratio < min_overlap_ratio},
        )

        if needs_backtrack:
            # One gentle opposite-direction swipe in the middle band to recover missed rows.
            mid_x = (x1 + x2) / 2.0
            mid_y = (y1 + y2) / 2.0
            span = max(0.06, abs(y1 - y2) * max(0.20, min(0.80, backtrack_ratio)))
            if scroll_down:
                by1 = max(0.15, min(0.85, mid_y - span / 2.0))
                by2 = max(0.15, min(0.85, mid_y + span / 2.0))
            else:
                by1 = max(0.15, min(0.85, mid_y + span / 2.0))
                by2 = max(0.15, min(0.85, mid_y - span / 2.0))
            back_dur = max(180, int(round(duration_ms * 0.85)))
            back_res = _invoke_swipe(
                swp_cb,
                mid_x,
                by1,
                mid_x,
                by2,
                duration_ms=back_dur,
                hold_end_ms=hold_end_ms,
            )
            if back_res.get("ok", True):
                if settle_sec > 0:
                    slp_cb(settle_sec)
                back_img, _back_err = _coerce_captured_image(cap_cb())
                if back_img is not None:
                    backtrack_count += 1
                    back_band = extract_middle_band(
                        back_img,
                        top_ignore=top_ignore,
                        bottom_ignore=bottom_ignore,
                        right_ignore=right_ignore,
                    )
                    _, back_diff, back_corr = compare_middle_bands(
                        prev_band,
                        back_band,
                        diff_threshold=bottom_diff_threshold,
                        corr_threshold=bottom_corr_threshold,
                    )
                    back_overlap = estimate_middle_band_overlap(
                        prev_band, back_band, scroll_down=scroll_down
                    )
                    _save_page(
                        back_img,
                        is_backtrack=True,
                        overlap_ratio=float(back_overlap["overlap_ratio"]),
                        overlap_confidence=float(back_overlap["confidence"]),
                        mean_abs_diff=back_diff,
                        norm_corr=back_corr,
                        scroll_meta={
                            "direction": "backtrack",
                            "x1": round(mid_x, 4),
                            "y1": round(by1, 4),
                            "x2": round(mid_x, 4),
                            "y2": round(by2, 4),
                            "duration_ms": back_dur,
                            "hold_end_ms": hold_end_ms,
                        },
                        extra={"backtrack_for_page": saved_entry["page_index"]},
                    )
                    prev_band = back_band
                    continue

        prev_band = curr_band

    if not bottom_reached and not bottom_reason:
        bottom_reason = "max_pages_reached"

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    manifest: dict[str, Any] = {
        "batch_id": batch_id,
        "out_dir": str(out_path),
        "created_at": _now_iso(),
        "note": note,
        "source": source,
        "target": target,
        "parameters": {
            "max_pages": max_pages,
            "x1": x1,
            "y1": y1,
            "x2": x2,
            "y2": y2,
            "duration_ms": duration_ms,
            "hold_end_ms": hold_end_ms,
            "settle_sec": settle_sec,
            "top_ignore": top_ignore,
            "bottom_ignore": bottom_ignore,
            "right_ignore": right_ignore,
            "bottom_diff_threshold": bottom_diff_threshold,
            "bottom_corr_threshold": bottom_corr_threshold,
            "bottom_confirm_steps": bottom_confirm_steps,
            "min_overlap_ratio": min_overlap_ratio,
            "max_backtracks": max_backtracks,
            "backtrack_ratio": backtrack_ratio,
        },
        "pages": pages,
        "page_count": len(pages),
        "backtrack_count": backtrack_count,
        "bottom_reached": bottom_reached,
        "bottom_reason": bottom_reason,
        "elapsed_ms": elapsed_ms,
    }
    if error_msg:
        manifest["error"] = error_msg

    manifest_path = out_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    result: dict[str, Any] = {
        "ok": True,
        "batch_id": batch_id,
        "out_dir": str(out_path),
        "manifest_path": str(manifest_path),
        "page_count": len(pages),
        "pages": pages,
        "backtrack_count": backtrack_count,
        "bottom_reached": bottom_reached,
        "bottom_reason": bottom_reason,
        "elapsed_ms": elapsed_ms,
    }
    if error_msg:
        result["warning"] = error_msg
    return result
