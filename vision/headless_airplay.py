"""Headless background AirPlay receiver using UxPlay + GStreamer rolling JPEG frames."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time

from mcp_server.settings_store import PlatformSettingsStore
from vision.screen_capture import default_live_dir, find_uxplay
from vision.monitor_server import is_loopback_address, start_monitor_thread


def find_gst_launch() -> str | None:
    """Locate gst-launch-1.0 executable on PATH or MSYS2 UCRT64."""
    for candidate in (
        shutil.which("gst-launch-1.0"),
        r"C:\msys64\ucrt64\bin\gst-launch-1.0.exe",
    ):
        if candidate and os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return None


def build_uxplay_command(
    name: str,
    fps: int,
    quality: int,
    live_dir: Path,
    max_files: int,
    uxplay_path: str,
    decoder: str = "avdec_h264",
) -> list[str]:
    """Build single-process reconnect-safe UxPlay command writing rolling JPEG frames via -vs."""
    frame_pattern = f"{live_dir.resolve().as_posix()}/frame_%05d.jpg"
    vs_pipeline = (
        f"jpegenc quality={max(10, min(100, quality))} "
        f"! multifilesink location={frame_pattern} max-files={max(2, max_files)}"
    )
    return [
        uxplay_path,
        "-n",
        name,
        "-as",
        "0",
        "-vsync",
        "no",
        "-fps",
        str(max(1, fps)),
        "-vd",
        decoder,
        "-vs",
        vs_pipeline,
    ]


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
    """Deprecated two-process helper retained for compatibility; returns (gst_cmd, ux_cmd)."""
    del rtp_port, gst_path
    ux_cmd = build_uxplay_command(
        name=name,
        fps=fps,
        quality=quality,
        live_dir=live_dir,
        max_files=max_files,
        uxplay_path=uxplay_path,
        decoder=decoder,
    )
    return [], ux_cmd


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
    fps: int = 4,
    quality: int = 90,
    live_dir: Path | None = None,
    max_files: int = 4,
    decoder: str = "avdec_h264",
    monitor_port: int = 8765,
    monitor_host: str = "127.0.0.1",
    monitor_token: str | None = None,
    monitor_lan_enabled: bool | None = None,
) -> int:
    """Run single-process reconnect-safe UxPlay (-vs) headlessly until interrupted."""
    del rtp_port  # Kept in signature for CLI/API compatibility; no UDP relay needed.
    uxplay_path = find_uxplay()
    if not uxplay_path:
        print(
            "ERROR: uxplay executable not found (checked PATH and C:\\msys64\\ucrt64\\bin\\uxplay.exe). "
            "See docs/screen_capture_setup.md.",
            file=sys.stderr,
        )
        return 1

    target_dir = Path(live_dir) if live_dir else default_live_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    _clean_stale_frames(target_dir)

    ux_cmd = build_uxplay_command(
        name=name,
        fps=fps,
        quality=quality,
        live_dir=target_dir,
        max_files=max_files,
        uxplay_path=uxplay_path,
        decoder=decoder,
    )
    gst_path = find_gst_launch()
    env = _build_env(uxplay_path, gst_path or "")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0

    ux_proc: subprocess.Popen[bytes] | None = None
    monitor_srv = None
    stopping = False
    sup_lock = threading.Lock()
    restart_timestamps: list[float] = []
    supervisor_state: dict[str, object] = {
        "status": "starting",
        "pid": None,
        "restart_count": 0,
        "recent_restarts": 0,
        "last_exit_code": None,
        "last_restart_at": None,
    }

    def _snapshot_sup() -> dict[str, object]:
        with sup_lock:
            now = time.time()
            recent = [t for t in restart_timestamps if now - t <= 300.0]
            supervisor_state["recent_restarts"] = len(recent)
            return dict(supervisor_state)

    def _shutdown(*_args: object) -> None:
        nonlocal stopping
        stopping = True
        with sup_lock:
            supervisor_state["status"] = "stopped"
        if ux_proc is not None and ux_proc.poll() is None:
            try:
                ux_proc.terminate()
            except Exception:
                pass

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    print(
        f"[headless-airplay] Starting zero-window reconnect-safe AirPlay receiver '{name}' "
        f"(-vs native pipeline -> {target_dir}, {fps} fps)",
        flush=True,
    )

    try:
        if monitor_port > 0:
            resolved_token = (
                monitor_token
                if monitor_token is not None
                else os.environ.get("XIAO_MONITOR_TOKEN", "")
            ).strip()
            should_report = (not is_loopback_address(monitor_host)) or bool(
                os.environ.get("XIAO_MONITOR_PUBLIC_URL", "").strip()
            )
            monitor_srv = start_monitor_thread(
                host=monitor_host,
                port=monitor_port,
                live_dir=target_dir,
                token=resolved_token,
                lan_enabled=monitor_lan_enabled,
                health_provider=_snapshot_sup,
                auto_report_anchor=should_report,
                auto_sync_device=True,
            )
            bound_port = monitor_srv.server_address[1]
            print(
                f"[headless-airplay] On-demand monitor dashboard: http://127.0.0.1:{bound_port}/ "
                "(close tab anytime for zero desktop footprint)",
                flush=True,
            )
            if not is_loopback_address(monitor_host):
                token_note = "LAN token enabled" if resolved_token else "no token"
                lan_note = "disabled until enabled locally" if monitor_lan_enabled is False else "enabled"
                print(
                    f"[headless-airplay] LAN monitor listening on http://{monitor_host}:{bound_port}/ ({token_note}, {lan_note})",
                    flush=True,
                )

        def _spawn_uxplay() -> subprocess.Popen[bytes]:
            proc = subprocess.Popen(ux_cmd, env=env, creationflags=creationflags)
            with sup_lock:
                supervisor_state["pid"] = proc.pid
                supervisor_state["status"] = "running"
            return proc

        ux_proc = _spawn_uxplay()
        time.sleep(0.5)
        if ux_proc.poll() is not None:
            with sup_lock:
                supervisor_state["last_exit_code"] = ux_proc.returncode
                supervisor_state["status"] = "failed"
            print(
                f"[headless-airplay] UxPlay exited early with code {ux_proc.returncode}",
                file=sys.stderr,
                flush=True,
            )
            if monitor_srv is None:
                return ux_proc.returncode or 1
        else:
            print(
                f"[headless-airplay] READY: On iPhone Control Center -> Screen Mirroring -> select '{name}'.",
                flush=True,
            )

        settings_store = PlatformSettingsStore()
        while not stopping:
            if ux_proc is not None and ux_proc.poll() is not None:
                code = ux_proc.returncode
                with sup_lock:
                    supervisor_state["last_exit_code"] = code
                rec_cfg = settings_store.get().get("recovery", {})
                auto_restart = bool(rec_cfg.get("uxplay_auto_restart", True))
                max_restarts = int(rec_cfg.get("uxplay_max_restarts", 5))
                now = time.time()
                with sup_lock:
                    restart_timestamps[:] = [t for t in restart_timestamps if now - t <= 300.0]
                    recent_cnt = len(restart_timestamps)

                if auto_restart and recent_cnt < max_restarts:
                    backoff = min(15.0, float(2 ** min(4, recent_cnt)))
                    with sup_lock:
                        supervisor_state["status"] = "restarting"
                    print(
                        f"[headless-airplay] UxPlay exited ({code}); auto-restarting in {backoff:.0f}s "
                        f"({recent_cnt + 1}/{max_restarts} in 5m)...",
                        file=sys.stderr,
                        flush=True,
                    )
                    wait_end = time.monotonic() + backoff
                    while not stopping and time.monotonic() < wait_end:
                        time.sleep(0.25)
                    if stopping:
                        break
                    _clean_stale_frames(target_dir)
                    ux_proc = _spawn_uxplay()
                    with sup_lock:
                        restart_timestamps.append(time.time())
                        supervisor_state["restart_count"] = int(supervisor_state["restart_count"]) + 1
                        supervisor_state["last_restart_at"] = time.time()
                    print(
                        f"[headless-airplay] UxPlay respawned (pid={ux_proc.pid}).",
                        flush=True,
                    )
                else:
                    with sup_lock:
                        supervisor_state["status"] = "failed"
                    ux_proc = None
                    print(
                        f"[headless-airplay] UxPlay stopped (code={code}); auto-restart disabled or limit reached.",
                        file=sys.stderr,
                        flush=True,
                    )
                    if monitor_srv is None:
                        return code or 1
            time.sleep(0.5)
    finally:
        if monitor_srv is not None:
            try:
                monitor_srv.shutdown()
                monitor_srv.server_close()
            except Exception:
                pass
        if ux_proc is not None and ux_proc.poll() is None:
            try:
                ux_proc.terminate()
                ux_proc.wait(timeout=3)
            except Exception:
                try:
                    ux_proc.kill()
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
    parser.add_argument("--fps", type=int, default=4, help="Max AirPlay streaming / JPEG capture rate (fps).")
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
        "--monitor-host",
        default="127.0.0.1",
        help="Monitor bind address (use 0.0.0.0 to allow LAN viewing).",
    )
    parser.add_argument(
        "--monitor-port",
        type=int,
        default=8765,
        help="Web monitor port (0 disables on-demand monitor).",
    )
    parser.add_argument(
        "--monitor-token",
        default=None,
        help="Optional LAN access token for the monitor (localhost still bypasses auth; defaults to $XIAO_MONITOR_TOKEN).",
    )
    parser.add_argument(
        "--lan-disabled",
        action="store_true",
        help="Bind --monitor-host with LAN access initially disabled until toggled on from localhost.",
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
        monitor_host=args.monitor_host,
        monitor_token=args.monitor_token,
        monitor_lan_enabled=False if args.lan_disabled else None,
    )


if __name__ == "__main__":
    sys.exit(main())
