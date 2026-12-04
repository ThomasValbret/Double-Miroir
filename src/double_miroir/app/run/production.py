"""Host-owned production contracts and immutable file witnesses."""
from __future__ import annotations

import hashlib
import json
import re
import stat
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from double_miroir.app.exec.workspace import RunWorkspace
from double_miroir.domain.errors import DomainError, PolicyDeniedError
from double_miroir.sandboxd.executor import SandboxExecutor
from double_miroir.sandboxd.isolation import generated_code_execution_status
from double_miroir.sandboxd.limits import ResourceLimits

PRODUCTION_MODES = {"code", "document"}
MAX_FILE = 256 * 1024
MAX_FILES = 32
MAX_TOTAL = 2 * 1024 * 1024
_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")


def safe_path(path: str, *, prefixes=("out", "scratch", "inputs")) -> str:
    if not isinstance(path, str) or len(path) > 240:
        raise ValueError("invalid production path")
    parts = path.split("/")
    if len(parts) < 2 or parts[0] not in prefixes or any(not _PATH.fullmatch(p) for p in parts):
        raise ValueError("invalid production path")
    return path


class OutputFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str
    format: Literal["text", "markdown", "json", "python"] = "text"
    contains: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def validate_output(self):
        safe_path(self.path, prefixes=("out",))
        if any(not x or len(x) > 1000 for x in self.contains):
            raise ValueError("invalid required fragment")
        if self.format == "python" and not self.path.endswith(".py"):
            raise ValueError("Python output must use .py")
        return self


class CliCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry: str
    argv: list[str] = Field(default_factory=list, max_length=8)
    stdout_exact: str = Field(max_length=4000)

    @model_validator(mode="after")
    def valid(self):
        safe_path(self.entry, prefixes=("out",))
        if any(len(x) > 512 or "\x00" in x for x in self.argv):
            raise ValueError("invalid CLI argument")
        return self


class ProductionContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outputs: list[OutputFile] = Field(min_length=1, max_length=8)
    cases: list[CliCase] = Field(default_factory=list, max_length=4)
    auto_accept: bool = False

    @model_validator(mode="after")
    def valid(self):
        paths = {f.path: f.format for f in self.outputs}
        if len(paths) != len(self.outputs):
            raise ValueError("duplicate output")
        if any(paths.get(c.entry) != "python" for c in self.cases):
            raise ValueError("CLI case must target a declared Python output")
        if any(a.startswith(b + "/") for a in paths for b in paths if a != b):
            raise ValueError("file/directory collision")
        return self


class FileWitness(BaseModel):
    path: str
    sha256: str
    byte_size: int
    blob_key: str
    artifact_id: UUID | None = None
    version: int | None = None


class CaseWitness(BaseModel):
    entry: str
    argv: list[str]
    exit_code: int | None = None
    stdout_sha256: str = ""
    stdout_excerpt: str = ""
    passed: bool = False


class ProductionReceipt(BaseModel):
    run_id: UUID
    objective_index: int
    contract_hash: str
    message_id: UUID
    message_hash: str
    status: Literal["pending", "pass", "fail", "uncertain"] = "pending"
    files: list[FileWitness] = Field(default_factory=list)
    cases: list[CaseWitness] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    backend: str = ""


def contract_hash(contract):
    return hashlib.sha256(contract.model_dump_json().encode()).hexdigest()


def workspace_for(service, run):
    stack = service.execution
    key = f"{run.profile_id}:{run.id}"
    ws = stack.workspaces.get(key)
    if ws is None:
        ws = RunWorkspace(root=stack.workspace_root, profile_id=run.profile_id,
                          run_id=run.id, project_id=run.project_id,
                          limits=stack.supervisor.limits, capabilities=stack.supervisor.capabilities)
        stack.workspaces[key] = ws
    return ws


def check_workspace(ws):
    """Bound host file operations, and reject links rather than following them."""
    if ws.root.is_symlink() or ws.root.parent.is_symlink():
        raise PolicyDeniedError("production_workspace_linked")
    total = 0
    count = 0
    for p in ws.root.rglob("*"):
        count += 1
        info = p.lstat()
        if count > MAX_FILES or stat.S_ISLNK(info.st_mode):
            raise PolicyDeniedError("production_workspace_entries_or_links")
        if stat.S_ISDIR(info.st_mode):
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
            raise PolicyDeniedError("production_workspace_unsafe_file")
        total += info.st_size
        if total > MAX_TOTAL:
            raise PolicyDeniedError("production_workspace_bytes")


def read_witness(service, witness):
    data = service.artifacts.store.get(witness.blob_key)
    if len(data) != witness.byte_size or hashlib.sha256(data).hexdigest() != witness.sha256:
        raise DomainError("Production witness bytes changed")
    return data


def stage_production_inputs(service, run, working):
    """Stage private copies once using host-owned run advice, not model arguments."""
    advice = working.get("mission_advice") or {}
    if working.get("production_staged"):
        return
    ws = workspace_for(service, run)
    check_workspace(ws)
    inputs = advice.get("production_inputs") or []
    if len(inputs) > 16:
        raise DomainError("Too many explicit production inputs")
    for item in inputs:
        witness = FileWitness.model_validate(item["file"])
        target = safe_path(item["target"])
        data = read_witness(service, witness)
        path = ws.resolve(target)
        if path.exists():
            if path.read_bytes() != data:
                raise DomainError("Production input staging conflict")
        else:
            ws.write(target, data, overwrite=False)
    check_workspace(ws)
    working["production_staged"] = True
    service.orchestrator.save_checkpoint(run.id)


def capture_files(service, run, contract):
    """Snapshot only declared output files, never the entire workspace."""
    ws = workspace_for(service, run)
    check_workspace(ws)
    witnesses, blobs, errors = [], {}, []
    for output in contract.outputs:
        p = ws.resolve(output.path)
        if not p.is_file():
            errors.append(f"missing:{output.path}")
            continue
        data = p.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        key = f"mission-candidates/{run.profile_id}/{run.id}/{digest}"
        service.artifacts.store.put(key, data)
        witness = FileWitness(path=output.path, sha256=digest, byte_size=len(data), blob_key=key)
        if read_witness(service, witness) != data:
            raise DomainError("Candidate storage mismatch")
        witnesses.append(witness)
        blobs[output.path] = data
        try:
            txt = data.decode("utf-8")
            if not txt.strip():
                raise ValueError("empty")
            if output.format == "json":
                json.loads(txt)
            elif output.format == "python":
                compile(txt, output.path, "exec")
            if any(fragment not in txt for fragment in output.contains):
                raise ValueError("required fragment absent")
        except (ValueError, SyntaxError):
            errors.append(f"format_or_content:{output.path}")
    return witnesses, blobs, errors


def run_cases(blobs, cases, capabilities):
    """Execute owner-defined CLI cases on fresh isolated copies; compare outside."""
    if not cases:
        return [], "", []
    status = generated_code_execution_status(capabilities)
    if status["status"] != "available":
        raise DomainError("Independent execution requires proven OS isolation")
    receipts, reasons = [], []
    for case in cases:
        executor = SandboxExecutor(limits=ResourceLimits(network_enabled=False), capabilities=capabilities)
        result = executor.execute_command(["python3", "-B", case.entry, *case.argv],
            workdir_files=blobs, cleanup=True, run_key=str(uuid4()))
        stdout = str(result.get("stdout") or "")
        if (result.get("timed_out") or result.get("cancelled") or result.get("exit_code") is None
                or result.get("stdout_truncated") or result.get("stderr_truncated")):
            raise DomainError("Independent execution did not return a bounded terminal witness")
        passed = bool(result.get("ok") and result["exit_code"] == 0 and stdout == case.stdout_exact)
        receipts.append(CaseWitness(entry=case.entry, argv=case.argv,
            exit_code=result["exit_code"], stdout_sha256=hashlib.sha256(stdout.encode()).hexdigest(),
            stdout_excerpt=stdout[:800], passed=passed))
        if not passed:
            reasons.append(f"cli_mismatch:{case.entry}:{len(receipts)-1}")
    return receipts, str(status["backend"]), reasons
