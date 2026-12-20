"""Narrow adapter for the ownership-checked Hermes Local Models router."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from http.client import HTTPConnection
import json
import re
from typing import Callable
from urllib.parse import quote

Resolve = Callable[[], tuple[str, str] | None]
Commit = Callable[[Callable[[], str]], str]
_ROOT = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})")
_KEY = re.compile(r"[a-zA-Z0-9_-]{16,256}")
_ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_+./:-]{0,254}")
_LIMIT = 2 * 1024 * 1024


def managed_endpoint() -> tuple[str, str] | None:
    # No general provider resolution: that can find foreign servers or start one.
    # This is the sole version-sensitive Hermes import. Never read state/keys directly.
    from hermes_cli.local_runtime.endpoint import managed_root

    return managed_root()


class Refused(Exception):
    """Only constant, safe-to-display diagnostic strings belong here."""


@dataclass(frozen=True, slots=True)
class Reading:
    state: str
    model: str = ""
    port: int = 0
    counters: tuple[Decimal | None, ...] = ()


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise Refused("duplicate runtime fields")
    return result


def _metrics(text: str) -> tuple[bool, tuple[Decimal | None, ...]]:
    wanted = ("requests_processing", "requests_deferred", "prompt_tokens_total", "tokens_predicted_total")
    values: dict[str, Decimal] = {}
    for line in text.splitlines():
        fields = line.split()
        if not fields or not fields[0].startswith("llamacpp:"):
            continue
        name = fields[0].removeprefix("llamacpp:")
        if name.split("{", 1)[0] not in wanted:
            continue
        if (name not in wanted or name in values or len(fields) != 2
                or not re.fullmatch(r"[0-9]{1,24}(?:\.[0-9]{1,24})?(?:[eE][+-]?[0-9]{1,3})?", fields[1])):
            raise Refused("ambiguous runtime metrics")
        values[name] = Decimal(fields[1])
    if not all(name in values for name in wanted[:2]):
        raise Refused("missing processing or queue gauge")
    return any(values[name] for name in wanted[:2]), tuple(values.get(name) for name in wanted[2:])


def _models(data: object) -> dict[str, str]:
    rows = data.get("data") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise Refused("invalid model inventory")
    states: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("status"), dict):
            raise Refused("missing model state")
        name, state = row.get("id"), row["status"].get("value")
        if (not isinstance(name, str) or not name or name in states or not isinstance(state, str)):
            raise Refused("ambiguous model inventory")
        states[name] = state
    return states


class Router:
    def __init__(self, resolve: Resolve = managed_endpoint) -> None:
        self.resolve = resolve

    def _owner(self) -> tuple[int, str]:
        ep = self.resolve()
        if ep is None:
            raise Refused("no owned router")
        root, key = ep
        match = _ROOT.fullmatch(root)
        if not match or not 1024 <= int(match[1]) <= 65535 or not _KEY.fullmatch(key):
            raise Refused("invalid local endpoint or credential")
        return int(match[1]), key

    def _call(self, owner: tuple[int, str], path: str, *, model: str = "") -> object:
        # Recheck ownership before each connection, including the commit. http.client
        # has no environment proxy handling, redirect following or implicit retries.
        if self._owner() != owner:
            raise Refused("router ownership changed")
        port, key = owner
        headers = {"Authorization": f"Bearer {key}", "Connection": "close"}
        body = None
        if model:
            if path != "/models/unload":
                raise Refused("invalid runtime operation")
            headers["Content-Type"] = "application/json"
            body = json.dumps({"model": model}).encode("utf-8")
        conn = HTTPConnection("127.0.0.1", port, timeout=2.0)
        try:
            conn.request("POST" if model else "GET", path, body=body, headers=headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise Refused(f"router HTTP {int(response.status)}")
                raw = response.read(_LIMIT + 1)
                if len(raw) > _LIMIT:
                    raise Refused("oversized router reply")
        finally:
            conn.close()
        text = raw.decode("utf-8")
        return text if path.startswith("/metrics?") else json.loads(text, object_pairs_hook=_object)

    def _inspect(self, owner: tuple[int, str]) -> Reading:
        states = _models(self._call(owner, "/models"))
        if any(s not in ("loaded", "ready", "unloaded") for s in states.values()):
            return Reading("transition or unknown state")
        resident = [m for m, s in states.items() if s != "unloaded"]
        if not resident:
            return Reading("no resident")
        if len(resident) != 1:
            return Reading("multiple residents; refusing to guess")
        model = resident[0]
        if not _ID.fullmatch(model) or ".." in model:
            raise Refused("unsafe model identifier")
        # Without autoload=false a status probe can itself bring a model back.
        query = f"?model={quote(model, safe='')}&autoload=false"
        slots = self._call(owner, "/slots" + query)
        if not isinstance(slots, list) or not slots:
            raise Refused("missing slot telemetry")
        for slot in slots:
            if not isinstance(slot, dict) or type(slot.get("is_processing")) is not bool:
                raise Refused("ambiguous slot telemetry")
            if slot["is_processing"]:
                return Reading("busy")
        metrics = self._call(owner, "/metrics" + query)
        if not isinstance(metrics, str):
            raise Refused("invalid runtime metrics")
        busy, counters = _metrics(metrics)
        return Reading("busy") if busy else Reading("idle", model, owner[0], counters)

    def inspect(self) -> Reading:
        try:
            return self._inspect(self._owner())
        except Refused as error:
            return Reading(str(error))
        except Exception as error:
            return Reading(f"router unavailable ({type(error).__name__})")

    def release(self, previous: Reading, commit: Commit) -> str:
        """Re-probe, let the guard serialize the POST with request starts, then verify."""
        try:
            owner = self._owner()
            if previous.state != "idle" or self._inspect(owner) != previous:
                return "activity or residency changed"

            def send() -> str:
                reply = self._call(owner, "/models/unload", model=previous.model)
                if not isinstance(reply, dict) or reply.get("success") is not True:
                    raise Refused("unload not acknowledged")
                return "pending"

            result = commit(send)
            if result == "pending":
                latest = _models(self._call(owner, "/models"))
                if latest.get(previous.model) == "unloaded":
                    return "unloaded"
            return result
        except Refused as error:
            return str(error)
        except Exception as error:
            return f"router outcome unknown ({type(error).__name__})"
