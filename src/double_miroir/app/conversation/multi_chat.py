"""Durable configuration and actual provider participation for multi-chat.
No scheduler yet: saving a configuration never sends a request.
"""
from __future__ import annotations

import json
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from double_miroir.app.conversation.preferences import ThreadPreferences
from double_miroir.adapters.providers.native_controls import NativeModelSettings, validate_native
from double_miroir.domain.errors import DomainError, IsolationError, VersionConflictError


def provider_family(provider: str) -> str:
    value = provider.strip().lower().replace("_","-")
    if value.startswith("openai-compatible"):
        return "openai-compatible"
    return value


class Participant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    name: str = Field(min_length=1,max_length=64)
    color: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")
    provider: str = Field(min_length=1,max_length=128)
    model: str = Field(min_length=1,max_length=256)
    connection_id: UUID | None = None
    effort: Literal["auto","rapide","approfondi"] = "auto"
    max_output_tokens: int | Literal["auto"] = Field(default="auto")
    max_cost_usd: float = Field(default=1.0, gt=0, le=100, allow_inf_nan=False)
    settings: ThreadPreferences = Field(default_factory=ThreadPreferences)
    native_settings: NativeModelSettings = Field(default_factory=NativeModelSettings)

    @model_validator(mode="after")
    def check_output(self):
        if isinstance(self.max_output_tokens,int) and not 64<=self.max_output_tokens<=10_000_000:
            raise ValueError("Invalid output limit")
        return self


class MultiChatConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    participants: list[Participant] = Field(min_length=2,max_length=5)
    order: list[UUID] = Field(min_length=1,max_length=7)
    memory: Literal["shared","provider","biography","fresh"] = "shared"

    @model_validator(mode="after")
    def topology(self):
        ids={p.id for p in self.participants}
        if len(ids)!=len(self.participants) or any(x not in ids for x in self.order):
            raise ValueError("Invalid participant ids or order")
        if len({p.color.lower() for p in self.participants})!=len(ids):
            raise ValueError("Each participant needs a distinct color")
        return self


class MultiChatConfiguration:
    def __init__(self,service):
        self.service=service
        self.pg=getattr(service.chat_store,"pg",None)

    def _owner(self,actor,thread):
        if self.pg is None:
            raise DomainError("Multi-chat requires PostgreSQL")
        conv=self.service.chat_store.get_conversation(thread)
        if not conv or conv.profile_id!=actor:
            raise IsolationError("Multi-chat configuration is owner-only")
        if conv.temporary:
            raise DomainError("Multi-chat configuration requires a durable conversation")
        self.service.lifecycle.project_access(actor,conv.project_id)
        return conv

    def get(self,actor,thread):
        self._owner(actor,thread)
        rows=self.pg.fetchall("SELECT revision,config FROM multi_chat_configurations WHERE conversation_id=%s",(str(thread),))
        rev,data=rows[0] if rows else (0,None)
        return {"revision":int(rev),"config":json.loads(data) if isinstance(data,str) else data,
                "execution_available":bool(data),
                "execution_modes":["shared","provider","biography","fresh"], "requires_transcript_consent":True,
                "requires_memory_consent":True}

    def save(self,actor,thread,revision,config):
        self._owner(actor,thread)
        if type(revision) is not int or revision<0:
            raise DomainError("Invalid configuration revision")
        try:
            spec=MultiChatConfig.model_validate(config)
        except ValidationError as exc:
            raise DomainError(str(exc)) from exc
        for participant in spec.participants:
            tr=self.service._admit_transport(actor=actor,provider=participant.provider,
                model=participant.model,connection_id=participant.connection_id,effort=participant.effort)
            pack=tr["pack"]
            if participant.settings.model_overrides:
                raise DomainError("Use participant native_settings, not thread model overrides")
            validate_native(pack,participant.native_settings.model_dump(),participant.effort)
            if participant.settings.temperature is not None and (not pack.capabilities.supports_temperature or (pack.provider=="anthropic" and participant.settings.temperature>1)):
                raise DomainError("Temperature unsupported for "+participant.name)
        self.pg.execute("INSERT INTO multi_chat_configurations(conversation_id,revision,config) VALUES(%s,0,NULL) ON CONFLICT DO NOTHING",(str(thread),))
        rows=self.pg.fetchall("""UPDATE multi_chat_configurations SET revision=revision+1,config=%s::jsonb,
            updated_at=now() WHERE conversation_id=%s AND revision=%s RETURNING revision""",
            (spec.model_dump_json(),str(thread),revision))
        if not rows:
            raise VersionConflictError("Multi-chat configuration changed; reload")
        return self.get(actor,thread)

    def record_participation(self,run_id,provider):
        if self.pg is None:
            return
        run=self.service.get_run(run_id)
        conv=self.service.chat_store.get_conversation(run.conversation_id)
        if not conv or conv.temporary or conv.profile_id!=run.profile_id:
            return
        # The call's actual provider, not a configured slot, establishes participation.
        family=provider_family(provider)
        if not family:
            return
        self.pg.execute("""INSERT INTO conversation_provider_participation
            (conversation_id,profile_id,provider_family,run_id)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (str(conv.id),str(conv.profile_id),family,str(run.id)))
