"""Exercise the connector transaction boundary without a database."""
from contextlib import contextmanager
from uuid import uuid4

import pytest

from double_miroir.app.connectors.runtime_state import (
    atomic_connector, serialized_connector, state_lock,
)


class FixtureStore:
    def __init__(self):
        self.events = []

    @contextmanager
    def locked(self, identity):
        self.events.append(("lease", identity))
        try:
            yield
        finally:
            self.events.append("released")

    @contextmanager
    def atomic(self):
        self.events.append("begin")
        try:
            yield
        except BaseException:
            self.events.append("rollback")
            raise
        else:
            self.events.append("commit")


class Connector:
    def __init__(self, store):
        self.state_store = store
        self._state_lock = state_lock()
        self.events = store.events if store else []

    @serialized_connector
    def sync(self, identity, *, fail=False):
        self.events.append("fetch")
        with atomic_connector(self):
            self.events.append("ingest")
            if fail:
                raise RuntimeError("fixture")
            self.events.append("cursor")


def test_lease_wraps_fetch_but_transaction_only_wraps_commit():
    store = FixtureStore()
    identity = uuid4()
    Connector(store).sync(identity)
    assert store.events == [
        ("lease", identity), "fetch", "begin", "ingest",
        "cursor", "commit", "released",
    ]


def test_ingestion_failure_rolls_back_without_cursor_and_releases_lease():
    store = FixtureStore()
    identity = uuid4()
    connector = Connector(store)
    with pytest.raises(RuntimeError, match="fixture"):
        connector.sync(identity, fail=True)
    assert store.events == [
        ("lease", identity), "fetch", "begin", "ingest", "rollback", "released",
    ]
    connector.sync(identity)
    assert store.events[-3:] == ["cursor", "commit", "released"]


def test_volatile_path_is_explicit():
    connector = Connector(None)
    connector.sync(uuid4())
    assert connector.events == ["fetch", "ingest", "cursor"]
