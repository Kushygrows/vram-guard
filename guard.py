"""One cancellable, serial poller per plugin registration."""
from __future__ import annotations

from contextvars import copy_context
from dataclasses import replace
import logging
from threading import Event, Lock, RLock, Thread, current_thread
from time import monotonic
from typing import Callable

from .runtime import Reading, Router
from .sensors import Detector, Sample, engines
from .settings import Settings

LOG = logging.getLogger("vram-guard")
Scan = Callable[[Settings], tuple[str, ...]]


class Guard:
    def __init__(self, settings: Settings, *, router: Router | None = None,
                 detector: Detector | None = None, scan: Scan = engines,
                 clock: Callable[[], float] = monotonic) -> None:
        self.settings = settings
        self.router = router or Router()
        self.detector = detector or Detector()
        self.scan = scan
        self.clock = clock
        self.lock = RLock()
        self.sampling = Lock()
        self.wake = Event()
        self.worker: Thread | None = None
        self.closed = False
        self.pending = False
        self.active: dict[str, int] = {}
        self.unpaired = False
        self.revision = 0
        self.candidate: tuple[Reading, float] | None = None
        self.next_allowed = 0.0
        self.summary = "not sampled"
        self.phase = "waiting for first check" if settings.enabled else "disabled"
        self.last_action = "none"

    def start(self) -> None:
        with self.lock:
            if self.closed or not self.settings.enabled or (self.worker and self.worker.is_alive()):
                return
            # Preserve Hermes's profile scope, not a later global environment lookup.
            context = copy_context()
            self.worker = Thread(target=context.run, args=(self._loop,), daemon=True,
                                 name="vram-guard:poll")
            self.worker.start()

    def _loop(self) -> None:
        while True:
            with self.lock:
                if self.closed:
                    return
                self.wake.clear()
                settings = self.settings
            if settings.enabled:
                self.poll()
            self.wake.wait(settings.check_interval_seconds if settings.enabled else None)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            self._invalidate()
            self.phase = "stopped"
            thread = self.worker
            self.wake.set()
        if thread and thread.is_alive() and thread is not current_thread():
            thread.join(timeout=2)

    def _invalidate(self) -> None:
        self.revision += 1
        self.candidate = None

    def set_enabled(self, enabled: bool) -> None:
        with self.lock:
            if self.closed:
                return
            if enabled != self.settings.enabled:
                self.settings = replace(self.settings, enabled=enabled)
                self._invalidate()
                self.phase = "waiting for first check" if enabled else "disabled"
                self.wake.set()
            if enabled:
                self.start()

    def add(self, name: str) -> bool:
        with self.lock:
            updated = self.settings.add(name)
            if updated is self.settings or self.closed:
                return False
            self.settings = updated
            self._invalidate()
            self.wake.set()
            return True

    def begin(self, *, provider: str = "", base_url: str = "", api_request_id: str = "",
              **_: object) -> None:
        # Observe only correlation IDs. No request payloads, credentials or prompts.
        local = isinstance(provider, str) and provider.lower() in ("llamacpp", "llama.cpp", "llama-cpp")
        loopback = isinstance(base_url, str) and base_url.startswith(("http://127.0.0.1:", "http://localhost:"))
        if not local and not loopback:
            return
        with self.lock:
            self._invalidate()
            if (not isinstance(api_request_id, str) or not 0 < len(api_request_id) <= 256
                    or len(self.active) >= 4096):
                self.unpaired = True
            else:
                self.active[api_request_id] = self.active.get(api_request_id, 0) + 1

    def end(self, *, api_request_id: str = "", **_: object) -> None:
        with self.lock:
            if isinstance(api_request_id, str) and api_request_id in self.active:
                self.active[api_request_id] -= 1
                if not self.active[api_request_id]:
                    del self.active[api_request_id]
                self._invalidate()

    def _phase(self, phase: str, *, warning: bool = False) -> None:
        if self.phase != phase:
            self.phase = phase
            if warning:
                LOG.warning("VRAM Guard: %s", phase)
            elif self.settings.notify:
                LOG.info("VRAM Guard: %s", phase)

    def _sample(self, s: Settings, *, refresh: bool = False) -> tuple[Sample, tuple[str, ...]]:
        if s.mode == "process_only" and not refresh:
            gpu = Sample("process_only", None, "GPU probing disabled by mode")
        else:
            gpu = self.detector.sample(refresh=refresh)
        return gpu, (() if s.mode == "vram_only" else self.scan(s))

    @staticmethod
    def _describe(gpu: Sample, names: tuple[str, ...]) -> str:
        free = "unknown" if gpu.free_mb is None else f"{gpu.free_mb} MiB"
        return f"sensor={gpu.method}; free={free}; matched={', '.join(names) or 'none'}"

    def status(self) -> str:
        with self.lock:
            s = self.settings
            remaining = max(0, int(self.next_allowed - self.clock()))
            return (f"VRAM Guard {'ON' if s.enabled and not self.closed else 'OFF'} | {s.mode} | {self.phase}\n"
                    f"{self.summary}\nthreshold={s.vram_free_threshold_mb} MiB; "
                    f"interval={s.check_interval_seconds}s; "
                    f"cooldown remaining={remaining}s; last unload={self.last_action}\n"
                    f"watch: {', '.join(s.processes)}")

    def doctor(self) -> str:
        # Never POST, toggle, start a model or feed a diagnostic read into the idle counter.
        if not self.sampling.acquire(timeout=1):
            return self.status() + "\nProbe in progress; retry doctor shortly."
        try:
            with self.lock:
                s = self.settings
            gpu, names = self._sample(s, refresh=True)
            state = self.router.inspect().state
            return (self.status() + "\nRead-only diagnostic: " + self._describe(gpu, names)
                    + f"\n{gpu.diagnostics}\nManaged router: {state}")
        except Exception as error:
            return f"Diagnostic unavailable ({type(error).__name__}); no unload requested."
        finally:
            self.sampling.release()

    def poll(self) -> None:
        with self.sampling:
            with self.lock:
                if self.closed or not self.settings.enabled:
                    return
                s, rev = self.settings, self.revision
            try:
                self._check(s, rev)
            except Exception as error:
                with self.lock:
                    self.candidate = None
                    if rev == self.revision:
                        self._phase(f"probe failed ({type(error).__name__}); deferred", warning=True)

    def _check(self, s: Settings, rev: int) -> None:
        gpu, names = self._sample(s)
        low = (s.mode != "process_only" and gpu.free_mb is not None
               and gpu.free_mb < s.vram_free_threshold_mb)
        with self.lock:
            if self.revision != rev:
                return
            self.summary = self._describe(gpu, names)
            if not names and not low and not self.pending:
                self.candidate = None
                if s.mode == "vram_only" and gpu.free_mb is None:
                    self._phase("VRAM unavailable; deferred", warning=True)
                else:
                    self._phase("clear; reload on demand")
                return
            if self.active or self.unpaired:
                self.candidate = None
                self._phase("unpaired request; reload plugin" if self.unpaired else "waiting for local request",
                            warning=self.unpaired)
                return
            if self.clock() < self.next_allowed and not self.pending:
                self.candidate = None
                self._phase("cooldown")
                return

        current = self.router.inspect()
        with self.lock:
            if self.revision != rev:
                return
            if self.pending and current.state == "no resident":
                self.pending = False
                self.last_action = "confirmed no resident"
                self._phase(self.last_action)
                return
            if self.pending and current.state in ("idle", "busy"):
                self.pending = False
                self.last_action = "not confirmed; resident present"
            if current.state != "idle":
                self.candidate = None
                self._phase(current.state, warning=current.state not in ("busy", "no resident", "no owned router"))
                return
            if not (names or low) or self.clock() < self.next_allowed:
                self.candidate = None
                self._phase("cooldown" if names or low else "clear; reload on demand")
                return
            now = self.clock()
            if not self.candidate or self.candidate[0] != current:
                self.candidate = current, now
                self._phase("waiting for stable idle")
                return
            if now - self.candidate[1] < s.check_interval_seconds:
                return
            self.candidate = None

        # A generation may have finished and returned memory during the first
        # router probe. Refresh pressure *before* the final slots/queue check.
        if low:
            fresh = self.detector.sample()
            low = fresh.free_mb is not None and fresh.free_mb < s.vram_free_threshold_mb
            with self.lock:
                if self.revision != rev:
                    return
                self.summary = self._describe(fresh, names)
                if not low and not names:
                    self._phase("pressure no longer confirmed; deferred")
                    return

        def commit(send: Callable[[], str]) -> str:
            # An editor may have exited during the router reads. Never hold the
            # request gate across sensor work or the wait for generation to end.
            if not low and not self.scan(s):
                return "cancelled"
            with self.lock:
                if (rev != self.revision or self.active or self.unpaired or self.closed
                        or not self.settings.enabled or self.clock() < self.next_allowed):
                    return "cancelled"
                # Serialize the final POST with local starts and /off. Rate-limit
                # even ambiguous transport failures; a timeout may have committed.
                self.next_allowed = self.clock() + s.cooldown_minutes * 60
                self.last_action = "attempted; unverified"
                return send()

        result = self.router.release(current, commit)
        with self.lock:
            if result not in ("cancelled", "activity or residency changed"):
                self.last_action = result
                self.pending = result == "pending"
            if rev == self.revision:
                self._phase(result, warning=result not in ("pending", "unloaded", "cancelled",
                                                           "activity or residency changed"))
