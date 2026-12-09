"""Verify wheel resources against Git and smoke a non-editable install outside the repo."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import venv
import zipfile


ROOT = Path(__file__).resolve().parents[1]
MAPPINGS = {
    "db/migrations/": "double_miroir/_resources/db/migrations/",
    "sandbox/images/": "double_miroir/_resources/sandbox/images/",
    "evals/": "double_miroir/_resources/evals/",
    "src/double_miroir/adapters/http/static/": "double_miroir/adapters/http/static/",
}


def verify(wheel):
    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    counts = {}
    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        for source, dest in MAPPINGS.items():
            items = [name for name in tracked if name.startswith(source)]
            if not items:
                raise RuntimeError("Empty tracked resource family: " + source)
            for name in items:
                target = dest + name.removeprefix(source)
                if target not in names or archive.read(target) != (ROOT / name).read_bytes():
                    raise RuntimeError("Missing or altered wheel resource: " + name)
            counts[source] = len(items)
    return counts


def smoke(wheel):
    prefixes = ("DM_", "PYTHON", "PG", "OPENAI", "ANTHROPIC", "GOOGLE_", "GEMINI",
                "MISTRAL", "OLLAMA", "GROQ", "DEEPSEEK", "NOTION_", "COHERE", "AZURE_OPENAI")
    env = {k: v for k, v in os.environ.items()
           if k.upper() != "DATABASE_URL" and not k.upper().startswith(prefixes)}
    with tempfile.TemporaryDirectory(prefix="dm-wheel-") as work:
        root = Path(work)
        cwd = root / "outside repo"
        cwd.mkdir()
        (cwd / "db" / "migrations").mkdir(parents=True)
        (cwd / "db" / "migrations" / "001_init.sql").write_text("WRONG")
        env.update(DM_RESEARCH_OFFLINE="1", DM_DATA_ROOT=str(root / "data"), DM_EXEC_DEMO="0")
        venv.EnvBuilder(with_pip=True).create(root / "venv")
        python = root / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        def run(*args):
            subprocess.run([str(python), "-I", *map(str, args)], cwd=cwd, env=env, check=True)
        run("-m", "pip", "install", wheel)
        run("-m", "pip", "check")
        run("-c", """
from double_miroir.adapters.persistence.postgres import MIGRATIONS_DIR
from double_miroir.adapters.persistence.migration_catalog import load_migrations
from double_miroir.sandboxd.recipes import RecipeCatalog
from double_miroir._resources.evals.harness import load_cases
from double_miroir.adapters.http import create_app
from starlette.testclient import TestClient
assert '_resources' in MIGRATIONS_DIR.parts
assert load_migrations(MIGRATIONS_DIR)
assert RecipeCatalog().get('python-basic')
assert load_cases()
with TestClient(create_app()) as client:
    assert client.get('/').status_code == 200
    assert client.get('/assets/app.js').status_code == 200
    assert client.get('/assets/app.css').status_code == 200
print('PASS installed resources and HTTP UI outside checkout')
""")
        run("-m", "double_miroir.cli", "evals", "list")
        # Exercise installed campaign resources in isolated mode outside the repo.
        report = root / "campaign-fixture.jsonl"
        run("-m", "double_miroir.cli", "evals", "campaign", "--plan", "--repeats", "1")
        run("-m", "double_miroir.cli", "evals", "campaign", "--repeats", "1",
            "--output-limit", "1024", "--report", report)
        run("-m", "double_miroir.cli", "evals", "report", report)
        rows = [json.loads(line) for line in report.read_text(encoding="utf-8").splitlines()]
        summary = rows[-1]
        assert summary["event"] == "summary" and summary["complete"] and summary["structural_ok"]
        assert summary["groups"]["fixture/paired/raw__plain"]["eligible_pairs"] == 8
        assert summary["groups"]["fixture/cognition/plain__cognitive"]["mechanism_activation"]["cognitive"] == 1
        assert summary["groups"]["fixture/research/plain__research"]["mechanism_activation"]["research"] == 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--wheel", type=Path, required=True)
    args = parser.parse_args()
    wheel = args.wheel.resolve(strict=True)
    counts = verify(wheel)
    smoke(wheel)
    with wheel.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    print(json.dumps({"status": "pass", "wheel": wheel.name, "sha256": digest,
                      "resources": counts, "installed_outside_checkout": True}))


if __name__ == "__main__":
    main()
