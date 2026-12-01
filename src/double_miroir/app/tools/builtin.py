"""Register phase-3 read tools into the existing registry + policy stack."""

from __future__ import annotations

from dataclasses import dataclass

from double_miroir.app.artifacts.manager import ArtifactManager
from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.app.tools.files import FileReadTool
from double_miroir.app.tools.invoke import ToolInvoker
from double_miroir.app.tools.policy import ToolPolicy
from double_miroir.app.tools.receipts import ReceiptLedger
from double_miroir.app.tools.registry import ToolDefinition, ToolRegistry
from double_miroir.app.tools.search import CitedSearchTool
from double_miroir.domain.receipts import EffectClass


@dataclass
class ReadToolStack:
    """Bundled read-tool wiring for demos and the conversation layer."""

    registry: ToolRegistry
    policy: ToolPolicy
    ledger: ReceiptLedger
    invoker: ToolInvoker
    evidence: EvidenceRegister
    search: CitedSearchTool
    files: FileReadTool
    artifacts: ArtifactManager


def build_read_tool_stack(*, allow_sensitive: bool = False) -> ReadToolStack:
    evidence = EvidenceRegister()
    search = CitedSearchTool(evidence)
    files = FileReadTool(evidence)
    artifacts = ArtifactManager()

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name="search.cited",
            version="0.3.0",
            description="Cited search over the local corpus; returns Source/SourceSpan hits.",
            input_schema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1},
                    "run_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                },
            },
            output_schema={
                "type": "object",
                "properties": {
                    "untrusted": {"type": "boolean"},
                    "hits": {"type": "array"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
            estimated_cost_usd=0.0,
        ),
        handler=search.as_handler(),
    )
    registry.register(
        ToolDefinition(
            name="files.detect",
            version="0.3.0",
            description="Detect file format from name/content (OCR advanced = stub).",
            input_schema={
                "type": "object",
                "required": ["filename"],
                "properties": {"filename": {"type": "string"}},
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=files.as_detect_handler(),
    )
    registry.register(
        ToolDefinition(
            name="files.read",
            version="0.3.0",
            description="Read/parse a file into an untrusted SourceSpan.",
            input_schema={
                "type": "object",
                "required": ["filename"],
                "properties": {
                    "filename": {"type": "string"},
                    "max_chars": {"type": "integer"},
                    "run_id": {"type": "string"},
                    "profile_id": {"type": "string"},
                    "project_id": {"type": "string"},
                },
            },
            effect_class=EffectClass.READ,
            idempotent=True,
        ),
        handler=files.as_read_handler(),
    )

    policy = ToolPolicy(registry, allow_sensitive=allow_sensitive)
    ledger = ReceiptLedger()
    invoker = ToolInvoker(registry, policy, ledger)
    return ReadToolStack(
        registry=registry,
        policy=policy,
        ledger=ledger,
        invoker=invoker,
        evidence=evidence,
        search=search,
        files=files,
        artifacts=artifacts,
    )
