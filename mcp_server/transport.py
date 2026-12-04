"""Transport bridge for controlling XIAO ESP32S3 Plus over Serial, HTTP, or BLE."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
HOST_DIR = REPO_ROOT / "host"
for _p in (str(REPO_ROOT), str(HOST_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from host.xiao_ble_cli import XiaoBleClient, XiaoHttpClient  # noqa: E402
from host.xiao_client import XiaoClient  # noqa: E402


class XiaoTransport:
    """Thread/async-friendly RPC transport to XIAO ESP32S3 Plus."""

    def __init__(
        self,
        mode: str | None = None,
        port: str | None = None,
        http_host: str | None = None,
        http_token: str | None = None,
        ble_target: str | None = None,
    ) -> None:
        self.mode = (
            (mode or os.environ.get("XIAO_TRANSPORT", "serial")).strip().lower()
        )
        self.port = port if port is not None else (os.environ.get("XIAO_PORT") or None)
        self.http_host = (
            http_host if http_host is not None else os.environ.get("XIAO_HTTP_HOST", "")
        ).strip()
        self.http_token = (
            http_token
            if http_token is not None
            else os.environ.get("XIAO_HTTP_TOKEN", "")
        ).strip()
        self.ble_target = (
            ble_target
            if ble_target is not None
            else (os.environ.get("XIAO_BLE_TARGET") or None)
        )

    def _request_serial_or_http(
        self, cmd: str, timeout: float = 18.0, **params: Any
    ) -> dict[str, Any]:
        if self.mode == "http":
            if not self.http_host:
                return {"ok": False, "error": "XIAO_HTTP_HOST is not set for http mode"}
            return XiaoHttpClient(self.http_host, self.http_token).request(
                cmd, timeout=timeout, **params
            )

        with XiaoClient(port=self.port, timeout=timeout) as client:
            return client.request(cmd, timeout=timeout, **params)

    async def _request_ble(
        self, cmd: str, timeout: float = 18.0, **params: Any
    ) -> dict[str, Any]:
        async with XiaoBleClient(target=self.ble_target) as client:
            return await client.request(cmd, timeout=timeout, **params)

    def request(self, cmd: str, timeout: float = 18.0, **params: Any) -> dict[str, Any]:
        """Synchronous request helper across serial, HTTP, or BLE."""
        try:
            if self.mode == "ble":
                return asyncio.run(self._request_ble(cmd, timeout=timeout, **params))
            return self._request_serial_or_http(cmd, timeout=timeout, **params)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "transport": self.mode}

    async def arequest(
        self, cmd: str, timeout: float = 18.0, **params: Any
    ) -> dict[str, Any]:
        """Async request helper safe to call inside FastMCP async tool handlers."""
        try:
            if self.mode == "ble":
                return await self._request_ble(cmd, timeout=timeout, **params)
            return await asyncio.to_thread(
                self._request_serial_or_http, cmd, timeout, **params
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc), "transport": self.mode}
