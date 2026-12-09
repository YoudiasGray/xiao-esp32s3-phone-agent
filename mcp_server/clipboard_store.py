"""Thread-safe, multi-process persistent text clipboard store (10 slots)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
MAX_CLIPBOARD_SLOTS = 10
MAX_CLIPBOARD_TEXT_LEN = 20000
DEFAULT_PUSH_SLOT = 1
DEFAULT_PULL_SLOT = 2


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_clipboard_path() -> Path:
    """Resolve clipboard JSON storage path honoring env overrides."""
    env_path = os.environ.get("XIAO_CLIPBOARD_PATH", "").strip()
    if env_path:
        return Path(env_path)
    log_dir = os.environ.get("XIAO_AUDIT_LOG_DIR", "").strip()
    if log_dir:
        return Path(log_dir) / "clipboard_slots.json"
    return REPO_ROOT / "logs" / "clipboard_slots.json"


def _empty_slots() -> list[dict[str, Any]]:
    return [
        {"id": idx, "content": "", "updated_at": None}
        for idx in range(1, MAX_CLIPBOARD_SLOTS + 1)
    ]


class ClipboardStore:
    """Persistent 10-slot UTF-8 text clipboard shared across PC, iPhone Web UI, and MCP."""

    def __init__(self, clipboard_path: Path | str | None = None) -> None:
        self._lock = threading.Lock()
        self.path = Path(clipboard_path) if clipboard_path is not None else default_clipboard_path()

    @staticmethod
    def _validate_slot_id(slot_id: int) -> int:
        try:
            sid = int(slot_id)
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_slot_id") from exc
        if not (1 <= sid <= MAX_CLIPBOARD_SLOTS):
            raise ValueError("invalid_slot_id")
        return sid

    def _load_state_locked(self) -> tuple[list[dict[str, Any]], int]:
        slots = _empty_slots()
        active_push_slot = DEFAULT_PUSH_SLOT
        if not self.path.is_file():
            return slots, active_push_slot
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return slots, active_push_slot
        if isinstance(raw, dict):
            raw_active = raw.get("active_push_slot", DEFAULT_PUSH_SLOT)
            try:
                active_push_slot = self._validate_slot_id(raw_active)
            except ValueError:
                active_push_slot = DEFAULT_PUSH_SLOT
            raw_slots = raw.get("slots")
        else:
            raw_slots = raw
        if not isinstance(raw_slots, list):
            return slots, active_push_slot
        for idx, item in enumerate(raw_slots[:MAX_CLIPBOARD_SLOTS], start=1):
            if isinstance(item, str):
                slots[idx - 1] = {
                    "id": idx,
                    "content": item[:MAX_CLIPBOARD_TEXT_LEN],
                    "updated_at": None,
                }
            elif isinstance(item, dict):
                content = str(item.get("content") or "")[:MAX_CLIPBOARD_TEXT_LEN]
                updated_at = item.get("updated_at")
                slots[idx - 1] = {
                    "id": idx,
                    "content": content,
                    "updated_at": str(updated_at) if updated_at else None,
                }
        return slots, active_push_slot

    def _load_locked(self) -> list[dict[str, Any]]:
        slots, _ = self._load_state_locked()
        return slots

    def _save_locked(
        self,
        slots: list[dict[str, Any]],
        active_push_slot: int | None = None,
    ) -> None:
        if active_push_slot is None:
            _, active_push_slot = self._load_state_locked()
        else:
            active_push_slot = self._validate_slot_id(active_push_slot)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "active_push_slot": active_push_slot,
            "slots": slots,
        }
        tmp = self.path.with_name(f"{self.path.name}.tmp.{os.getpid()}.{threading.get_ident()}")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def list_slots(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(item) for item in self._load_locked()]

    def get_slot(self, slot_id: int) -> dict[str, Any]:
        sid = self._validate_slot_id(slot_id)
        with self._lock:
            slots = self._load_locked()
            return dict(slots[sid - 1])

    def get_active_push_slot_id(self) -> int:
        """Return the currently selected active push slot ID (1..10)."""
        with self._lock:
            _, active_push_slot = self._load_state_locked()
            return active_push_slot

    def set_active_push_slot(self, slot_id: int) -> dict[str, Any]:
        """Persist active_push_slot (1..10) and return the pointer plus slot snapshot."""
        sid = self._validate_slot_id(slot_id)
        with self._lock:
            slots, _ = self._load_state_locked()
            self._save_locked(slots, active_push_slot=sid)
            return {
                "active_push_slot": sid,
                "slot": dict(slots[sid - 1]),
            }

    def get_active_slot(self) -> dict[str, Any]:
        """Return active_push_slot ID and its slot data without mutating or clearing it."""
        with self._lock:
            slots, active_push_slot = self._load_state_locked()
            return {
                "active_push_slot": active_push_slot,
                "slot": dict(slots[active_push_slot - 1]),
            }

    def set_slot(self, slot_id: int, content: str) -> dict[str, Any]:
        sid = self._validate_slot_id(slot_id)
        text = str(content if content is not None else "")
        truncated = len(text) > MAX_CLIPBOARD_TEXT_LEN
        clipped = text[:MAX_CLIPBOARD_TEXT_LEN]
        with self._lock:
            slots, active_push_slot = self._load_state_locked()
            updated = {
                "id": sid,
                "content": clipped,
                "updated_at": _now_iso(),
            }
            slots[sid - 1] = updated
            self._save_locked(slots, active_push_slot=active_push_slot)
            out = dict(updated)
            out["truncated"] = truncated
            return out

    def clear_slot(self, slot_id: int) -> dict[str, Any]:
        sid = self._validate_slot_id(slot_id)
        with self._lock:
            slots, active_push_slot = self._load_state_locked()
            cleared = {
                "id": sid,
                "content": "",
                "updated_at": _now_iso(),
            }
            slots[sid - 1] = cleared
            self._save_locked(slots, active_push_slot=active_push_slot)
            return dict(cleared)

    def set_all(self, contents: list[str]) -> list[dict[str, Any]]:
        if not isinstance(contents, list):
            raise ValueError("invalid_slots_payload")
        now = _now_iso()
        with self._lock:
            _, active_push_slot = self._load_state_locked()
            slots = _empty_slots()
            for idx in range(1, MAX_CLIPBOARD_SLOTS + 1):
                raw_item = contents[idx - 1] if idx - 1 < len(contents) else ""
                if isinstance(raw_item, dict):
                    raw_item = raw_item.get("content", "")
                text = str(raw_item if raw_item is not None else "")[:MAX_CLIPBOARD_TEXT_LEN]
                slots[idx - 1] = {
                    "id": idx,
                    "content": text,
                    "updated_at": now if text else None,
                }
            self._save_locked(slots, active_push_slot=active_push_slot)
            return [dict(item) for item in slots]

    def clear_all(self) -> list[dict[str, Any]]:
        with self._lock:
            _, active_push_slot = self._load_state_locked()
            slots = _empty_slots()
            self._save_locked(slots, active_push_slot=active_push_slot)
            return [dict(item) for item in slots]
