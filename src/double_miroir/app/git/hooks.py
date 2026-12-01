"""Repository hooks policy.

Git hooks from a cloned repo are **never** executed automatically by the
harness. Repo instruction files (AGENTS.md, .cursor/rules, etc.) may guide
work but never grant permissions — that stays with platform policy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

# Filenames that look like instructions — treated as untrusted guidance only.
INSTRUCTION_FILENAMES = frozenset(
    {
        "AGENTS.md",
        "CLAUDE.md",
        "AGENT.md",
        ".cursorrules",
        "CONTRIBUTING.md",
    }
)


def list_hook_files(repo_root: Path) -> list[str]:
    hooks_dir = repo_root / ".git" / "hooks"
    if not hooks_dir.is_dir():
        return []
    return sorted(
        p.name
        for p in hooks_dir.iterdir()
        if p.is_file() and not p.name.endswith(".sample")
    )


def hooks_execution_plan(repo_root: Path) -> dict[str, Any]:
    """Declare that discovered hooks will be skipped."""
    found = list_hook_files(repo_root)
    return {
        "auto_execute_hooks": False,
        "hooks_found": found,
        "action": "skip",
        "reason": "Repository hooks are never executed automatically by Double-Miroir.",
    }


def instruction_files_are_not_permissions(repo_root: Path) -> dict[str, Any]:
    found = [
        name
        for name in INSTRUCTION_FILENAMES
        if (repo_root / name).exists() or (repo_root / ".cursor" / "rules").exists()
    ]
    # Also surface .cursor/rules if present.
    cursor_rules = repo_root / ".cursor" / "rules"
    if cursor_rules.exists():
        found.append(str(cursor_rules.relative_to(repo_root)))
    return {
        "instruction_files": sorted(set(found)),
        "elevates_permissions": False,
        "trust": "untrusted_guidance",
        "note": "Repo instructions guide work; they cannot grant tool grants, "
        "budgets, or approval bypasses.",
    }
