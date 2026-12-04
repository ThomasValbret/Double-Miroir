"""PostgreSQL adapters for the existing research and evidence ledgers.

No shadow schemas: use migrations 003 and 006. Job mutations reuse the
worker state machine against a transaction-local snapshot, protected by a
row lock. Sources/spans/entries are inserted in one transaction.
"""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from double_miroir.app.tools.evidence import EvidenceRegister
from double_miroir.domain.entities import (
    Citation, EvidenceEntry, Source, SourceSpan, WorkerCheckpoint, WorkerJob,
    WorkerKind,
)
from double_miroir.domain.errors import NotFoundError, IsolationError, UntrustedContentError
from double_miroir.domain.permissions import assert_untrusted_payload
from double_miroir.workers.base import DurableWorkerStore


def _read(row, model):
    if row is None:
        raise NotFoundError(f"Unknown {model.__name__}")
    data = dict(row[0])
    if model is SourceSpan:
        data["start"] = data.pop("start_offset")
        data["end"] = data.pop("end_offset")
    return model.model_validate(data)


def _write(cur, table: str, obj, *, json_fields=(), rename=None, update=True):
    # Table/column names come exclusively from internal model mappings.
    data = obj.model_dump(mode="json")
    if rename:
        data = {rename.get(k, k): v for k, v in data.items()}
    keys = list(data)
    marks = ["%s::jsonb" if k in json_fields else "%s" for k in keys]
    values = tuple(json.dumps(data[k], ensure_ascii=False) if k in json_fields
                   else data[k] for k in keys)
    sql = f"INSERT INTO {table} ({', '.join(keys)}) VALUES ({', '.join(marks)})"
    if update:
        sql += " ON CONFLICT (id) DO UPDATE SET " + ", ".join(
            f"{k}=EXCLUDED.{k}" for k in keys if k != "id")
    cur.execute(sql, values)


class PostgresWorkerStore(DurableWorkerStore):
    """Same worker transitions as RAM, with atomic job + checkpoint commits."""

    def __init__(self, pg: Any):
        self.pg = pg

    @staticmethod
    def _save_job(cur, job):
        _write(cur, "worker_jobs", job, json_fields=("working_memory", "result"))

    @staticmethod
    def _save_checkpoint(cur, cp):
        _write(cur, "worker_checkpoints", cp, json_fields=("working_memory",), update=False)

    def create(self, **kwargs):
        local = DurableWorkerStore()
        job = local.create(**kwargs)
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            self._save_job(cur, job)
        return job

    def get(self, job_id: UUID):
        rows = self.pg.fetchall("SELECT to_jsonb(w) FROM worker_jobs w WHERE id=%s", (job_id,))
        return _read(rows[0] if rows else None, WorkerJob)

    def list_jobs(self, *, profile_id=None, kind=None):
        where, params = [], []
        if profile_id is not None:
            where.append("profile_id=%s")
            params.append(profile_id)
        if kind is not None:
            where.append("kind=%s")
            params.append(WorkerKind(kind).value)
        sql = "SELECT to_jsonb(w) FROM worker_jobs w"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return [_read(row, WorkerJob) for row in self.pg.fetchall(sql, tuple(params))]

    def _mutate(self, job_id, method, **kwargs):
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            cur.execute("SELECT to_jsonb(w) FROM worker_jobs w WHERE id=%s FOR UPDATE",
                        (job_id,))
            job = _read(cur.fetchone(), WorkerJob)
            cur.execute("SELECT to_jsonb(c) FROM worker_checkpoints c WHERE job_id=%s ORDER BY seq",
                        (job_id,))
            cps = [_read(row, WorkerCheckpoint) for row in cur.fetchall()]
            # A transaction-local adapter, not an independent persistent cache.
            local = DurableWorkerStore()
            local._jobs[job_id] = job
            local._checkpoints = {cp.id: cp for cp in cps}
            local._by_job[job_id] = [cp.id for cp in cps]
            existing = set(local._checkpoints)
            result = getattr(local, method)(job_id, **kwargs)
            for cp in local.list_checkpoints(job_id):
                if cp.id not in existing:
                    self._save_checkpoint(cur, cp)
            self._save_job(cur, local.get(job_id))
            return result

    def checkpoint(self, job_id, **kwargs):
        return self._mutate(job_id, "checkpoint", **kwargs)

    def resume(self, job_id):
        return self._mutate(job_id, "resume")

    def complete(self, job_id, **kwargs):
        return self._mutate(job_id, "complete", **kwargs)

    def fail(self, job_id, error):
        return self._mutate(job_id, "fail", error=error)

    def cancel(self, job_id):
        return self._mutate(job_id, "cancel")

    def mark_budget_exceeded(self, job_id, *, reason):
        return self._mutate(job_id, "mark_budget_exceeded", reason=reason)

    def list_checkpoints(self, job_id):
        return [_read(row, WorkerCheckpoint) for row in self.pg.fetchall(
            "SELECT to_jsonb(c) FROM worker_checkpoints c WHERE job_id=%s ORDER BY seq",
            (job_id,))]


class PostgresEvidenceRegister(EvidenceRegister):
    """Persist the original proof objects, never just a display citation."""

    def __init__(self, pg: Any):
        self.pg = pg

    def _source(self, cur, source: Source):
        assert_untrusted_payload({"uri": source.uri, "title": source.title, **source.metadata},
                                 source="evidence")
        if not source.untrusted:
            raise UntrustedContentError("Evidence sources must stay untrusted")
        cur.execute("SELECT to_jsonb(s) FROM sources s WHERE id=%s FOR UPDATE", (source.id,))
        row = cur.fetchone()
        if row:
            existing = _read(row, Source)
            if (existing.profile_id, existing.project_id) != (source.profile_id, source.project_id):
                raise IsolationError("Evidence source scope cannot change")
        _write(cur, "sources", source, json_fields=("metadata",))

    def _span(self, cur, span: SourceSpan):
        if span.start < 0 or span.end < span.start:
            raise UntrustedContentError("Invalid source span offsets")
        cur.execute("SELECT 1 FROM sources WHERE id=%s", (span.source_id,))
        if cur.fetchone() is None:
            raise NotFoundError("Unknown source")
        cur.execute("SELECT to_jsonb(s) FROM source_spans s WHERE id=%s FOR UPDATE", (span.id,))
        existing = cur.fetchone()
        if existing:
            if _read(existing, SourceSpan) != span:
                raise UntrustedContentError("A proof span is immutable")
            return
        _write(cur, "source_spans", span, rename={"start": "start_offset", "end": "end_offset"},
               update=False)

    def add_source(self, source):
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            self._source(cur, source)
        return source

    def upsert_source(self, source):
        return self.add_source(source)

    def add_span(self, span=None, **kwargs):
        if span is None:
            span = SourceSpan(**kwargs)
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            self._span(cur, span)
        return span

    def record(self, *, source, span, run_id=None, tool_name="", claim=""):
        if source.id != span.source_id:
            raise UntrustedContentError("Span source_id must match source")
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            self._source(cur, source)
            self._span(cur, span)
            citation = Citation(source_id=source.id, span_id=span.id, claim=claim) if claim else None
            if citation:
                _write(cur, "citations", citation, update=False)
            entry = EvidenceEntry(run_id=run_id, source_id=source.id, span_id=span.id,
                                  citation_id=citation.id if citation else None, tool_name=tool_name)
            _write(cur, "evidence_entries", entry, update=False)
        return entry

    def cite(self, *, span_id, claim):
        span = self.get_span(span_id)
        citation = Citation(source_id=span.source_id, span_id=span_id, claim=claim)
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            _write(cur, "citations", citation, update=False)
        return citation

    def _one(self, table, item_id, model):
        rows = self.pg.fetchall(f"SELECT to_jsonb(t) FROM {table} t WHERE id=%s", (item_id,))
        return _read(rows[0] if rows else None, model)

    def get_source(self, source_id):
        return self._one("sources", source_id, Source)

    def get_span(self, span_id):
        return self._one("source_spans", span_id, SourceSpan)

    def get_citation(self, citation_id):
        return self._one("citations", citation_id, Citation)

    def list_sources(self):
        return [_read(row, Source) for row in self.pg.fetchall(
            "SELECT to_jsonb(s) FROM sources s ORDER BY retrieved_at,id")]

    def list_spans_for_source(self, source_id):
        return [_read(row, SourceSpan) for row in self.pg.fetchall(
            "SELECT to_jsonb(s) FROM source_spans s WHERE source_id=%s ORDER BY start_offset,id",
            (source_id,))]

    def list_entries(self, *, run_id=None):
        sql = "SELECT to_jsonb(e) FROM evidence_entries e"
        params = ()
        if run_id is not None:
            sql += " WHERE run_id=%s"
            params = (run_id,)
        return [_read(row, EvidenceEntry) for row in self.pg.fetchall(
            sql + " ORDER BY created_at,id", params)]

    def remove_source(self, source_id):
        with self.pg._lock, self.pg._conn.transaction(), self.pg._conn.cursor() as cur:
            cur.execute("DELETE FROM sources WHERE id=%s", (source_id,))
            if cur.rowcount != 1:
                raise NotFoundError("Unknown source")
