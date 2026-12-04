"""Scoped projection of one DAG slot into the existing serial mission service."""
from double_miroir.app.run.missions import MissionService
from double_miroir.app.run.mission_dag import DagSlot, TransportSwitch, dag_status
from double_miroir.app.run.mission_autonomy import BoundWorker
from double_miroir.app.run.production import PRODUCTION_MODES
from double_miroir.domain.errors import DomainError, VersionConflictError


class DagBranchService(MissionService):
    _dag_branch = True

    def __init__(self, root, index):
        super().__init__(root.service)
        self.root = root
        self.index = index

    def _project(self, mission):
        slot = mission.dag_slots[self.index]
        return mission.model_copy(update={"cursor": self.index,
            "status": "complete" if slot.status == "accepted" else slot.status,
            "active_run_id": slot.active_run_id, "dispatch_key": slot.dispatch_key,
            "detail": slot.detail})

    def get(self, actor, mid):
        mission = self.root.get(actor, mid)
        self.root._dag_check_slots(mission)
        return self._project(mission)

    def _worker_transport(self, mission):
        index = mission.dag_slots[self.index].transport_index
        return mission.spec.dag_fallback_transports[index - 1] if index else super()._worker_transport(mission)

    def _binding(self, mission):
        index = mission.dag_slots[self.index].transport_index
        return mission.dag_fallback_bindings[index - 1] if index else super()._binding(mission)

    def select_transport(self, actor, mid):
        """Reassign only before reserving a new run, to an owner-bound fallback."""
        mission = self.get(actor, mid)
        if mission.status != "ready":
            return False
        slot = mission.dag_slots[self.index]
        for index in range(slot.transport_index, len(mission.dag_fallback_bindings) + 1):
            trial_slot = slot.model_copy(update={"transport_index": index})
            slots = list(mission.dag_slots)
            slots[self.index] = trial_slot
            trial = mission.model_copy(update={"dag_slots": slots})
            try:
                admitted = self._execution_transport(trial)
                if BoundWorker.from_admission(admitted) != self._binding(trial):
                    continue
                pack = admitted["pack"]
                if self._worker_mode(trial) in PRODUCTION_MODES and not pack.capabilities.tools:
                    continue
                if self._worker_mode(trial) == "public_research" and (
                        not pack.capabilities.tools or
                        (pack.supported_tools and "search.cited" not in pack.supported_tools)):
                    continue
            except DomainError:
                continue
            if index != slot.transport_index:
                switch = TransportSwitch(previous=slot.transport_index, selected=index,
                                         reason="prior_transport_unavailable_before_dispatch")
                self._save(mission, transport_index=index,
                           transport_switches=[*slot.transport_switches, switch])
            return True
        self._save(mission, status="blocked", detail="no_authorized_worker_transport")
        return False

    def _save(self, mission, **changes):
        root = self.root.get(mission.profile_id, mission.id)
        if root.revision != mission.revision:
            raise VersionConflictError("DAG advanced concurrently; reload")
        # Never publish a projected cursor or overwrite another slot.
        shared_keys = {"acquired", "run_ids", "reserved_cost_usd", "settled_cost_usd",
                       "auxiliary", "repairs", "production_receipts"}
        slot_keys = {"status", "active_run_id", "dispatch_key", "detail", "transport_index", "transport_switches"}
        if set(changes) - shared_keys - slot_keys - {"cursor"}:
            raise DomainError("Unexpected branch mutation")
        shared = {k: v for k, v in changes.items() if k in shared_keys}
        slot_updates = {k: v for k, v in changes.items() if k in slot_keys}
        acquired = shared.get("acquired", root.acquired)
        if any(a.objective_index == self.index for a in acquired):
            slot_updates.update(status="accepted", active_run_id=None, dispatch_key=None, detail="")
        old = root.dag_slots[self.index]
        slot = DagSlot.model_validate({**old.model_dump(), **slot_updates})
        slots = list(root.dag_slots)
        slots[self.index] = slot
        updated = self.root._save(root, **shared, dag_slots=slots,
            cursor=sum(s.status == "accepted" for s in slots),
            status=dag_status(root, slots), active_run_id=None, dispatch_key=None,
            detail="cancel_requested" if root.dag_cancel_requested else "")
        return self._project(updated)
