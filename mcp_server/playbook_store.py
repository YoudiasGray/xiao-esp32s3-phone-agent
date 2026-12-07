"""YAML-backed self-improving playbook store for phone automation."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any, Sequence

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BUILTIN_DIR = REPO_ROOT / "playbooks" / "builtin"
DEFAULT_LOCAL_DIR = REPO_ROOT / "playbooks" / "local"

VALID_PLATFORMS = {"ios", "android", "any"}
VALID_EXECUTION_MODES = {"adb_command", "hid_ui_steps", "shortcut_hotkey", "hybrid"}

GUIDANCE_HINT = (
    "未检索到已沉淀的操作方案。如果当前工具和屏幕信息无法确定安全、完整的执行步骤，"
    "请明确向用户反馈缺失的步骤并询问操作方式；待用户告知或执行验证成功后，"
    "调用 playbook_learn 将经验沉淀到本地知识库。"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _slugify(title: str) -> str:
    ascii_only = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if ascii_only:
        return ascii_only[:64]
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:10]
    return f"learned-{digest}"


def _tokenize(text: str) -> tuple[set[str], set[str]]:
    """Extract lowercase ASCII tokens and CJK character bigrams."""
    norm = (text or "").strip().lower()
    ascii_tokens = set(re.findall(r"[a-z0-9_]+", norm))
    cjk_tokens: set[str] = set()
    for run in re.findall(r"[\u4e00-\u9fff]+", norm):
        if len(run) == 1:
            cjk_tokens.add(run)
        else:
            for i in range(len(run) - 1):
                cjk_tokens.add(run[i : i + 2])
    return ascii_tokens, cjk_tokens


def _dedup_str_list(items: list[str] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items or []:
        s = str(item).strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


class PlaybookStore:
    """Manage built-in, mounted external plugin, and locally learned playbooks."""

    def __init__(
        self,
        builtin_dir: Path | str | None = None,
        local_dir: Path | str | None = None,
        plugin_dirs: Sequence[Path | str] | None = None,
    ) -> None:
        self.builtin_dir = Path(builtin_dir) if builtin_dir else DEFAULT_BUILTIN_DIR
        env_local = os.environ.get("XIAO_PLAYBOOKS_LOCAL_DIR", "").strip()
        if local_dir is not None:
            self.local_dir = Path(local_dir)
        elif env_local:
            self.local_dir = Path(env_local)
        else:
            self.local_dir = DEFAULT_LOCAL_DIR

        if plugin_dirs is not None:
            self.plugin_dirs = [Path(p) for p in plugin_dirs if str(p).strip()]
        else:
            env_plugins = os.environ.get("XIAO_PLAYBOOK_DIRS", "")
            self.plugin_dirs = [
                Path(p.strip()) for p in env_plugins.split(os.pathsep) if p.strip()
            ]

        # In-memory runtime outcome stats for read-only plugin playbooks so external
        # plugin files are never mutated and plugin scope is never shadowed in local_dir.
        self._plugin_runtime_stats: dict[str, dict[str, Any]] = {}

    def _load_playbook_dir(
        self, directory: Path, scope: str
    ) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        if not directory.is_dir():
            return result
        for path in sorted(directory.iterdir()):
            suffix = path.suffix.lower()
            if suffix not in {".yaml", ".yml", ".json"} or not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
                raw = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
            except Exception:
                continue
            if not isinstance(raw, dict):
                continue
            pb_id = str(raw.get("id") or path.stem).strip()
            if not pb_id:
                continue
            pb = self._normalize_playbook(raw, pb_id=pb_id, scope=scope)
            result[pb_id] = pb
        return result

    def _normalize_playbook(
        self, raw: dict[str, Any], pb_id: str, scope: str
    ) -> dict[str, Any]:
        platform = str(raw.get("platform") or "any").strip().lower()
        if platform not in VALID_PLATFORMS:
            platform = "any"
        mode = str(raw.get("execution_mode") or "hid_ui_steps").strip().lower()
        if mode not in VALID_EXECUTION_MODES:
            mode = "hybrid"
        success_count = int(raw.get("success_count") or 0)
        fail_count = int(raw.get("fail_count") or 0)
        confidence = str(raw.get("confidence") or "").strip().lower()
        if confidence not in {"high", "medium", "low"}:
            confidence = self._compute_confidence(success_count, fail_count)

        pb: dict[str, Any] = {
            "id": pb_id,
            "title": str(raw.get("title") or pb_id).strip(),
            "platform": platform,
            "execution_mode": mode,
            "summary": str(raw.get("summary") or "").strip(),
            "triggers": _dedup_str_list(raw.get("triggers") or []),
            "preconditions": _dedup_str_list(raw.get("preconditions") or []),
            "steps": list(raw.get("steps") or []),
            "pitfalls": _dedup_str_list(raw.get("pitfalls") or []),
            "source": str(raw.get("source") or scope).strip(),
            "scope": scope,
            "confidence": confidence,
            "success_count": success_count,
            "fail_count": fail_count,
            "last_used_at": str(raw.get("last_used_at") or ""),
            "updated_at": str(raw.get("updated_at") or ""),
        }
        if raw.get("last_outcome_note"):
            pb["last_outcome_note"] = str(raw["last_outcome_note"])
        return pb

    @staticmethod
    def _compute_confidence(success_count: int, fail_count: int) -> str:
        if success_count >= 2 and fail_count == 0:
            return "high"
        if fail_count > success_count:
            return "low"
        return "medium"

    def _load_merged(self) -> dict[str, dict[str, Any]]:
        merged = self._load_playbook_dir(self.builtin_dir, scope="builtin")
        for pdir in self.plugin_dirs:
            plugins = self._load_playbook_dir(pdir, scope="plugin")
            for pb_id, pb in plugins.items():
                if pb_id in self._plugin_runtime_stats:
                    pb.update(self._plugin_runtime_stats[pb_id])
                merged[pb_id] = pb
        local = self._load_playbook_dir(self.local_dir, scope="local")
        merged.update(local)
        return merged

    def _save_local(self, playbook: dict[str, Any]) -> Path:
        self.local_dir.mkdir(parents=True, exist_ok=True)
        to_write = dict(playbook)
        to_write.pop("scope", None)
        path = self.local_dir / f"{playbook['id']}.yaml"
        path.write_text(
            yaml.safe_dump(to_write, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        return path

    def list_playbooks(
        self, platform: str = "any", scope: str = "all"
    ) -> list[dict[str, Any]]:
        plat = (platform or "any").strip().lower()
        sc = (scope or "all").strip().lower()
        merged = self._load_merged()
        items: list[dict[str, Any]] = []
        for pb in merged.values():
            if plat in {"ios", "android"} and pb["platform"] not in {plat, "any"}:
                continue
            if sc in {"builtin", "local", "plugin"} and pb["scope"] != sc:
                continue
            items.append(pb)
        scope_rank = {"local": 0, "plugin": 1, "builtin": 2}
        items.sort(key=lambda x: (scope_rank.get(x["scope"], 3), x["id"]))
        return items

    def get_playbook(self, playbook_id: str) -> dict[str, Any] | None:
        merged = self._load_merged()
        return merged.get((playbook_id or "").strip())

    def search_playbooks(
        self, query: str, platform: str = "any", limit: int = 5
    ) -> dict[str, Any]:
        q_norm = (query or "").strip().lower()
        plat = (platform or "any").strip().lower()
        q_ascii, q_cjk = _tokenize(q_norm)
        merged = self._load_merged()
        scored: list[tuple[float, dict[str, Any]]] = []

        for pb in merged.values():
            pb_plat = pb["platform"]
            if plat in {"ios", "android"} and pb_plat not in {plat, "any"}:
                continue

            corpus_parts = [pb["id"], pb["title"], pb["summary"], *pb["triggers"]]
            corpus_text = " ".join(p for p in corpus_parts if p)
            pb_ascii, pb_cjk = _tokenize(corpus_text)

            score = 0.0
            has_substring = False
            # Exact substring match with trigger or title
            for cand in [pb["title"], *pb["triggers"]]:
                c_norm = (cand or "").strip().lower()
                if not c_norm or not q_norm:
                    continue
                if c_norm in q_norm or q_norm in c_norm:
                    score += 6.0
                    has_substring = True
                    break

            shared_ascii = q_ascii & pb_ascii
            shared_cjk = q_cjk & pb_cjk
            if not has_substring and not shared_ascii and len(shared_cjk) < 2:
                continue

            score += 2.0 * len(shared_ascii)
            score += 1.5 * len(shared_cjk)

            if score <= 0.0:
                continue

            if plat in {"ios", "android"} and pb_plat == plat:
                score *= 1.2

            if score >= 1.5:
                rel = max(-3, min(5, int(pb["success_count"]) - int(pb["fail_count"])))
                score += 0.2 * rel

            if score >= 1.5:
                item = dict(pb)
                item["score"] = round(score, 2)
                scored.append((score, item))

        scored.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
        hits = [pair[1] for pair in scored[: max(1, int(limit or 5))]]

        if not hits:
            return {
                "ok": True,
                "matched": False,
                "match_level": "none",
                "query": query,
                "platform": plat,
                "results": [],
                "guidance_hint": GUIDANCE_HINT,
            }

        top_score = hits[0]["score"]
        match_level = "strong" if top_score >= 4.0 else "partial"
        resp: dict[str, Any] = {
            "ok": True,
            "matched": True,
            "match_level": match_level,
            "query": query,
            "platform": plat,
            "results": hits,
        }
        if match_level == "partial":
            resp["guidance_hint"] = (
                "仅检索到部分相关 Playbook，请结合当前屏幕确认是否适用；"
                "若仍缺少关键步骤，请先向用户确认再执行。"
            )
        return resp

    def learn_playbook(
        self,
        title: str,
        platform: str,
        steps: list[dict[str, Any]],
        triggers: list[str],
        summary: str = "",
        playbook_id: str = "",
        execution_mode: str = "hid_ui_steps",
        preconditions: list[str] | None = None,
        pitfalls: list[str] | None = None,
        source: str = "user_taught",
    ) -> dict[str, Any]:
        plat = (platform or "").strip().lower()
        if plat not in VALID_PLATFORMS:
            return {"ok": False, "error": f"invalid_platform: {platform}"}
        if not isinstance(steps, list) or not steps:
            return {"ok": False, "error": "steps must be a non-empty list"}
        clean_title = (title or "").strip()
        if not clean_title:
            return {"ok": False, "error": "title_required"}

        pb_id = (playbook_id or "").strip() or _slugify(clean_title)
        pb_id = _slugify(pb_id)
        mode = (execution_mode or "hid_ui_steps").strip().lower()
        if mode not in VALID_EXECUTION_MODES:
            mode = "hybrid"

        existing = self._load_merged().get(pb_id)
        now = _now_iso()

        if existing:
            merged_triggers = _dedup_str_list([*existing["triggers"], *triggers])
            merged_pre = _dedup_str_list(
                [*existing["preconditions"], *(preconditions or [])]
            )
            merged_pitfalls = _dedup_str_list(
                [*existing["pitfalls"], *(pitfalls or [])]
            )
            success_count = int(existing["success_count"])
            fail_count = int(existing["fail_count"])
            last_used_at = existing["last_used_at"]
            created = False
        else:
            merged_triggers = _dedup_str_list([clean_title, *triggers])
            merged_pre = _dedup_str_list(preconditions)
            merged_pitfalls = _dedup_str_list(pitfalls)
            success_count = 0
            fail_count = 0
            last_used_at = ""
            created = True

        playbook = {
            "id": pb_id,
            "title": clean_title,
            "platform": plat,
            "execution_mode": mode,
            "summary": (summary or existing["summary"] if existing and not summary else summary).strip(),
            "triggers": merged_triggers,
            "preconditions": merged_pre,
            "steps": list(steps),
            "pitfalls": merged_pitfalls,
            "source": (source or "user_taught").strip(),
            "confidence": self._compute_confidence(success_count, fail_count),
            "success_count": success_count,
            "fail_count": fail_count,
            "last_used_at": last_used_at,
            "updated_at": now,
        }
        path = self._save_local(playbook)
        saved = dict(playbook)
        saved["scope"] = "local"
        return {"ok": True, "created": created, "path": str(path), "playbook": saved}

    def record_outcome(
        self,
        playbook_id: str,
        success: bool,
        note: str = "",
        new_pitfall: str = "",
    ) -> dict[str, Any]:
        pb_id = (playbook_id or "").strip()
        existing = self._load_merged().get(pb_id)
        if not existing:
            return {"ok": False, "error": f"playbook_not_found: {pb_id}"}

        pb = dict(existing)
        if success:
            pb["success_count"] = int(pb["success_count"]) + 1
        else:
            pb["fail_count"] = int(pb["fail_count"]) + 1

        if new_pitfall and new_pitfall.strip():
            pb["pitfalls"] = _dedup_str_list([*pb["pitfalls"], new_pitfall.strip()])
        if note and note.strip():
            pb["last_outcome_note"] = note.strip()

        now = _now_iso()
        pb["last_used_at"] = now
        pb["updated_at"] = now
        pb["confidence"] = self._compute_confidence(
            int(pb["success_count"]), int(pb["fail_count"])
        )

        if existing.get("scope") == "plugin":
            overlay: dict[str, Any] = {
                "success_count": pb["success_count"],
                "fail_count": pb["fail_count"],
                "pitfalls": list(pb["pitfalls"]),
                "last_used_at": pb["last_used_at"],
                "updated_at": pb["updated_at"],
                "confidence": pb["confidence"],
            }
            if "last_outcome_note" in pb:
                overlay["last_outcome_note"] = pb["last_outcome_note"]
            self._plugin_runtime_stats[pb_id] = overlay
            pb["scope"] = "plugin"
            return {
                "ok": True,
                "read_only_plugin": True,
                "persisted": False,
                "playbook": pb,
            }

        path = self._save_local(pb)
        pb["scope"] = "local"
        return {"ok": True, "path": str(path), "playbook": pb}

    def delete_playbook(self, playbook_id: str) -> dict[str, Any]:
        pb_id = (playbook_id or "").strip()
        for ext in (".yaml", ".yml", ".json"):
            local_path = self.local_dir / f"{pb_id}{ext}"
            if local_path.is_file():
                local_path.unlink()
                return {"ok": True, "deleted_id": pb_id, "scope": "local"}
        builtin = self._load_playbook_dir(self.builtin_dir, scope="builtin")
        if pb_id in builtin:
            return {"ok": False, "error": "cannot_delete_builtin", "id": pb_id}
        for pdir in self.plugin_dirs:
            if pb_id in self._load_playbook_dir(pdir, scope="plugin"):
                return {"ok": False, "error": "cannot_delete_plugin", "id": pb_id}
        return {"ok": False, "error": f"playbook_not_found: {pb_id}"}
