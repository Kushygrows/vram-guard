"""Strict, immutable settings; no plugin-owned config file or implicit coercions."""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Callable

DEFAULT_PROCESSES = ("UnrealEditor.exe", "Unity.exe", "Godot.exe", "sbox-dev.exe", "blender.exe")
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_+. -]{0,126}")


def identity(name: str) -> str:
    return name.lower().removesuffix(".exe")


def valid_name(value: object) -> str:
    if (not isinstance(value, str) or not _NAME.fullmatch(value) or ".." in value
            or value.endswith((" ", ".")) or identity(value).endswith((".exe", " "))):
        raise ValueError("expected a simple executable basename, at most 127 ASCII characters")
    return value


@dataclass(frozen=True, slots=True)
class Settings:
    enabled: bool = False
    mode: str = "auto"
    vram_free_threshold_mb: int = 2048
    cooldown_minutes: int = 5
    check_interval_seconds: int = 10
    notify: bool = True
    processes: tuple[str, ...] = DEFAULT_PROCESSES

    @classmethod
    def load(cls, get: Callable[[str, object], object]) -> Settings:
        def flag(key: str, default: bool) -> bool:
            value = get(key, default)
            if type(value) is not bool:
                raise ValueError(f"{key} must be boolean")
            return value

        def integer(key: str, default: int, low: int, high: int) -> int:
            value = get(key, default)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} must be an integer in {low}..{high}")
            return value

        mode = get("mode", "auto")
        if not isinstance(mode, str) or mode not in ("auto", "process_only", "vram_only"):
            raise ValueError("unknown mode")
        names = get("processes", list(DEFAULT_PROCESSES))
        if not isinstance(names, list) or not 1 <= len(names) <= 128:
            raise ValueError("processes must contain 1..128 names")
        return cls(enabled=flag("enabled", False), mode=mode,
                   vram_free_threshold_mb=integer("vram_free_threshold_mb", 2048, 0, 1048576),
                   cooldown_minutes=integer("cooldown_minutes", 5, 0, 1440),
                   check_interval_seconds=integer("check_interval_seconds", 10, 1, 3600),
                   notify=flag("notify", True), processes=tuple(valid_name(n) for n in names))

    def matches(self, name: str) -> bool:
        return identity(name) in map(identity, self.processes)

    def add(self, name: str) -> Settings:
        if self.matches(valid_name(name)):
            return self
        if len(self.processes) >= 128:
            raise ValueError("process limit reached")
        return replace(self, processes=(*self.processes, name))
