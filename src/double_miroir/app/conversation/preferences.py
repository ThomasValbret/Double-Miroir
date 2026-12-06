"""Owner-authored settings, separate from inferred memory and host instructions."""
from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from threading import RLock
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from double_miroir.domain.errors import DomainError, IsolationError, VersionConflictError
from double_miroir.app.prompt.catalog import SYSTEM_MAIN_V1
from double_miroir.adapters.providers.native_controls import NativeModelSettings, capability_matrix, explicit_wire, model_key, validate_native


class ProfilePreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    biography: str = Field(default="", max_length=16000)
    usd_to_eur: float | None = Field(default=None, gt=0, le=10, allow_inf_nan=False)
    fx_date: str = Field(default="", max_length=10)


class ThreadPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    system_prompt: str | None = Field(default=None, max_length=24000)
    temperature: float | None = Field(default=None, ge=0, le=2, allow_inf_nan=False)
    max_context_tokens: int | None = Field(default=None, ge=1024, le=10_000_000)
    max_prompt_tokens: int | None = Field(default=None, ge=128, le=10_000_000)
    model_overrides: dict[str, NativeModelSettings] = Field(default_factory=dict)


def limit_input(budget, settings):
    cap = settings.get("max_prompt_tokens")
    if cap is not None and budget.input_tokens > cap:
        return replace(budget, fits=False, output_tokens=0,
                       adjustment_reason="user_prompt_token_limit")
    native = settings.get("native_settings") or {}
    if budget.fits and native.get("reasoning_budget", 0) >= budget.output_tokens:
        return replace(budget, fits=False, output_tokens=0, adjustment_reason="native_reasoning_budget_exceeds_output")
    return budget


class ChatPreferences:
    """Revision CAS; SQL on server, volatile only for in-memory demo."""
    def __init__(self, service):
        self.service = service
        self.pg = getattr(service.chat_store, "pg", None)
        self._rows = {}
        self._lock = RLock()

    def _owner(self, actor, thread):
        if thread is None:
            self.service.workspace.get_profile(actor)
        else:
            conv = (self.service.chat_store.get_conversation(thread) if self.pg
                    else self.service.workspace.get_conversation(thread, actor=actor))
            if conv is None or conv.profile_id != actor:
                raise IsolationError("Conversation settings are owner-only")
            if conv.temporary:
                raise DomainError("Durable settings unavailable for temporary conversation")

    def get(self, actor: UUID, thread: UUID | None = None):
        self._owner(actor, thread)
        key = str(thread or actor)
        model = ThreadPreferences if thread else ProfilePreferences
        table = "chat_thread_preferences" if thread else "chat_profile_preferences"
        if self.pg:
            rows = self.pg.fetchall(f"SELECT revision, settings FROM {table} WHERE id=%s", (key,))
            revision, raw = rows[0] if rows else (0, {})
            if isinstance(raw, str):
                raw = json.loads(raw)
        else:
            with self._lock:
                revision, raw = self._rows.get((table,key), (0, {}))
        return {"revision": int(revision), **model.model_validate(raw).model_dump(),
                "durable": self.pg is not None}

    def patch(self, actor, thread, revision, patch, *, transport=None, model_patch=None):
        if type(revision) is not int or revision < 0 or not isinstance(patch, dict):
            raise DomainError("Invalid settings revision or patch")
        self._owner(actor, thread)
        model = ThreadPreferences if thread else ProfilePreferences
        table = "chat_thread_preferences" if thread else "chat_profile_preferences"
        key = str(thread or actor)
        with self._lock:
            current = self.get(actor, thread)
            if revision != current["revision"]:
                raise VersionConflictError("Settings revision changed; reload")
            values = {k:v for k,v in current.items() if k in model.model_fields}
            if "model_overrides" in patch:
                raise DomainError("Use a resolved model patch")
            if model_patch is not None:
                if not thread or not transport or not isinstance(model_patch, dict):
                    raise DomainError("Model patch requires a resolved transport")
                pack = transport["pack"]
                key_model = model_key(pack, transport.get("conn"))
                overrides = dict(values.get("model_overrides") or {})
                merged = {**(overrides.get(key_model) or {}), **model_patch}
                clean = validate_native(pack, merged, transport["effort_norm"])
                if clean:
                    overrides[key_model] = clean
                else:
                    overrides.pop(key_model, None)
                if len(overrides) > 128:
                    raise DomainError("Too many model overrides")
                values["model_overrides"] = overrides
            try:
                updated = model.model_validate({**values, **patch}).model_dump()
                if not thread and updated["usd_to_eur"] is not None:
                    datetime.strptime(updated["fx_date"], "%Y-%m-%d")
            except (ValidationError, ValueError) as exc:
                raise DomainError("Invalid chat settings: " + str(exc)) from exc
            if self.pg:
                self.pg.execute(f"INSERT INTO {table}(id,revision,settings) VALUES(%s,0,'{{}}'::jsonb) ON CONFLICT DO NOTHING",(key,))
                rows = self.pg.fetchall(f"UPDATE {table} SET revision=revision+1,settings=%s::jsonb,updated_at=now() WHERE id=%s AND revision=%s RETURNING revision",
                    (json.dumps(updated,ensure_ascii=False),key,revision))
                if not rows:
                    raise VersionConflictError("Settings revision changed; reload")
            else:
                self._rows[(table,key)] = (revision+1,updated)
        return self.get(actor,thread)

    def freeze(self, actor, conv, pack, route, *, conn=None, effort="auto"):
        # Restricted workers, non-owner shared chats and temporary turns cannot
        # inherit a private biography or owner-authored custom prompt.
        if conv.temporary or conv.profile_id != actor or route.startswith("mission"):
            return {}
        thread = self.get(actor,conv.id)
        profile = self.get(actor)
        native = validate_native(pack, thread["model_overrides"].get(model_key(pack, conn), {}), effort)
        result = {k:thread[k] for k in ThreadPreferences.model_fields if k != "model_overrides"}
        for k in ("temperature", "max_context_tokens", "max_prompt_tokens"):
            if k in native:
                old = result.get(k)
                result[k] = min(old, native[k]) if old is not None and k != "temperature" else native[k]
        if result["temperature"] is not None and (not pack.capabilities.supports_temperature or (pack.provider=="anthropic" and result["temperature"]>1)):
            raise DomainError("Temperature unsupported by selected model; reset the override")
        from double_miroir.app.effort.resolve import resolve_effort
        from double_miroir.adapters.providers.wire_options import filter_request_options
        inherited_wire = filter_request_options(pack, resolve_effort(effort, provider=pack.provider, model=pack.model).wire,
                                                refuse_unsupported=False)
        if result["temperature"] is not None and (inherited_wire.get("thinking") or inherited_wire.get("reasoning_effort")):
            raise DomainError("Temperature incompatible with selected reasoning mode")
        if pack.provider == "anthropic" and result["temperature"] is not None and "top_p" in native:
            raise DomainError("Anthropic: reset inherited temperature before setting top_p")
        return {"thread_revision":thread["revision"],"profile_revision":profile["revision"],
                **result, "native_settings":native, "native_wire":explicit_wire(pack, native),
                "biography":profile["biography"]}

    def defaults(self, pack):
        return {"system_prompt":SYSTEM_MAIN_V1.content.strip(),
                "temperature":self.service.inference.main.temperature if pack.capabilities.supports_temperature else None,
                "supports_temperature":pack.capabilities.supports_temperature,
                "context_tokens":pack.capabilities.context_tokens,
                "max_output_tokens":pack.capabilities.max_output_tokens,
                "max_prompt_tokens":None,
                "native_controls":capability_matrix(pack)}

    def model_view(self, row, transport):
        pack = transport["pack"]
        key = model_key(pack, transport.get("conn"))
        return {**row, "defaults":self.defaults(pack), "model_identity":key,
                "model_settings":{k:v for k,v in row["model_overrides"].get(key, {}).items() if v is not None}}

    def usage(self, actor, thread):
        conv = (self.service.chat_store.get_conversation(thread) if self.pg else
                self.service.workspace.get_conversation(thread,actor=actor))
        if conv is None or conv.profile_id != actor:
            raise IsolationError("Conversation usage is owner-only")
        if self.pg:
            rows = self.pg.fetchall("""SELECT r.id,e.event_type,e.payload FROM runs r
                LEFT JOIN run_events e ON e.run_id=r.id AND e.event_type IN ('run.call_record','run.usage')
                WHERE r.conversation_id=%s AND r.profile_id=%s ORDER BY r.created_at,e.seq""",
                (str(thread),str(actor)))
        else:
            rows=[]
            for run in self.service.orchestrator._runs.values():
                if run.conversation_id==thread and run.profile_id==actor:
                    rows.extend((run.id,e.event_type,e.payload) for e in self.service.events_since(run.id)
                                if e.event_type in {"run.call_record","run.usage"})
        by_run={}
        for rid,kind,payload in rows:
            bucket=by_run.setdefault(str(rid),{"run.call_record":[],"run.usage":[]})
            if kind:
                bucket[kind].append(json.loads(payload) if isinstance(payload,str) else payload)
        values=[]
        legacy=0
        for bucket in by_run.values():
            if bucket["run.call_record"]:
                values.extend(bucket["run.call_record"])
            elif bucket["run.usage"]:
                legacy+=1
                values.extend({**x,"cost_usd":None if x.get("cost_usd")==0 and x.get("cost_source")!="provider_reported" and not str(x.get("provider","")).startswith("mock-") else x.get("cost_usd")} for x in bucket["run.usage"])
        fields=("input_tokens","output_tokens","reflection_tokens","cache_read_tokens","cache_write_tokens","cost_usd","provider_reported_cost_usd","budget_charge_usd")
        def summarize(records):
            result={"calls":len(records)}
            for k in fields:
                known=[r[k] for r in records if r.get(k) is not None]
                result[k]=sum(known) if known else None
                result[k+"_unknown_calls"]=len(records)-len(known)
            result["estimated_calls"]=sum(r.get("quality")!="measured" for r in records)
            result["tariff_estimate_calls"]=sum(r.get("cost_source")=="tariff_estimate" for r in records)
            result["provider_reported_calls"]=sum(r.get("cost_source")=="provider_reported" for r in records)
            return result
        total=summarize(values)
        groups={}
        for value in values:
            key=(str(value.get("provider") or "?"),str(value.get("model") or "?"))
            groups.setdefault(key,[]).append(value)
        total["by_model"]=[{"provider":k[0],"model":k[1],**summarize(v)} for k,v in groups.items()]
        profile=self.get(actor)
        rate=profile["usd_to_eur"]
        for item in [total,*total["by_model"]]:
            cost=item["cost_usd"]
            item["cost_eur"]=(str((Decimal(str(cost))*Decimal(str(rate))).quantize(Decimal("0.0001")))
                              if cost is not None and rate is not None else None)
        return {**total,"legacy_runs":legacy,"runs":len(by_run),"fx_rate":rate,
                "fx_date":profile["fx_date"],"durable":self.pg is not None}
