"""Shared serialization boundary for connector mutations."""
from functools import wraps
from contextlib import nullcontext
from threading import RLock


def serialized_connector(method):
    @wraps(method)
    def wrapped(self, identity, *args, **kwargs):
        with self._state_lock:
            if self.state_store is None:
                return method(self, identity, *args, **kwargs)
            with self.state_store.locked(identity):
                return method(self, identity, *args, **kwargs)
    return wrapped


def state_lock():
    return RLock()


def atomic_connector(service):
    return service.state_store.atomic() if service.state_store is not None else nullcontext()
