"""Read the trusted migration catalog and compare it with a database ledger."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re


@dataclass(frozen=True)
class Migration:
    filename: str
    sql: str
    sha256: str


def load_migrations(directory: Path) -> list[Migration]:
    paths = sorted(directory.glob("*.sql"))
    if not paths:
        raise RuntimeError("No SQL migrations found; installation incomplete")
    result = []
    numbers = set()
    for path in paths:
        match = re.fullmatch(r"(\d{3})_[a-zA-Z0-9_]+\.sql", path.name)
        if not match or match[1] in numbers or path.is_symlink() or not path.is_file():
            raise RuntimeError("Invalid migration catalog: " + path.name)
        if int(match[1]) != len(result) + 1:
            raise RuntimeError("Missing or out-of-order migration before " + path.name)
        numbers.add(match[1])
        # Normalize line endings for equivalent Windows and Linux source builds.
        sql = path.read_text(encoding="utf-8")
        if not sql.strip():
            raise RuntimeError("Empty migration: " + path.name)
        result.append(Migration(path.name, sql, sha256(sql.encode("utf-8")).hexdigest()))
    if result[0].filename != "001_init.sql":
        raise RuntimeError("Missing initial migration")
    return result


def compare_migrations(catalog: list[Migration], rows) -> dict:
    expected = {m.filename: m.sha256 for m in catalog}
    applied = dict(rows)
    missing = [name for name in expected if name not in applied]
    unknown = sorted(set(applied) - set(expected))
    drift = sorted(name for name, digest in applied.items()
                   if name in expected and digest is not None and digest != expected[name])
    legacy = sorted(name for name, digest in applied.items() if name in expected and digest is None)
    # A missing historical migration before an already applied migration is
    # not a normal upgrade. Never blindly fill the gap.
    known = [name for name in expected if name in applied]
    nonprefix = known != list(expected)[:len(known)]
    return dict(missing=missing, unknown=unknown, drift=drift, legacy_unverified=legacy,
                nonprefix=nonprefix)


def require_compatible(report: dict, *, current: bool = False) -> None:
    if (report["unknown"] or report["drift"] or report["nonprefix"]
            or (current and report["missing"])):
        raise RuntimeError("Incompatible migration ledger; no automatic downgrade or history repair")
