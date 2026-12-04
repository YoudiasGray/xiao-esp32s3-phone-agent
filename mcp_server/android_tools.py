"""Android ADB inspection and app launch helpers for MCP tools."""

from __future__ import annotations

import re
import subprocess
from typing import Any

from vision.screen_capture import find_adb, list_android_devices

PACKAGE_RE = re.compile(r"^[a-zA-Z0-9_]+(\.[a-zA-Z0-9_]+)+$")
FOCUS_RE = re.compile(
    r"(?:mCurrentFocus|mFocusedApp|mResumedActivity).*?([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/([a-zA-Z0-9_.$]+)"
)


def _resolve_adb_and_serial(serial: str = "") -> tuple[str | None, str | None, dict[str, Any] | None]:
    adb = find_adb()
    if not adb:
        return None, None, {
            "ok": False,
            "error": "adb_not_found",
            "hint": "未找到 adb 可执行文件，请安装 Android platform-tools 或设置 ANDROID_HOME。",
        }

    devices = list_android_devices()
    online = [d for d in devices if d.get("state") == "device"]
    if serial:
        if not any(d.get("serial") == serial for d in online):
            return adb, None, {
                "ok": False,
                "error": f"android_device_not_ready: {serial}",
                "devices": devices,
            }
        return adb, serial, None

    if not online:
        return adb, None, {
            "ok": False,
            "error": "no_online_android_device",
            "devices": devices,
            "hint": "未检测到在线 Android ADB 设备，请检查 USB 调试授权或无线调试连接。",
        }
    return adb, online[0]["serial"], None


def list_installed_apps(
    serial: str = "", third_party_only: bool = True, keyword: str = ""
) -> dict[str, Any]:
    """List installed Android app package names via ADB."""
    adb, target_serial, err = _resolve_adb_and_serial(serial)
    if err or not adb or not target_serial:
        return err or {"ok": False, "error": "adb_resolution_failed"}

    cmd = [adb, "-s", target_serial, "shell", "pm", "list", "packages"]
    if third_party_only:
        cmd.append("-3")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    if proc.returncode != 0:
        return {
            "ok": False,
            "error": proc.stderr.strip() or f"adb exited with {proc.returncode}",
        }

    kw = (keyword or "").strip().lower()
    packages: list[str] = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("package:"):
            pkg = line[len("package:") :].strip()
            if pkg and (not kw or kw in pkg.lower()):
                packages.append(pkg)
    packages.sort()
    return {
        "ok": True,
        "serial": target_serial,
        "third_party_only": third_party_only,
        "keyword": keyword,
        "count": len(packages),
        "packages": packages,
    }


def get_foreground_app(serial: str = "") -> dict[str, Any]:
    """Inspect current foreground Android package and activity via ADB."""
    adb, target_serial, err = _resolve_adb_and_serial(serial)
    if err or not adb or not target_serial:
        return err or {"ok": False, "error": "adb_resolution_failed"}

    for subcmd in ("window", "activity"):
        arg = "window" if subcmd == "window" else "activity"
        extra = ["windows"] if arg == "window" else ["activities"]
        try:
            proc = subprocess.run(
                [adb, "-s", target_serial, "shell", "dumpsys", arg, *extra],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
            )
        except Exception:
            continue
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            if "mCurrentFocus" in line or "mResumedActivity" in line:
                m = FOCUS_RE.search(line)
                if m:
                    return {
                        "ok": True,
                        "serial": target_serial,
                        "package": m.group(1),
                        "activity": m.group(2),
                        "raw": line.strip(),
                    }

    return {
        "ok": False,
        "serial": target_serial,
        "error": "foreground_app_not_detected",
    }


def launch_app(package: str, serial: str = "") -> dict[str, Any]:
    """Launch an Android app by exact package name via ADB monkey."""
    pkg = (package or "").strip()
    if not PACKAGE_RE.match(pkg):
        return {"ok": False, "error": f"invalid_package_name: {pkg}"}

    adb, target_serial, err = _resolve_adb_and_serial(serial)
    if err or not adb or not target_serial:
        return err or {"ok": False, "error": "adb_resolution_failed"}

    try:
        proc = subprocess.run(
            [
                adb,
                "-s",
                target_serial,
                "shell",
                "monkey",
                "-p",
                pkg,
                "-c",
                "android.intent.category.LAUNCHER",
                "1",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
    except Exception as exc:
        return {"ok": False, "error": str(exc)}

    if proc.returncode != 0 or "No activities found to run" in proc.stdout:
        return {
            "ok": False,
            "serial": target_serial,
            "package": pkg,
            "error": proc.stderr.strip() or proc.stdout.strip() or "launch_failed",
        }
    return {
        "ok": True,
        "serial": target_serial,
        "package": pkg,
        "output": proc.stdout.strip(),
    }
