#!/usr/bin/env python3
"""Cross-agent skill checker and installer for Antigravity, Codex CLI, and Claude Code."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import shutil
import sys

SKILL_NAME = "xiao-phone-agent"
REPO_ROOT = Path(__file__).resolve().parent.parent
CANONICAL_SKILL = REPO_ROOT / ".agents" / "skills" / SKILL_NAME / "SKILL.md"
CLAUDE_MIRROR_SKILL = REPO_ROOT / ".claude" / "skills" / SKILL_NAME / "SKILL.md"

FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n", re.DOTALL)


def _validate_skill_file(path: Path) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"Skill file missing: {path}")
    text = path.read_text(encoding="utf-8")
    m = FRONTMATTER_RE.match(text)
    if not m:
        raise ValueError(f"Invalid YAML frontmatter in {path}")
    fm = m.group(1)
    if not re.search(r"^name:\s*xiao-phone-agent\s*$", fm, re.MULTILINE):
        raise ValueError(f"Missing or mismatched 'name: {SKILL_NAME}' in {path}")
    if not re.search(r"^description:\s*\S+", fm, re.MULTILINE):
        raise ValueError(f"Missing 'description' in {path}")


def check_skills() -> int:
    """Verify canonical and Claude mirror SKILL.md exist, match byte-for-byte, and are valid."""
    _validate_skill_file(CANONICAL_SKILL)
    _validate_skill_file(CLAUDE_MIRROR_SKILL)
    if CANONICAL_SKILL.read_bytes() != CLAUDE_MIRROR_SKILL.read_bytes():
        raise ValueError(
            f"Skill copies diverged: {CANONICAL_SKILL} != {CLAUDE_MIRROR_SKILL}"
        )
    print(f"SKILL CHECK OK -> {CANONICAL_SKILL} == {CLAUDE_MIRROR_SKILL}")
    return 0


def _destinations(target: str, scope: str) -> dict[str, Path]:
    home = Path.home()
    if scope == "project":
        mapping = {
            "antigravity": REPO_ROOT / ".agents" / "skills" / SKILL_NAME / "SKILL.md",
            "codex": REPO_ROOT / ".agents" / "skills" / SKILL_NAME / "SKILL.md",
            "claude": REPO_ROOT / ".claude" / "skills" / SKILL_NAME / "SKILL.md",
        }
    else:
        mapping = {
            "antigravity": home / ".gemini" / "config" / "skills" / SKILL_NAME / "SKILL.md",
            "codex": home / ".codex" / "skills" / SKILL_NAME / "SKILL.md",
            "claude": home / ".claude" / "skills" / SKILL_NAME / "SKILL.md",
        }

    if target == "all":
        return mapping
    return {target: mapping[target]}


def install_skills(target: str, scope: str) -> int:
    check_skills()
    dests = _destinations(target, scope)
    installed_paths: set[Path] = set()
    for agent, dst in dests.items():
        if dst in installed_paths or dst.resolve() == CANONICAL_SKILL.resolve():
            print(f"[{agent}] already up to date -> {dst}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(CANONICAL_SKILL, dst)
        installed_paths.add(dst)
        print(f"[{agent}] installed -> {dst}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate or install xiao-phone-agent SKILL.md for Antigravity, Codex, and Claude."
    )
    parser.add_argument(
        "--target",
        choices=["antigravity", "codex", "claude", "all"],
        default="all",
        help="Target agent CLI/IDE (default: all)",
    )
    parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="Install into user home directory or sync inside repo (default: user)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate SKILL.md frontmatter and canonical/mirror parity without copying files.",
    )
    args = parser.parse_args(argv)
    if args.check:
        return check_skills()
    return install_skills(target=args.target, scope=args.scope)


if __name__ == "__main__":
    sys.exit(main())
