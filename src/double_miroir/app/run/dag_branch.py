"""Scoped projection of one DAG slot into the existing serial mission service."""
from double_miroir.app.run.missions import MissionService
from double_miroir.app.run.mission_dag import DagSlot, dag_status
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

    def _save(self, mission, **changes):
        root = self.root.get(mission.profile_id, mission.id)
        if root.revision != mission.revision:
            raise VersionConflictError("DAG advanced concurrently; reload")
        # Never publish a projected cursor or overwrite another slot.
        shared_keys = {"acquired", "run_ids", "reserved_cost_usd", "settled_cost_usd",
                       "auxiliary", "repairs"}
        slot_keys = {"status", "active_run_id", "dispatch_key", "detail"}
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
