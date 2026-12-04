"""Production reception integrated into the mission's single CAS ledger."""
from __future__ import annotations

from hashlib import sha256

from double_miroir.app.run.production import (
    PRODUCTION_MODES, ProductionReceipt, capture_files, contract_hash,
    read_witness, run_cases,
)
from double_miroir.domain.entities import ArtifactKind
from double_miroir.domain.errors import DomainError


class MissionProductionMixin:
    def _production_receipt(self, mission, run_id):
        return next((p for p in mission.production_receipts if p.run_id == run_id), None)

    def _production_effects_safe(self, run_id):
        # A local write may be repeated only in a fresh private workspace.
        # Unknown or external effects never qualify for autonomous reception/repair.
        return all(e.get("status") in {"succeeded", "failed"}
                   and e.get("effect_class") == "write_reversible"
                   and e.get("tool_name") in {"workspace.write", "workspace.modify", "code.exec"}
                   for e in self._effects(run_id))

    def _check_production_witness(self, mission, acquired):
        obj = mission.spec.objectives[acquired.objective_index]
        if obj.worker_mode not in PRODUCTION_MODES:
            return
        proof = self._production_receipt(mission, acquired.run_id)
        if (proof is None or proof.status != "pass" or proof.contract_hash != contract_hash(obj.production)
                or proof.message_id != acquired.message_id or proof.message_hash != acquired.content_hash
                or proof.files != acquired.files
                or {f.path for f in proof.files} != {o.path for o in obj.production.outputs}):
            raise DomainError("Accepted production proof changed")
        manager = self.service.artifacts
        for file in proof.files:
            blob = read_witness(self.service, file)
            art = manager.artifact_store.get_artifact(file.artifact_id)
            if (art is None or art.profile_id != mission.profile_id or art.project_id != mission.project_id
                    or art.conversation_id != mission.spec.conversation_id):
                raise DomainError("Accepted artifact scope changed")
            versions = manager.artifact_store.list_versions(art.id)
            ver = next((v for v in versions if v.version == file.version), None)
            if (ver is None or ver.created_by_run_id != acquired.run_id or ver.content_hash != file.sha256):
                raise DomainError("Accepted artifact version changed")
            key = ver.content_ref.split("://", 1)[-1]
            if manager.store.get(key) != blob:
                raise DomainError("Accepted artifact bytes changed")

    def _production_inputs(self, mission):
        obj = mission.spec.objectives[mission.cursor]
        if obj.worker_mode not in PRODUCTION_MODES:
            return []
        inputs = []
        for index in obj.depends_on:
            acquired = next((a for a in mission.acquired if a.objective_index == index), None)
            if acquired is None:
                raise DomainError("Production dependency not accepted")
            self._check_production_witness(mission, acquired)
            for file in acquired.files:
                inputs.append({"target": f"inputs/{index}/{file.path[4:]}",
                               "file": file.model_dump(mode="json")})
        prior = next((p for p in reversed(mission.repairs) if p.objective_index == mission.cursor), None)
        if prior is not None:
            receipt = self._production_receipt(mission, prior.run_id)
            if receipt is None or receipt.status != "fail" or receipt.contract_hash != contract_hash(obj.production):
                raise DomainError("Rejected production snapshot unavailable")
            for file in receipt.files:
                read_witness(self.service, file)
                inputs.append({"target": file.path, "file": file.model_dump(mode="json")})
        if len(inputs) > 16:
            raise DomainError("Too many explicit production inputs")
        return inputs

    def _production_review(self, mission, run, message):
        obj = mission.spec.objectives[mission.cursor]
        contract = obj.production
        if message is None or not self._production_effects_safe(run.id):
            return self._save(mission, status="blocked", detail="production_effect_reconciliation_required")
        self._check_acquired(mission)
        proof = self._production_receipt(mission, run.id)
        if proof is None:
            # Reserve before executing any host oracle or publishing an artifact.
            # A crash leaves an explicitly uncertain, non-replayable reservation.
            proof = ProductionReceipt(run_id=run.id, objective_index=mission.cursor,
                contract_hash=contract_hash(contract), message_id=message.id,
                message_hash=sha256(message.content.encode()).hexdigest())
            mission = self._save(mission, production_receipts=[*mission.production_receipts, proof],
                                 detail="production_verification_pending")
            try:
                files, blobs, errors = capture_files(self.service, run, contract)
                cases, backend, case_errors = ([], "", []) if errors else run_cases(
                    blobs, contract.cases, self.service.execution.supervisor.capabilities)
                errors.extend(case_errors)
                if not errors:
                    published = []
                    for file in files:
                        kind = ArtifactKind.CODE if file.path.endswith(".py") else ArtifactKind.DOCUMENT
                        art, version = self.service.artifacts.create(
                            profile_id=mission.profile_id, project_id=mission.project_id,
                            conversation_id=mission.spec.conversation_id, title=file.path[4:],
                            content=blobs[file.path], kind=kind,
                            language="python" if kind == ArtifactKind.CODE else "",
                            created_by_run_id=run.id, summary="Mission production verified against owner contract")
                        if version.content_hash != file.sha256:
                            raise DomainError("Published artifact hash mismatch")
                        published.append(file.model_copy(update={"artifact_id": art.id, "version": version.version}))
                    files = published
                proof = proof.model_copy(update={"status": "fail" if errors else "pass",
                    "files": files, "cases": cases, "backend": backend, "reasons": errors})
            except Exception:
                # A sandbox/backend/storage failure is not a negative oracle
                # result and must not trigger autonomous repair or replay.
                proof = proof.model_copy(update={"status": "uncertain", "reasons": ["verification_or_publication_uncertain"]})
            mission = self._save(mission, production_receipts=[
                proof if p.run_id == run.id else p for p in mission.production_receipts],
                detail="production_" + proof.status)
        if (proof.contract_hash != contract_hash(contract) or proof.message_id != message.id
                or proof.message_hash != sha256(message.content.encode()).hexdigest()):
            return self._save(mission, status="blocked", detail="production_witness_changed")
        if proof.status == "pending":
            return mission
        if proof.status == "uncertain":
            return self._save(mission, status="blocked", detail="production_verification_uncertain")
        if proof.status == "pass" and contract.auto_accept:
            return self._accept(mission, run, message, by="production_oracle",
                                note="Declared file/CLI contract passed; no broader correctness certified.")
        if proof.status == "fail":
            return self._production_repair(mission, run, message, proof)
        return mission

    def _production_repair(self, mission, run, message, proof):
        from double_miroir.app.run.mission_autonomy import RepairReceipt
        spec = mission.spec
        if not spec.max_repairs:
            return mission
        def fingerprint(receipt):
            return sorted((f.path, f.sha256) for f in receipt.files)
        for previous in mission.repairs:
            if previous.objective_index != mission.cursor:
                continue
            earlier = self._production_receipt(mission, previous.run_id)
            if earlier is not None and fingerprint(earlier) == fingerprint(proof):
                return self._repair_stop(mission, "production_stagnation_identical_files")
        if len(mission.repairs) >= spec.max_repairs:
            return self._repair_stop(mission, "repair_budget_exhausted")
        repair = RepairReceipt(objective_index=mission.cursor, run_id=run.id,
            message_id=message.id, content_hash=sha256(message.content.encode()).hexdigest(),
            reason="; ".join(proof.reasons)[:1000], plan_revision=mission.plan_revision)
        return self._save(mission, status="ready", active_run_id=None, dispatch_key=None,
                          repairs=[*mission.repairs, repair], detail="production_repair_queued")
