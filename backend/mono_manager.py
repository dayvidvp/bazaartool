"""Async subprocess lifecycle and status tracking for Frida/Mono memory capture.

Status model and log-marker semantics adapted from hearn1/bazaar_coach
``capture_status.py`` (MIT).
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import subprocess
import sys
import time
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)

STATUS_META: dict[str, tuple[str, str]] = {
    "disabled": ("info", "Memory uit"),
    "frida_missing": ("warn", "Frida niet geïnstalleerd"),
    "starting": ("info", "Memory starten..."),
    "waiting_for_game": ("info", "Wacht op The Bazaar..."),
    "attaching": ("info", "Koppelen aan spel..."),
    "hooks_active": ("good", "Direct Memory actief"),
    "hooks_unresolved": ("warn", "Hooks niet gevonden"),
    "not_running": ("bad", "Capture gestopt"),
}


STREAM_LIMIT_BYTES = 16 * 1024 * 1024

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
    ) -> None:
        self.loop = loop
        self.on_snapshot = on_snapshot
        self.on_status_change = on_status_change
        self.on_combat_sim = on_combat_sim
        self.enabled = bool(enabled)
        self.process_name = process_name
        self.frida_available = is_frida_available()

        self.state: str = (
            "disabled"
            if not self.enabled
            else ("starting" if self.frida_available else "frida_missing")
        )
        self.detail: str = ""
        self.hooked_count: int = 0
        self.snapshots_received: int = 0
        self.last_snapshot_at: float = 0.0
        self.updated_at: float = time.time()

        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[Any] | None = None
        self._stderr_task: asyncio.Task[Any] | None = None
        self._stopping: bool = False

    def is_live(self) -> bool:
        if not self.enabled or self.state != "hooks_active" or self.snapshots_received <= 0:
            return False
        if self._proc is not None and self._proc.returncode is not None:
            return False
        return True

    def get_status(self) -> dict[str, Any]:
        level, label = STATUS_META.get(self.state, ("info", self.state))
        return {
            "enabled": self.enabled,
            "frida_available": self.frida_available,
            "state": self.state,
            "level": level,
            "label": label,
            "detail": self.detail,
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
    ) -> None:
        self.state = state
        self.detail = detail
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
            hooked = frame.get("hooked_count")
            hooked_val = int(hooked) if hooked is not None else None
            if new_state in ("waiting_for_game", "not_running", "disabled", "frida_missing"):
                hooked_val = 0
            self._set_state(new_state, new_detail, hooked_count=hooked_val)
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
            elif level == "warn":
                logger.info("[MonoWorker] %s", msg)
            else:
                logger.debug("[MonoWorker] %s", msg)
            return "log"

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
            self._set_state("not_running", f"Start mislukt: {exc}", hooked_count=0)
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
                self._set_state("not_running", f"Worker gestopt (code {code})", hooked_count=0)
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
                if text:
                    logger.debug("[MonoWorker stderr] %s", text)
        except asyncio.CancelledError:
            return
        except Exception:
            pass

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
                logger.warning("Mono worker stopte niet binnen %.0fs; wordt beëindigd", GRACEFUL_STOP_TIMEOUT_S)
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

        for task in (self._reader_task, self._stderr_task):
            if task is not None and not task.done():
                task.cancel()
        self._reader_task = None
        self._stderr_task = None

        if not self.enabled:
            self._set_state("disabled", "", hooked_count=0)
        elif self.frida_available:
            self._set_state("not_running", "Gestopt", hooked_count=0)

    async def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if self.enabled:
            await self.start()
        else:
            await self.stop()
            self._set_state("disabled", "", hooked_count=0)
        await self.on_status_change()
