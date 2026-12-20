"""Local read-only sensors. Probe names and arguments are never user inputs."""
from __future__ import annotations

from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from time import monotonic
from typing import Callable

from .settings import Settings, identity

LOG = logging.getLogger("vram-guard.sensors")
MIB = 1024 * 1024
ARGS = {
    "nvidia-smi": ("--query-gpu=memory.free", "--format=csv,noheader,nounits"),
    "amd-smi": ("metric", "--mem-usage", "--json"),
    "rocm-smi": ("--showmeminfo", "vram", "--json"),
}
ORDER = (*ARGS, "sysfs")


def engines(settings: Settings) -> tuple[str, ...]:
    # psutil ships with desktop Hermes. An unavailable process list is not
    # positive evidence of an editor. Only return names from the configured list.
    import psutil

    names = {identity(n) for p in psutil.process_iter(["name"], ad_value=None)
             if isinstance(n := p.info.get("name"), str)}
    return tuple(n for n in settings.processes if identity(n) in names)


def _count(value: object) -> int:
    if type(value) is int and 0 <= value < 2**63:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,18}", value.strip()):
        return int(value)
    raise ValueError("invalid memory counter")


def _free(total: int, used: int) -> int:
    if not total or used > total:
        raise ValueError("inconsistent memory counters")
    return total - used


def _amd_mb(value: object) -> int:
    # AMD SMI reports binary megabytes with an MB label in some releases.
    if isinstance(value, dict):
        if value.get("unit") not in ("MiB", "MB"):
            raise ValueError("unexpected AMD unit")
        value = value.get("value")
    if isinstance(value, str):
        value = re.sub(r"\s*(MiB|MB)$", "", value.strip())
    return _count(value)


def _amd_free(card: object) -> int:
    data = card.get("mem_usage") if isinstance(card, dict) else None
    if not isinstance(data, dict):
        raise ValueError("missing AMD mem_usage")
    if "total_vram" in data or "used_vram" in data:
        available = _free(_amd_mb(data.get("total_vram")), _amd_mb(data.get("used_vram")))
        if "free_vram" in data and _amd_mb(data["free_vram"]) != available:
            raise ValueError("inconsistent AMD sample")
        return available
    return _amd_mb(data.get("free_vram"))


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate GPU counters")
    return data


def parse(tool: str, text: str) -> int:
    """Use the least free GPU in the first supported backend; never sum cards."""
    if tool == "nvidia-smi":
        return min(_count(line) for line in text.strip().splitlines())
    if tool == "amd-smi":
        cards = json.loads(text, object_pairs_hook=_unique)
        if isinstance(cards, dict):
            cards = cards.get("gpu_data", [cards])
        if isinstance(cards, list) and cards:
            return min(_amd_free(card) for card in cards)
    if tool == "rocm-smi":
        devices = json.loads(text, object_pairs_hook=_unique)
        if isinstance(devices, dict) and devices:
            free = []
            for card, values in devices.items():
                if not re.fullmatch(r"card[0-9]+", card) or not isinstance(values, dict):
                    raise ValueError("unexpected ROCm card")
                free.append(_free(_count(values.get("VRAM Total Memory (B)")),
                                  _count(values.get("VRAM Total Used Memory (B)"))) // MIB)
            return min(free)
    raise ValueError("unsupported GPU report")


def sysfs() -> int:
    free = []
    for device in Path("/sys/class/drm").glob("card[0-9]*/device"):
        if not re.fullmatch(r"card[0-9]+", device.parent.name):
            continue
        try:
            total = _count((device / "mem_info_vram_total").read_text(encoding="ascii"))
            used = _count((device / "mem_info_vram_used").read_text(encoding="ascii"))
        except FileNotFoundError:
            continue  # A DRM entry may not expose dedicated memory.
        free.append(_free(total, used) // MIB)
    if not free:
        raise FileNotFoundError("no VRAM counters")
    return min(free)


def _windows_roots() -> tuple[Path, Path]:
    import winreg

    def root(key: str, field: str) -> Path:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
            path, _ = winreg.QueryValueEx(handle, field)
        if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z]:\\[^:]+", path):
            raise ValueError("unexpected system directory")
        return Path(path)

    return (root(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "SystemRoot"),
            root(r"SOFTWARE\Microsoft\Windows\CurrentVersion", "ProgramFilesDir"))


def locate(tool: str) -> Path:
    """Search admin-managed locations, never the shell, CWD or ambient PATH."""
    if tool not in ARGS:
        raise ValueError("unknown sensor")
    if os.name == "nt":
        windows, programs = _windows_roots()
        roots = [windows / "System32"]
        if tool == "nvidia-smi":
            roots.append(programs / "NVIDIA Corporation" / "NVSMI")
        else:
            amd = programs / "AMD"
            roots.extend([amd / "AMD SMI" / "bin", amd / "AMD SMI", amd / "ROCm" / "bin"])
            roots.extend((amd / "ROCm").glob("[0-9]*/bin"))
        for root in roots:
            path = root / (tool + ".exe")
            if path.is_file() and path.resolve(strict=True) == path:
                return path
    elif sys.platform.startswith("linux"):
        for root in (Path("/usr/bin"), Path("/usr/local/bin"), Path("/opt/rocm/bin")):
            path = root / tool
            if not path.is_file() or not os.access(path, os.X_OK):
                continue
            target = path.resolve(strict=True)
            if not target.is_relative_to("/usr") and not target.is_relative_to("/opt"):
                continue
            # Distribution packages commonly expose rocm-smi through a symlink.
            chain = (target, *target.parents, root, *root.parents)
            if all((st := node.stat()).st_uid == 0 and not st.st_mode & 0o022 for node in chain):
                return path
    raise FileNotFoundError(tool)


def read_sensor(method: str) -> int:
    if method == "sysfs" and sys.platform.startswith("linux"):
        return sysfs()
    if method not in ARGS:
        raise ValueError("unsupported sensor")
    exe = locate(method)
    env = {"LC_ALL": "C", "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    if os.name == "nt":
        windows, programs = _windows_roots()
        # NVML on Windows can fail initialization without the system ProgramFiles value.
        env.update(SystemRoot=str(windows), WINDIR=str(windows), ProgramFiles=str(programs),
                   PATH=str(windows / "System32"))
    else:
        env["PATH"] = "/usr/bin:/bin"
    report = subprocess.run(
        [str(exe), *ARGS[method]], shell=False, cwd=str(exe.parent), env=env,
        timeout=4, check=True, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if len(report.stdout) > MIB:
        raise ValueError("oversized GPU report")
    return parse(method, report.stdout.decode("utf-8-sig"))


@dataclass(frozen=True, slots=True)
class Sample:
    method: str
    free_mb: int | None
    diagnostics: str


class Detector:
    """Single worker; cache successes, fail over on errors, retry higher priorities periodically."""

    def __init__(self, reader: Callable[[str], int] = read_sensor) -> None:
        self.reader = reader
        self.selected: str | None = None
        self.retry = 0.0
        self.detail = "not probed"

    def sample(self, *, refresh: bool = False) -> Sample:
        now = monotonic()
        full = refresh or now >= self.retry
        if not full and not self.selected:
            return Sample("process_only", None, self.detail)
        first = self.selected
        order = ORDER if full else (first, *(x for x in ORDER if x != first))
        notes = []
        for name in order:
            if name is None:
                continue
            try:
                value = _count(self.reader(name))
            except Exception as error:
                # Never log raw subprocess output, exception messages or paths.
                notes.append(f"{name}: {type(error).__name__}")
                continue
            if full or first != name:
                self.retry = now + 300
                self.detail = "; ".join([*notes, f"{name}: OK"])
            self.selected = name
            return Sample(name, value, self.detail)
        self.selected = None
        self.retry = now + 60
        self.detail = "; ".join(notes)
        LOG.info("VRAM telemetry unavailable: %s", self.detail)
        return Sample("process_only", None, self.detail)
