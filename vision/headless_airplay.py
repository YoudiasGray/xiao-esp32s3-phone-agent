"""Headless background AirPlay receiver using UxPlay + GStreamer rolling JPEG frames."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

from vision.screen_capture import default_live_dir, find_uxplay
from vision.monitor_server import start_monitor_thread


def find_gst_launch() -> str | None:
    """Locate gst-launch-1.0 executable on PATH or MSYS2 UCRT64."""
    for candidate in (
        shutil.which("gst-launch-1.0"),
        r"C:\msys64\ucrt64\bin\gst-launch-1.0.exe",
    ):
        if candidate and os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def build_pipeline_commands(
    name: str,
    rtp_port: int,
    fps: int,
    quality: int,
    live_dir: Path,
    max_files: int,
    uxplay_path: str,
    gst_path: str,
    decoder: str = "avdec_h264",
) -> tuple[list[str], list[str]]:
    """Build headless GStreamer JPEG-sink and UxPlay RTP-forward commands."""
    frame_pattern = f"{live_dir.resolve().as_posix()}/frame_%05d.jpg"
    gst_cmd = [
        gst_path,
        "-q",
        "udpsrc",
        f"port={rtp_port}",
        "caps=application/x-rtp,media=video,encoding-name=H264,payload=96",
        "!",
        "rtph264depay",
        "!",
        "h264parse",
        "!",
        decoder,
        "!",
        "videoconvert",
        "!",
        "videorate",
        "!",
        f"video/x-raw,framerate={max(1, fps)}/1",
        "!",
        "jpegenc",
        f"quality={max(10, min(100, quality))}",
        "!",
        "multifilesink",
        f"location={frame_pattern}",
        f"max-files={max(2, max_files)}",
    ]
    ux_cmd = [
        uxplay_path,
        "-n",
        name,
        "-as",
        "0",
        "-vrtp",
        f"config-interval=1 ! udpsink host=127.0.0.1 port={rtp_port}",
    ]
    return gst_cmd, ux_cmd


def _clean_stale_frames(live_dir: Path) -> None:
    for old in live_dir.glob("frame_*.jpg"):
        try:
            old.unlink()
        except OSError:
            pass


def _build_env(*tool_paths: str) -> dict[str, str]:
    env = os.environ.copy()
    extra_dirs = [str(Path(p).resolve().parent) for p in tool_paths if p]
    current_path = env.get("PATH", "")
    env["PATH"] = os.pathsep.join([*extra_dirs, current_path])
    return env


def run_headless_airplay(
    name: str = "XIAO-Phone-Agent",
    rtp_port: int = 5000,
    fps: int = 2,
    quality: int = 90,
    live_dir: Path | None = None,
    max_files: int = 4,
    decoder: str = "avdec_h264",
    monitor_port: int = 8765,
) -> int:
    """Run GStreamer + UxPlay headlessly until interrupted."""
    uxplay_path = find_uxplay()
    gst_path = find_gst_launch()
    if not uxplay_path:
        print(
            "ERROR: uxplay executable not found (checked PATH and C:\\msys64\\ucrt64\\bin\\uxplay.exe). "
            "See docs/screen_capture_setup.md.",
            file=sys.stderr,
        )
        return 1
    if not gst_path:
        print(
            "ERROR: gst-launch-1.0 executable not found (checked PATH and C:\\msys64\\ucrt64\\bin\\gst-launch-1.0.exe).",
            file=sys.stderr,
        )
        return 1

    target_dir = Path(live_dir) if live_dir else default_live_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    _clean_stale_frames(target_dir)

    gst_cmd, ux_cmd = build_pipeline_commands(
        name=name,
        rtp_port=rtp_port,
        fps=fps,
        quality=quality,
        live_dir=target_dir,
        max_files=max_files,
        uxplay_path=uxplay_path,
        gst_path=gst_path,
        decoder=decoder,
    )
    env = _build_env(uxplay_path, gst_path)
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    gst_proc: subprocess.Popen[bytes] | None = None
    ux_proc: subprocess.Popen[bytes] | None = None
    monitor_srv = None
    stopping = False

    def _shutdown(*_args: object) -> None:
        nonlocal stopping
        stopping = True
        for proc in (ux_proc, gst_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                except Exception:
                    pass

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(
        f"[headless-airplay] Starting zero-window AirPlay receiver '{name}' "
        f"(RTP 127.0.0.1:{rtp_port} -> {target_dir}, {fps} fps)",
        flush=True,
    )

    try:
        if monitor_port > 0:
            monitor_srv = start_monitor_thread(
                host="127.0.0.1", port=monitor_port, live_dir=target_dir
            )
            bound_port = monitor_srv.server_address[1]
            print(
                f"[headless-airplay] On-demand monitor dashboard: http://127.0.0.1:{bound_port}/ "
                "(close tab anytime for zero desktop footprint)",
                flush=True,
            )

        gst_proc = subprocess.Popen(gst_cmd, env=env, creationflags=creationflags)
        time.sleep(0.5)
        if gst_proc.poll() is not None:
            print(
                f"[headless-airplay] GStreamer exited early with code {gst_proc.returncode}",
                file=sys.stderr,
                flush=True,
            )
            return gst_proc.returncode or 1

        ux_proc = subprocess.Popen(ux_cmd, env=env, creationflags=creationflags)
        print(
            f"[headless-airplay] READY: On iPhone Control Center -> Screen Mirroring -> select '{name}'.",
            flush=True,
        )

        while not stopping:
            if ux_proc.poll() is not None:
                print(
                    f"[headless-airplay] UxPlay exited with code {ux_proc.returncode}",
                    file=sys.stderr,
                    flush=True,
                )
                return ux_proc.returncode or 1
            if gst_proc.poll() is not None:
                print(
                    f"[headless-airplay] GStreamer exited with code {gst_proc.returncode}",
                    file=sys.stderr,
                    flush=True,
                )
                return gst_proc.returncode or 1
            time.sleep(0.5)
    finally:
        if monitor_srv is not None:
            try:
                monitor_srv.shutdown()
                monitor_srv.server_close()
            except Exception:
                pass
        for proc in (ux_proc, gst_proc):
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m vision.headless_airplay",
        description="Run a zero-window headless AirPlay receiver writing rolling JPEG frames.",
    )
    parser.add_argument("--name", default="XIAO-Phone-Agent", help="AirPlay receiver name.")
    parser.add_argument("--rtp-port", type=int, default=5000, help="Local UDP RTP port.")
    parser.add_argument("--fps", type=int, default=2, help="Rolling JPEG capture rate (fps).")
    parser.add_argument("--quality", type=int, default=90, help="JPEG quality (10..100).")
    parser.add_argument(
        "--live-dir",
        default=None,
        help="Directory for rolling frames (default: vision/.live or $XIAO_LIVE_FRAME_DIR).",
    )
    parser.add_argument("--max-files", type=int, default=4, help="Max rolling frame files kept.")
    parser.add_argument(
        "--decoder",
        default="avdec_h264",
        help="GStreamer H.264 decoder element (e.g. avdec_h264 or decodebin).",
    )
    parser.add_argument(
        "--monitor-port",
        type=int,
        default=8765,
        help="Localhost Web monitor port (0 disables on-demand monitor).",
    )
    args = parser.parse_args(argv)
    return run_headless_airplay(
        name=args.name,
        rtp_port=args.rtp_port,
        fps=args.fps,
        quality=args.quality,
        live_dir=Path(args.live_dir) if args.live_dir else None,
        max_files=args.max_files,
        decoder=args.decoder,
        monitor_port=args.monitor_port,
    )


if __name__ == "__main__":
    sys.exit(main())
