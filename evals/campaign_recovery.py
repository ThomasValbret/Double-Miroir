"""Crash recovery for the append-only campaign receipt, independent of tmux."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from .paired import canonical, digest


def pair_key(row):
    return (row["target"], row["stage"], row["case_id"], row["repeat"])


def arm_key(row):
    return (*pair_key(row), row["variant"])


def number(value):
    return type(value) in {int, float} and math.isfinite(value) and value >= 0


def read_rows(file):
    """Only a torn, unterminated *last* line can be repaired. Never skip corruption."""
    rows = []
    end = 0
    file.seek(0)
    while True:
        line = file.readline()
        if not line:
            return rows, end, b"", False
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise ValueError("invalid event")
        except (ValueError, UnicodeError):
            if line.endswith(b"\n"):
                raise ValueError("corrupt journal record") from None
            return rows, end, line, False
        rows.append(row)
        end = file.tell()
        if not line.endswith(b"\n"):
            return rows, end, b"", True


def snapshot(path):
    with Path(path).open("rb") as file:
        return read_rows(file)[0]


@contextmanager
def journal(path, *, resume):
    path = Path(path)
    try:
        import fcntl
    except ImportError:
        fcntl = None
    if resume and fcntl is None:
        raise ValueError("resume requires a POSIX advisory file lock")
    flags = os.O_RDWR | (0 if resume else os.O_CREAT | os.O_EXCL)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "r+b") as file:
        if fcntl:
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("campaign journal is locked by another writer") from None
        yield file


def repair_tail(file, path, end, torn, missing_newline):
    if torn:
        # Preserve the uncommitted bytes before removing the torn last line.
        backup = Path(str(path) + ".torn-" + hashlib.sha256(torn).hexdigest()[:16])
        try:
            with os.fdopen(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as saved:
                saved.write(torn)
                saved.flush()
                os.fsync(saved.fileno())
        except FileExistsError:
            if backup.read_bytes() != torn:
                raise ValueError("torn record backup collision") from None
        file.truncate(end)
    file.seek(0, os.SEEK_END)
    if missing_newline:
        file.write(b"\n")
    file.flush()
    os.fsync(file.fileno())


def inspect_rows(rows):
    if not rows or rows[0].get("event") != "start":
        raise ValueError("missing campaign start")
    wires, arms, pairs, materialized = [], {}, {}, {}
    latest_plan = rows[0].get("plan") or {}
    after_summary = False
    for row in rows[1:]:
        event = row.get("event")
        if after_summary and event != "resume_started":
            raise ValueError("events after summary without resume")
        after_summary = event == "summary"
        if event == "start":
            raise ValueError("duplicate campaign start")
        if event == "resume_started":
            plan = row.get("plan")
            if not isinstance(plan, dict):
                raise ValueError("missing resume plan")
            for key in ("targets", "series", "repeats", "output_limit", "context_mode", "planned_pairs"):
                if plan.get(key) != latest_plan.get(key):
                    raise ValueError("inconsistent historical resume plan")
            if (latest_plan.get("target_config_sha256") is not None
                    and plan.get("target_config_sha256") != latest_plan["target_config_sha256"]):
                raise ValueError("historical target configuration changed")
            latest_plan = plan
        if event == "wire_reserved":
            if row.get("request_index") != len(wires) + 1 or not number(row.get("reserved_usd")):
                raise ValueError("missing, duplicate or invalid reservation")
            wires.append({k: v for k, v in row.items() if k not in {"event", "time_utc"}})
        elif event == "arm_finished":
            key = arm_key(row)
            if key in arms or not isinstance(row.get("result"), dict):
                raise ValueError("duplicate or invalid arm receipt")
            arms[key] = row["result"]
        elif event == "pair_finished":
            key = pair_key(row)
            if key in pairs:
                raise ValueError("duplicate pair")
            names = row["arm_names"]
            if (not isinstance(names, list) or len(names) != 2 or names[0] == names[1]
                    or arms.get((*key, names[0])) != row.get("raw")
                    or arms.get((*key, names[1])) != row.get("harness")):
                raise ValueError("pair does not match its arm receipts")
            pairs[key] = {k: v for k, v in row.items() if k not in {"event", "time_utc"}}
        elif event == "target_materialized":
            old = materialized.get(row["target"])
            identity = ("provider", "model", "endpoint_sha256", "pack_adaptation", "output_limit")
            if old and any(old.get(k) != row.get(k) for k in identity):
                raise ValueError("target materialization changed")
            materialized[row["target"]] = row
    used = set()
    for key, result in arms.items():
        for wire in result.get("wire", []):
            index = wire.get("request_index")
            if (type(index) is not int or not 1 <= index <= len(wires) or index in used
                    or arm_key(wires[index-1]) != key
                    or wire.get("sha256") != wires[index-1].get("sha256")):
                raise ValueError("arm reservation linkage invalid")
            used.add(index)
    pending = {arm_key(w) for w in wires if arm_key(w) not in arms}
    return {"start": rows[0], "wires": wires, "arms": arms, "pairs": pairs,
            "materialized": materialized, "pending": pending, "last": rows[-1],
            "latest_plan": latest_plan}


def validate_resume(state, plan, chosen, mode):
    start = state["start"]
    old = start.get("plan") or {}
    if start.get("schema") not in {1, 2} or start.get("mode") != mode or start.get("suite_sha256") != digest(chosen):
        raise ValueError("resume mode or suite differs")
    for key in ("targets", "series", "repeats", "output_limit", "context_mode", "planned_pairs"):
        if old.get(key) != plan.get(key):
            raise ValueError("resume changes experiment: " + key)
    fingerprint = state["latest_plan"].get("target_config_sha256")
    if fingerprint is not None:
        if fingerprint != plan["target_config_sha256"]:
            raise ValueError("target configuration changed")
    else:
        for target in old["targets"]:
            if target["endpoint_class"] == "custom" and target["id"] not in state["materialized"]:
                raise ValueError("legacy custom endpoint was not attested")
    expected = {(t["id"], stage, c["id"], repeat): (c, a, b)
                for t in plan["targets"] for stage, c, a, b in chosen
                for repeat in range(1, plan["repeats"] + 1)}
    for key, row in state["pairs"].items():
        if key not in expected:
            raise ValueError("unexpected completed pair")
        c, a, b = expected[key]
        index = next(i for i, (_, candidate, _, _) in enumerate(chosen) if candidate["id"] == c["id"] and chosen[i][0] == key[1])
        order = [a, b] if (index + key[3] - 1) % 2 == 0 else [b, a]
        if (row.get("case_sha256") != digest(c) or row["arm_names"] != [a, b]
                or row.get("order") != order):
            raise ValueError("completed pair no longer matches case")
    for key in set(state["arms"]) | {arm_key(w) for w in state["wires"]}:
        if key[:-1] not in expected or key[-1] not in expected[key[:-1]][1:]:
            raise ValueError("unexpected arm in receipt")


def settlement(target, result, wires):
    """Release only a whole, linked arm with complete trustworthy token receipts.

    Keep unknown/failed calls at their original reservation. Use the larger of
    the normalized price and the operator tariff (without cache discount).
    Separate reflection may be conservatively counted twice in the latter.
    """
    if target.provider not in {"openai", "ollama-cloud"} or result.get("status") != "complete":
        return None
    calls = result.get("calls") or []
    if not wires or len(wires) != len(calls):
        return None
    charge = 0.0
    for call in calls:
        inp, out, ref = (call.get(k) for k in ("input_tokens", "output_tokens", "reflection_tokens"))
        cost = call.get("cost_usd")
        if (call.get("provider") != target.provider or call.get("model") != target.model
                or call.get("ok") is not True or call.get("interrupted") is not False
                or call.get("quality") != "measured" or call.get("cost_source") != "tariff_estimate"
                or type(inp) is not int or type(out) is not int or inp < 0 or out < 0
                or (ref is not None and (type(ref) is not int or ref < 0))
                or inp + out + (ref or 0) <= 0 or not number(cost)):
            return None
        charge += max(cost, (inp * target.input_rate + (out + (ref or 0)) * target.output_rate) / 1_000_000)
    return charge if number(charge) else None


def status(path):
    rows = snapshot(path)
    s = inspect_rows(rows)
    last = s["last"]
    plan = s["latest_plan"]
    committed = next((r.get("reservation_total_usd", r.get("reserved_estimated_usd"))
                      for r in reversed(rows)
                      if number(r.get("reservation_total_usd", r.get("reserved_estimated_usd")))), 0.0)
    budget = plan.get("budget_usd")
    return {"report": str(path), "mode": s["start"].get("mode"),
            "planned_pairs": plan.get("planned_pairs"), "finished_pairs": len(s["pairs"]),
            "finished_arms": len(s["arms"]), "wire_calls": len(s["wires"]),
            "pending_uncertain_arms": len(s["pending"]),
            "pending_arms": [list(k) for k in sorted(s["pending"])],
            "estimated_committed_usd": committed, "budget_usd": budget,
            "remaining_estimated_usd": max(0.0, budget-committed) if number(budget) else None,
            "last_event": {k: last[k] for k in ("event", "time_utc", "target", "stage",
                           "case_id", "repeat", "variant", "request_index", "stop_reason") if k in last},
            "complete": last.get("event") == "summary" and last.get("complete") is True,
            "stop_reason": last.get("stop_reason"),
            "gross_reserved_usd": sum(w["reserved_usd"] for w in s["wires"])}


def launch_tmux(args, report):
    name = args.tmux
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
        raise ValueError("invalid tmux session name")
    executable = shutil.which("tmux")
    if not executable:
        raise ValueError("tmux is not installed")
    socket = "dm-" + hashlib.sha256(os.fsencode(str(report))).hexdigest()[:16]
    base = [executable, "-L", socket]
    env = dict(os.environ)
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    existing = subprocess.run(base + ["list-sessions"], env=env, capture_output=True)
    if existing.returncode == 0:
        raise ValueError("tmux server already active; use tmux -L " + socket + " list-sessions")
    command = [sys.executable, "-m", "double_miroir.cli", "evals", "campaign",
               "--progress", "--repeats", str(args.repeats), "--output-limit", str(args.output_limit),
               "--deadline-seconds", str(args.deadline_seconds), "--context-mode", args.context_mode]
    if args.resume:
        command += ["--resume", str(report)]
    else:
        command += ["--report", str(report)]
    if args.config:
        command += ["--config", str(Path(args.config).resolve())]
    if args.live:
        command.append("--live")
    if args.stages:
        command += ["--stages", *args.stages]
    if args.series:
        command += ["--series", *args.series]
    if args.max_calls is not None:
        command += ["--max-calls", str(args.max_calls)]
    if args.budget_usd is not None:
        command += ["--budget-usd", str(args.budget_usd)]
    if args.retry_uncertain:
        command.append("--retry-uncertain")
    # Multiple arguments mean direct exec in tmux, not shell interpolation.
    launched = subprocess.run(base + ["new-session", "-d", "-s", name, "-c",
        str(Path.cwd()), "--", *command], env=env, capture_output=True)
    if launched.returncode:
        raise ValueError("tmux launch failed (check installed tmux and session)")
    return {"tmux_session": name, "tmux_socket": socket,
            "attach": "tmux -L " + socket + " attach -t " + name,
            "report": str(report), "status_command": "dm evals status <report>",
            "state": "tmux_launched_not_campaign_validated"}
