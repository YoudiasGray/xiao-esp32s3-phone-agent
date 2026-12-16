"""Detached Windows launcher wrapper for XIAO headless AirPlay & monitor service."""

from __future__ import annotations

import argparse
import ctypes
from datetime import datetime
import json
import os
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
import threading

MAX_LOG_BYTES = 5 * 1024 * 1024


def _rotate_log_if_needed(log_path: Path) -> None:
    """Rotate runtime log once to .log.1 when it exceeds 5 MB."""
    try:
        if log_path.exists() and log_path.stat().st_size > MAX_LOG_BYTES:
            backup_path = Path(f"{log_path}.1")
            os.replace(log_path, backup_path)
    except OSError:
        pass


def _redirect_stdio(log_path: Path) -> None:
    """Redirect OS fds, Win32 standard handles, and Python stdio to log_path."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_log_if_needed(log_path)

    log_file = open(log_path, "a", encoding="utf-8", buffering=1)
    log_fd = log_file.fileno()
    os.dup2(log_fd, 1)
    os.dup2(log_fd, 2)
    if log_fd > 2:
        log_file.close()

    devnull_fd = os.open(os.devnull, os.O_RDONLY)
    try:
        os.dup2(devnull_fd, 0)
    finally:
        if devnull_fd > 2:
            os.close(devnull_fd)

    if sys.platform == "win32":
        try:
            import msvcrt
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            kernel32.SetStdHandle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
            kernel32.SetStdHandle.restype = wintypes.BOOL
            # STD_INPUT_HANDLE = -10, STD_OUTPUT_HANDLE = -11, STD_ERROR_HANDLE = -12
            kernel32.SetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF), msvcrt.get_osfhandle(0))
            kernel32.SetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF), msvcrt.get_osfhandle(1))
            kernel32.SetStdHandle(wintypes.DWORD(-12 & 0xFFFFFFFF), msvcrt.get_osfhandle(2))
        except Exception:
            pass

    sys.stdin = open(0, "r", encoding="utf-8", errors="replace", closefd=False)
    sys.stdout = open(1, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)
    sys.stderr = open(2, "w", encoding="utf-8", errors="replace", buffering=1, closefd=False)


def _load_optional_token(config_path: Path | None) -> None:
    """Populate XIAO_MONITOR_TOKEN from optional config.json if unset."""
    if os.environ.get("XIAO_MONITOR_TOKEN", "").strip():
        return
    if config_path is None or not config_path.is_file():
        return
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return
    if isinstance(data, dict):
        token = str(data.get("monitor_token") or "").strip()
        if token:
            os.environ["XIAO_MONITOR_TOKEN"] = token


def _cleanup_own_pid_file(pid_file: Path | None) -> None:
    """Remove pid_file on clean exit only if it still belongs to this process."""
    if pid_file is None or not pid_file.is_file():
        return
    try:
        data = json.loads(pid_file.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("pid") == os.getpid():
            pid_file.unlink(missing_ok=True)
    except Exception:
        pass


def _find_child_uxplay_pids(parent_pid: int) -> list[int]:
    """Return active child uxplay.exe PIDs via Win32 CreateToolhelp32Snapshot."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x00000002
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return []
    pids: list[int] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if (
                int(entry.th32ParentProcessID) == parent_pid
                and entry.szExeFile.lower() == "uxplay.exe"
            ):
                pids.append(int(entry.th32ProcessID))
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return pids


def _find_listening_tcp_port(pid: int) -> int | None:
    """Locate the IPv4 TCP listening port owned by pid via netstat."""
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        out = subprocess.check_output(
            ["netstat", "-ano", "-p", "TCP"],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
            timeout=5,
        )
    except Exception:
        return None
    pid_str = str(pid)
    for line in out.splitlines():
        parts = line.split()
        if (
            len(parts) >= 5
            and parts[0] == "TCP"
            and parts[3] == "LISTENING"
            and parts[4] == pid_str
        ):
            try:
                return int(parts[1].rsplit(":", 1)[1])
            except ValueError:
                continue
    return None


def _query_uxplay_info(port: int) -> dict | None:
    """Query UxPlay's local RTSP /info endpoint for exact deviceID and DNS-SD TXT buffers."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            sock.settimeout(3.0)
            sock.sendall(
                b"GET /info?txtAirPlay=1&txtRAOP=1 RTSP/1.0\r\n"
                b"X-Apple-Device-ID: 000000000000\r\n\r\n"
            )
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
            if b"\r\n\r\n" not in buf:
                return None
            hdr_bytes, rest = bytes(buf).split(b"\r\n\r\n", 1)
            content_len = 0
            for line in hdr_bytes.decode("ascii", "replace").splitlines():
                if line.lower().startswith("content-length:"):
                    try:
                        content_len = int(line.split(":", 1)[1].strip())
                    except ValueError:
                        content_len = 0
            body = bytearray(rest)
            while content_len > 0 and len(body) < content_len:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                body.extend(chunk)
            if content_len > 0:
                body = body[:content_len]
            info = plistlib.loads(bytes(body))
            return info if isinstance(info, dict) else None
    except Exception:
        return None


def _start_bonjour_advertiser(
    service_name: str, stop_event: threading.Event
) -> threading.Thread | None:
    """Keep AirPlay/RAOP services registered in Windows Bonjour across all active interfaces."""
    if sys.platform != "win32":
        return None
    dnssd_dll = Path(r"C:\Windows\System32\dnssd.dll")
    if not dnssd_dll.is_file():
        print("[bonjour] C:\\Windows\\System32\\dnssd.dll not found; skipping Bonjour mirror.", flush=True)
        return None

    from ctypes import wintypes

    dnssd = ctypes.WinDLL(str(dnssd_dll))
    dnssd.DNSServiceRegister.argtypes = [
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
        wintypes.WORD,
        wintypes.WORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    dnssd.DNSServiceRegister.restype = ctypes.c_int32
    dnssd.DNSServiceRefDeallocate.argtypes = [ctypes.c_void_p]
    dnssd.DNSServiceRefDeallocate.restype = None

    my_pid = os.getpid()

    def _run() -> None:
        refs: list[ctypes.c_void_p] = []
        active_key: tuple[int, int] | None = None

        def _clear_refs() -> None:
            nonlocal active_key
            for ref in refs:
                if ref.value:
                    try:
                        dnssd.DNSServiceRefDeallocate(ref)
                    except Exception:
                        pass
            refs.clear()
            active_key = None

        try:
            while not stop_event.is_set():
                child_pids = _find_child_uxplay_pids(my_pid)
                ux_pid = child_pids[0] if child_pids else None
                port = _find_listening_tcp_port(ux_pid) if ux_pid else None

                if not ux_pid or not port:
                    if active_key is not None:
                        _clear_refs()
                    stop_event.wait(1.0)
                    continue

                if active_key == (ux_pid, port):
                    stop_event.wait(1.0)
                    continue

                info = _query_uxplay_info(port)
                if not info:
                    stop_event.wait(0.8)
                    continue
                txt_airplay = info.get("txtAirPlay")
                txt_raop = info.get("txtRAOP")
                device_id = str(info.get("deviceID") or "").strip()
                if (
                    not isinstance(txt_airplay, (bytes, bytearray))
                    or not isinstance(txt_raop, (bytes, bytearray))
                    or not device_id
                ):
                    stop_event.wait(1.0)
                    continue

                _clear_refs()
                raop_name = f"{device_id.replace(':', '').upper()}@{service_name}"
                net_port = socket.htons(port)

                air_ref = ctypes.c_void_p()
                err_air = dnssd.DNSServiceRegister(
                    ctypes.byref(air_ref),
                    0,
                    0,
                    service_name.encode("utf-8"),
                    b"_airplay._tcp",
                    None,
                    None,
                    net_port,
                    len(txt_airplay),
                    bytes(txt_airplay),
                    None,
                    None,
                )
                raop_ref = ctypes.c_void_p()
                err_raop = dnssd.DNSServiceRegister(
                    ctypes.byref(raop_ref),
                    0,
                    0,
                    raop_name.encode("utf-8"),
                    b"_raop._tcp",
                    None,
                    None,
                    net_port,
                    len(txt_raop),
                    bytes(txt_raop),
                    None,
                    None,
                )
                if err_air == 0 and err_raop == 0:
                    refs.extend([air_ref, raop_ref])
                    active_key = (ux_pid, port)
                    print(
                        f"[bonjour] Registered '{service_name}' & '{raop_name}' on port {port} across all interfaces.",
                        flush=True,
                    )
                else:
                    if air_ref.value:
                        dnssd.DNSServiceRefDeallocate(air_ref)
                    if raop_ref.value:
                        dnssd.DNSServiceRefDeallocate(raop_ref)
                    print(
                        f"[bonjour] DNSServiceRegister failed (airplay={err_air}, raop={err_raop}); retrying...",
                        flush=True,
                    )
                stop_event.wait(1.0)
        finally:
            _clear_refs()

    thread = threading.Thread(target=_run, name="xiao-bonjour-mdns", daemon=True)
    thread.start()
    return thread


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Launch vision.headless_airplay as a detached global service."
    )
    parser.add_argument("--framework-dir", required=True, help="Framework root directory")
    parser.add_argument("--live-dir", required=True, help="Rolling live frame directory")
    parser.add_argument("--log-dir", required=True, help="Audit and clipboard log directory")
    parser.add_argument("--runtime-log", required=True, help="Combined runtime log file path")
    parser.add_argument("--config-path", default="", help="Optional runtime config.json path")
    parser.add_argument("--pid-file", default="", help="Optional runtime PID file path")
    parser.add_argument("--name", default="XIAO-Phone-Agent", help="AirPlay receiver name")
    parser.add_argument("--monitor-host", default="0.0.0.0", help="Monitor bind host")
    parser.add_argument("--monitor-port", type=int, default=8768, help="Monitor port")
    parser.add_argument("--fps", type=int, default=4, help="Max AirPlay capture fps")
    parser.add_argument("--quality", type=int, default=90, help="JPEG quality (10..100)")
    args = parser.parse_args(argv)

    framework_dir = Path(args.framework_dir).resolve()
    live_dir = Path(args.live_dir).resolve()
    log_dir = Path(args.log_dir).resolve()
    runtime_log = Path(args.runtime_log).resolve()
    config_path = (
        Path(args.config_path).resolve()
        if str(args.config_path).strip()
        else (runtime_log.parent / "config.json")
    )
    pid_file = Path(args.pid_file).resolve() if str(args.pid_file).strip() else None

    live_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    _redirect_stdio(runtime_log)

    os.environ["XIAO_LIVE_FRAME_DIR"] = str(live_dir)
    os.environ["XIAO_AUDIT_LOG_DIR"] = str(log_dir)
    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONUNBUFFERED"] = "1"
    # Bind UxPlay's internal mdnsd to loopback when Windows Bonjour advertiser is active
    # so UxPlay does not emit conflicting/partial-interface mDNS records.
    if sys.platform == "win32" and Path(r"C:\Windows\System32\dnssd.dll").is_file():
        os.environ.setdefault("UXPLAY_MDNS_IPV4", "127.0.0.1")
    _load_optional_token(config_path)

    now_str = datetime.now().astimezone().isoformat(timespec="seconds")
    print(
        f"\n=== [{now_str}] Starting XIAO AirPlay service "
        f"(pid={os.getpid()}, name={args.name}, monitor={args.monitor_host}:{args.monitor_port}) ===",
        flush=True,
    )
    print(
        f"[launcher] framework_dir={framework_dir} live_dir={live_dir} log_dir={log_dir}",
        flush=True,
    )

    if str(framework_dir) not in sys.path:
        sys.path.insert(0, str(framework_dir))
    os.chdir(framework_dir)

    from vision import headless_airplay

    bonjour_stop = threading.Event()
    bonjour_thread = _start_bonjour_advertiser(args.name, bonjour_stop)
    try:
        return int(
            headless_airplay.main(
                [
                    "--name",
                    args.name,
                    "--fps",
                    str(args.fps),
                    "--quality",
                    str(args.quality),
                    "--live-dir",
                    str(live_dir),
                    "--monitor-host",
                    args.monitor_host,
                    "--monitor-port",
                    str(args.monitor_port),
                ]
            )
        )
    finally:
        bonjour_stop.set()
        if bonjour_thread is not None:
            bonjour_thread.join(timeout=2.0)
        _cleanup_own_pid_file(pid_file)


if __name__ == "__main__":
    raise SystemExit(main())
