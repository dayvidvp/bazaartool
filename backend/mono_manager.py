"""Async subprocess lifecycle and status tracking for Frida/Mono memory capture.

Status model and log-marker semantics adapted from hearn1/bazaar_coach
``capture_status.py`` (MIT).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import subprocess
import sys
import time
from typing import Any, Callable, Coroutine

from .i18n import NL, tr

logger = logging.getLogger(__name__)

# state -> (level, i18n-key van het label); het label wordt pas bij get_status()
# vertaald, zodat een taalwissel direct doorwerkt.
STATUS_META: dict[str, tuple[str, str]] = {
    "disabled": ("info", "mono.status.disabled"),
    "frida_missing": ("warn", "mono.status.frida_missing"),
    "starting": ("info", "mono.status.starting"),
    "waiting_for_game": ("info", "mono.status.waiting_for_game"),
    "attaching": ("info", "mono.status.attaching"),
    "hooks_active": ("good", "mono.status.hooks_active"),
    "hooks_unresolved": ("warn", "mono.status.hooks_unresolved"),
    "not_running": ("bad", "mono.status.not_running"),
}


def status_label(state: str) -> tuple[str, str]:
    """Return (level, label in de actieve taal) voor een capture-state."""
    level, key = STATUS_META.get(state, ("info", ""))
    return level, (tr(key) if key else state)


STREAM_LIMIT_BYTES = 16 * 1024 * 1024

_STDERR_WARN_RE = re.compile(r"\b(WARNING|ERROR|CRITICAL|Traceback|Exception|Fatal)\b")
"""Worker-stderr-regels die als WARNING+ gelden (naar backend.log en health.log)."""

GRACEFUL_STOP_TIMEOUT_S = 6.0
"""Time the worker gets after stdin EOF to unload the agent and detach from
the game on its own. Killing it earlier leaves the agent injected without a
clean Mono thread detach, which can crash the game."""


def is_frida_available() -> bool:
    return importlib.util.find_spec("frida") is not None


class MonoCaptureManager:
    """Manages ``backend.mono_capture_worker`` and parses its NDJSON stream."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop | None,
        on_snapshot: Callable[[dict[str, Any]], Coroutine[Any, Any, None]],
        on_status_change: Callable[[], Coroutine[Any, Any, None]],
        enabled: bool = True,
        process_name: str = "TheBazaar.exe",
        on_combat_sim: Callable[[dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
        on_diag_event: Callable[..., Any] | None = None,
    ) -> None:
        self.loop = loop
        self.on_snapshot = on_snapshot
        self.on_status_change = on_status_change
        self.on_combat_sim = on_combat_sim
        # Freeze-diagnose (HOME-174): ``on_diag_event(source, msg, **fields)``
        # schrijft een rate-limited event-regel naar logs/health.log.
        self.on_diag_event = on_diag_event
        self.enabled = bool(enabled)
        self.process_name = process_name
        self.frida_available = is_frida_available()

        self.state: str = (
            "disabled"
            if not self.enabled
            else ("starting" if self.frida_available else "frida_missing")
        )
        self.detail: str = ""
        self.detail_key: str = ""
        self.detail_params: dict[str, Any] = {}
        self.hooked_count: int = 0
        self.snapshots_received: int = 0
        self.last_snapshot_at: float = 0.0
        self.updated_at: float = time.time()

        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[Any] | None = None
        self._stderr_task: asyncio.Task[Any] | None = None
        self._stopping: bool = False
        # Fases die de worker tijdens het stoppen meldt: (naam, ms sinds stopvraag).
        self._stop_phases: list[tuple[str, int]] = []

    @property
    def worker_pid(self) -> int | None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return None
        return proc.pid

    def _diag(self, source: str, msg: str, **fields: Any) -> None:
        if self.on_diag_event is None:
            return
        try:
            self.on_diag_event(source, msg, **fields)
        except Exception:  # noqa: BLE001 - diagnose mag capture nooit breken
            pass

    def is_live(self) -> bool:
        if not self.enabled or self.state != "hooks_active" or self.snapshots_received <= 0:
            return False
        if self._proc is not None and self._proc.returncode is not None:
            return False
        return True

    def get_status(self) -> dict[str, Any]:
        level, label = status_label(self.state)
        detail = self.detail
        if self.detail_key and self.detail_key in NL:
            detail = tr(self.detail_key, **self.detail_params)
        return {
            "enabled": self.enabled,
            "frida_available": self.frida_available,
            "state": self.state,
            "level": level,
            "label": label,
            "detail": detail,
            "hooked_count": self.hooked_count,
            "snapshots_received": self.snapshots_received,
            "last_snapshot_at": self.last_snapshot_at,
            "updated_at": self.updated_at,
            "is_live": self.is_live(),
        }

    def _set_state(
        self,
        state: str,
        detail: str = "",
        hooked_count: int | None = None,
        detail_key: str = "",
        detail_params: dict[str, Any] | None = None,
    ) -> None:
        self.state = state
        self.detail = detail
        self.detail_key = detail_key
        self.detail_params = dict(detail_params or {})
        if hooked_count is not None:
            self.hooked_count = hooked_count
        self.updated_at = time.time()

    def _schedule(self, coro: Coroutine[Any, Any, None]) -> None:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop and self.loop is not None:
            self.loop.create_task(coro)
        elif self.loop is not None and self.loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, self.loop)
        else:
            coro.close()

    def handle_ndjson_line(self, line: str) -> str | None:
        """Parse one NDJSON frame from worker stdout and dispatch callbacks."""
        raw = (line or "").strip()
        if not raw:
            return None
        try:
            frame = json.loads(raw)
        except json.JSONDecodeError:
            logger.debug("Onverwachte Mono stdout regel: %s", raw[:200])
            return None

        if not isinstance(frame, dict):
            return None

        kind = frame.get("kind")
        if kind == "status":
            new_state = str(frame.get("state") or "starting")
            new_detail = str(frame.get("detail") or "")
            new_key = str(frame.get("detail_key") or "")
            raw_params = frame.get("detail_params")
            new_params = raw_params if isinstance(raw_params, dict) else None
            hooked = frame.get("hooked_count")
            hooked_val = int(hooked) if hooked is not None else None
            if new_state in ("waiting_for_game", "not_running", "disabled", "frida_missing"):
                hooked_val = 0
            self._set_state(
                new_state,
                new_detail,
                hooked_count=hooked_val,
                detail_key=new_key,
                detail_params=new_params,
            )
            self._schedule(self.on_status_change())
            return "status"

        if kind == "snapshot":
            data = frame.get("data")
            if isinstance(data, dict):
                self.snapshots_received += 1
                self.last_snapshot_at = time.time()
                if self.state != "hooks_active":
                    self._set_state("hooks_active", "")
                self._schedule(self.on_snapshot(data))
                return "snapshot"
            return None

        if kind == "combat_sim":
            data = frame.get("data")
            if isinstance(data, dict):
                if self.state != "hooks_active":
                    self._set_state("hooks_active", "")
                if self.on_combat_sim is not None:
                    self._schedule(self.on_combat_sim(data))
                return "combat_sim"
            return None

        if kind == "log":
            level = str(frame.get("level") or "info")
            msg = str(frame.get("msg") or "")
            if level == "error":
                logger.warning("[MonoWorker] %s", msg)
                self._diag("mono_error", msg, mono_state=self.state)
            elif msg.startswith("CombatSim parsed"):
                logger.debug("[MonoWorker] %s", msg)
                self._diag("combat_parse", msg)
            elif level == "warn":
                logger.info("[MonoWorker] %s", msg)
            else:
                logger.debug("[MonoWorker] %s", msg)
            return "log"

        if kind == "stop_phase":
            phase = str(frame.get("phase") or "?")
            t_ms = int(frame.get("t_ms") or 0)
            previous = self._stop_phases[-1][1] if self._stop_phases else 0
            self._stop_phases.append((phase, t_ms))
            error = str(frame.get("error") or "")
            logger.info(
                "Mono stop-fase %s: +%d ms (totaal %d ms)%s",
                phase,
                t_ms - previous,
                t_ms,
                f", fout: {error}" if error else "",
            )
            return "stop_phase"

        if kind == "perf":
            data = frame.get("data")
            if isinstance(data, dict):
                self._diag("mono_perf", "trage hook", **{k: data.get(k) for k in ("stage", "hook", "hook_duration", "call_count", "status")})
                return "perf"
            return None

        return None

    async def start(self) -> None:
        self.frida_available = is_frida_available()
        if not self.enabled:
            self._set_state("disabled", "", hooked_count=0)
            return
        if not self.frida_available:
            self._set_state("frida_missing", "pip install frida", hooked_count=0)
            return
        if self._proc is not None and self._proc.returncode is None:
            return

        self._stopping = False
        self._stop_phases = []
        self._set_state("starting", "", hooked_count=0)

        cmd = [
            sys.executable,
            "-m",
            "backend.mono_capture_worker",
            "--process",
            self.process_name,
            "--wait",
            "--exit-on-stdin-eof",
        ]
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            # Snapshot/combat_sim lines can far exceed the 64 KB default.
            "limit": STREAM_LIMIT_BYTES,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        try:
            self._proc = await asyncio.create_subprocess_exec(*cmd, **kwargs)
        except Exception as exc:
            self._set_state(
                "not_running",
                f"Start mislukt: {exc}",
                hooked_count=0,
                detail_key="mono.detail.start_failed",
                detail_params={"error": str(exc)},
            )
            logger.exception("Kon mono_capture_worker niet starten: %s", exc)
            return

        self._reader_task = asyncio.create_task(self._read_stdout_loop())
        self._stderr_task = asyncio.create_task(self._read_stderr_loop())

    async def _read_stdout_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            while True:
                try:
                    line_bytes = await proc.stdout.readline()
                except ValueError as exc:
                    # Line longer than the stream limit: asyncio drops it, keep reading.
                    logger.warning("Mono worker regel te groot, overgeslagen: %s", exc)
                    continue
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace")
                self.handle_ndjson_line(line)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.debug("Mono stdout reader fout: %s", exc)
        finally:
            code = await proc.wait()
            if not self._stopping and self.enabled:
                self._set_state(
                    "not_running",
                    f"Worker gestopt (code {code})",
                    hooked_count=0,
                    detail_key="mono.detail.worker_stopped",
                    detail_params={"code": code},
                )
                await self.on_status_change()

    async def _read_stderr_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line_bytes = await proc.stderr.readline()
                if not line_bytes:
                    break
                text = line_bytes.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                if _STDERR_WARN_RE.search(text):
                    logger.warning("[MonoWorker stderr] %s", text)
                    self._diag("worker_stderr", text)
                else:
                    logger.debug("[MonoWorker stderr] %s", text)
        except asyncio.CancelledError:
            return
        except Exception:
            pass

    def _stop_timeout_diagnosis(self) -> str:
        """Zegt of de agent bij een time-out nog in het spel kan zitten."""
        names = [name for name, _ in self._stop_phases]
        last = names[-1] if names else "geen"
        if "detach_end" in names or "exit" in names:
            return f"agent al ontladen, alleen het proces hing (laatste fase: {last})"
        return f"agent mogelijk nog geïnjecteerd in het spel (laatste fase: {last})"

    async def stop(self) -> None:
        self._stopping = True
        proc = self._proc
        self._proc = None
        if proc is not None and proc.returncode is None:
            # 1) Ask the worker to exit (stdin EOF) and keep draining its
            #    stdout/stderr meanwhile, so it can never block on a full pipe
            #    while it unloads the agent and detaches from the game.
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=GRACEFUL_STOP_TIMEOUT_S)
            except asyncio.TimeoutError:
                logger.warning(
                    "Mono worker stopte niet binnen %.0fs; wordt beëindigd: %s",
                    GRACEFUL_STOP_TIMEOUT_S,
                    self._stop_timeout_diagnosis(),
                )
                # 2) Last resort only.
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except Exception:
                    try:
                        proc.kill()
                        await proc.wait()
                    except Exception:
                        pass
            except Exception:
                pass
            # De laatste stop-fases kunnen nog in de pipe zitten: eerst uitlezen.
            readers = [t for t in (self._reader_task, self._stderr_task) if t is not None]
            if readers:
                await asyncio.wait(readers, timeout=1.0)

        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
        self._reader_task = None
        self._stderr_task = None

        if not self.enabled:
            self._set_state("disabled", "", hooked_count=0)
        elif self.frida_available:
            self._set_state("not_running", "Gestopt", hooked_count=0, detail_key="mono.detail.stopped")

    async def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if self.enabled:
            await self.start()
        else:
            await self.stop()
            self._set_state("disabled", "", hooked_count=0)
        await self.on_status_change()
