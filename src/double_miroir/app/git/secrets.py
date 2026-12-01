"""Basic secret scan before commit / push."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


# Intentionally simple patterns — catch common accidents, not a full scanner.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
    (
        "generic_api_key",
        re.compile(r"(?i)(api[_-]?key|secret|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-]{20,}"),
    ),
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github_pat", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("slack_token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
]


@dataclass
class SecretFinding:
    rule: str
    path: str
    line: int
    excerpt: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "path": self.path,
            "line": self.line,
            "excerpt": self.excerpt,
        }


def scan_text(text: str, *, path: str = "<memory>") -> list[SecretFinding]:
    findings: list[SecretFinding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule, pattern in _PATTERNS:
            if pattern.search(line):
                excerpt = line.strip()
                if len(excerpt) > 80:
                    excerpt = excerpt[:77] + "..."
                findings.append(
                    SecretFinding(rule=rule, path=path, line=lineno, excerpt=excerpt)
                )
    return findings


def scan_files(files: dict[str, str]) -> list[SecretFinding]:
    out: list[SecretFinding] = []
    for path, content in files.items():
        out.extend(scan_text(content, path=path))
    return out
