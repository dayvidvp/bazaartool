"""Freeze-diagnose: periodieke health-samples en events naar ``logs/health.log``.

Elke regel is één JSON-object (JSON-lines). Iedere regel wordt met
``flush()`` + ``os.fsync()`` weggeschreven, zodat de log een harde reset of
stroomuitval overleeft. Bij herstart wordt niets gewist; rotatie gebeurt
alleen op grootte.

Procesgeheugen, handles, systeemgeheugen en game-hangs worden via ``ctypes``
op de Win32-API gelezen (geen psutil). Op andere platformen leveren die
metingen ``None`` op.
"""

from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

SAMPLE_INTERVAL_S = 15.0
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 5
EVENTS_PER_MINUTE = 30

MB = 1024 * 1024

# Drempels in MB (zie HOME-174).
THRESHOLDS_PRIVATE_MB: dict[str, float] = {
    "backend": 1536.0,
    "worker": 500.0,
    "game": 10240.0,
}
MIN_AVAIL_RAM_MB = 2048.0
GROWTH_WINDOW_S = 600.0
GROWTH_LIMIT_MB = 200.0

GAME_PROCESS_NAME = "TheBazaar.exe"


# --------------------------------------------------------------------------- #
# Bestanden
# --------------------------------------------------------------------------- #


def rotate_file(path: Path, backups: int) -> None:
    """Schuif ``path`` door naar ``path.1`` … ``path.<backups>`` (oudste valt weg)."""
    path = Path(path)
    if backups <= 0 or not path.exists():
        return
    for i in range(backups - 1, 0, -1):
        src = path.with_name(f"{path.name}.{i}")
        if src.exists():
            src.replace(path.with_name(f"{path.name}.{i + 1}"))
    path.replace(path.with_name(f"{path.name}.1"))


class RateLimiter:
    """Glijdend venster: max ``limit`` toelatingen per ``window_s`` seconden."""

    def __init__(self, limit: int, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._times: collections.deque[float] = collections.deque()
        self.dropped = 0

    def allow(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        while self._times and now - self._times[0] >= self.window_s:
            self._times.popleft()
        if len(self._times) >= self.limit:
            self.dropped += 1
            return False
        self._times.append(now)
        return True

    def take_dropped(self) -> int:
        n, self.dropped = self.dropped, 0
        return n


class HealthLog:
    """Append-only JSON-lines log met fsync per regel en rotatie op grootte."""

    def __init__(
        self,
        path: Path,
        max_bytes: int = MAX_LOG_BYTES,
        backups: int = LOG_BACKUPS,
        events_per_minute: int = EVENTS_PER_MINUTE,
    ) -> None:
        self.path = Path(path)
        self.max_bytes = max_bytes
        self.backups = backups
        self._lock = threading.Lock()
        self._limiters: dict[str, RateLimiter] = {}
        self._events_per_minute = events_per_minute

    def write(self, record: dict[str, Any]) -> bool:
        """Schrijf één regel. Geeft ``False`` bij een fout (gooit nooit)."""
        try:
            line = format_line(record)
            data = (line + "\n").encode("utf-8")
            with self._lock:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    size = self.path.stat().st_size
                except FileNotFoundError:
                    size = 0
                if size and size + len(data) > self.max_bytes:
                    rotate_file(self.path, self.backups)
                with open(self.path, "ab") as fh:
                    fh.write(data)
                    fh.flush()
                    os.fsync(fh.fileno())
            return True
        except Exception as exc:  # noqa: BLE001 - diagnose mag de app nooit breken
            logger.debug("health.log schrijven mislukt: %s", exc)
            return False

    def event(self, source: str, msg: str, limiter: str = "event", **fields: Any) -> bool:
        """Rate-limited event-regel (max ``events_per_minute`` per limiter)."""
        rl = self._limiters.get(limiter)
        if rl is None:
            rl = self._limiters[limiter] = RateLimiter(self._events_per_minute)
        if not rl.allow():
            return False
        record: dict[str, Any] = {"type": "event", "source": source, "msg": msg[:2000]}
        record.update(fields)
        dropped = rl.take_dropped()
        if dropped:
            record["dropped_before"] = dropped
        return self.write(record)

    def client(self, data: dict[str, Any]) -> bool:
        rl = self._limiters.get("client")
        if rl is None:
            rl = self._limiters["client"] = RateLimiter(self._events_per_minute)
        if not rl.allow():
            return False
        return self.write({"type": "client", "data": data})


def format_line(record: dict[str, Any]) -> str:
    """Eén JSON-regel; ``ts`` (lokale ISO-tijd met offset) staat altijd vooraan."""
    out: dict[str, Any] = {"ts": datetime.now().astimezone().isoformat(timespec="milliseconds")}
    out.update({k: v for k, v in record.items() if k != "ts"})
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=str)


# --------------------------------------------------------------------------- #
# Win32-metingen
# --------------------------------------------------------------------------- #

_IS_WIN = sys.platform == "win32"

if _IS_WIN:
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _u32 = ctypes.WinDLL("user32", use_last_error=True)

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TH32CS_SNAPPROCESS = 0x00000002
    STILL_ACTIVE = 259
    GW_OWNER = 4
    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

    class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
            ("PrivateUsage", ctypes.c_size_t),
        ]

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_ulonglong),
            ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong),
            ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong),
            ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]

    class PERFORMANCE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("CommitTotal", ctypes.c_size_t),
            ("CommitLimit", ctypes.c_size_t),
            ("CommitPeak", ctypes.c_size_t),
            ("PhysicalTotal", ctypes.c_size_t),
            ("PhysicalAvailable", ctypes.c_size_t),
            ("SystemCache", ctypes.c_size_t),
            ("KernelTotal", ctypes.c_size_t),
            ("KernelPaged", ctypes.c_size_t),
            ("KernelNonpaged", ctypes.c_size_t),
            ("PageSize", ctypes.c_size_t),
            ("HandleCount", wintypes.DWORD),
            ("ProcessCount", wintypes.DWORD),
            ("ThreadCount", wintypes.DWORD),
        ]

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    _k32.K32GetPerformanceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _k32.GlobalMemoryStatusEx.argtypes = [ctypes.c_void_p]
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    _k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    ]

    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _u32.EnumWindows.argtypes = [_WNDENUMPROC, wintypes.LPARAM]
    _u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _u32.IsWindowVisible.argtypes = [wintypes.HWND]
    _u32.IsWindow.argtypes = [wintypes.HWND]
    _u32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _u32.GetWindow.restype = wintypes.HWND
    _u32.IsHungAppWindow.argtypes = [wintypes.HWND]
    _u32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    _u32.FindWindowExW.restype = wintypes.HWND


def _mb(n: int | float) -> float:
    return round(float(n) / MB, 1)


def process_stats(pid: int | None) -> dict[str, Any] | None:
    """Private bytes, working set en handle count van één proces (MB)."""
    if not _IS_WIN or not pid:
        return None
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return None
    try:
        code = wintypes.DWORD()
        if _k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != STILL_ACTIVE:
            return None
        pmc = PROCESS_MEMORY_COUNTERS_EX()
        pmc.cb = ctypes.sizeof(pmc)
        out: dict[str, Any] = {"pid": int(pid)}
        if _k32.K32GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            out["private_mb"] = _mb(pmc.PrivateUsage)
            out["ws_mb"] = _mb(pmc.WorkingSetSize)
        handles = wintypes.DWORD()
        if _k32.GetProcessHandleCount(h, ctypes.byref(handles)):
            out["handles"] = int(handles.value)
        return out
    finally:
        _k32.CloseHandle(h)


def process_image_name(pid: int | None) -> str:
    if not _IS_WIN or not pid:
        return ""
    h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        _k32.CloseHandle(h)


def system_stats() -> dict[str, Any] | None:
    """Beschikbaar/totaal RAM en commit charge/limit (MB)."""
    if not _IS_WIN:
        return None
    out: dict[str, Any] = {}
    ms = MEMORYSTATUSEX()
    ms.dwLength = ctypes.sizeof(ms)
    if _k32.GlobalMemoryStatusEx(ctypes.byref(ms)):
        out["avail_mb"] = _mb(ms.ullAvailPhys)
        out["total_mb"] = _mb(ms.ullTotalPhys)
        out["load_pct"] = int(ms.dwMemoryLoad)
    pi = PERFORMANCE_INFORMATION()
    pi.cb = ctypes.sizeof(pi)
    if _k32.K32GetPerformanceInfo(ctypes.byref(pi), pi.cb):
        page = int(pi.PageSize)
        out["commit_mb"] = _mb(pi.CommitTotal * page)
        out["commit_limit_mb"] = _mb(pi.CommitLimit * page)
        out["handles"] = int(pi.HandleCount)
    return out or None


def process_table() -> dict[int, tuple[int, str]]:
    """``pid -> (parent_pid, exe-naam)`` via één Toolhelp-snapshot (~5 ms; niet per sample)."""
    if not _IS_WIN:
        return {}
    snap = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == INVALID_HANDLE_VALUE:
        return {}
    out: dict[int, tuple[int, str]] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        ok = _k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile)
            ok = _k32.Process32NextW(snap, ctypes.byref(entry))
        return out
    finally:
        _k32.CloseHandle(snap)


def find_process_pid(exe_name: str) -> int | None:
    """Eerste PID met deze exe-naam (hoofdletterongevoelig)."""
    target = exe_name.lower()
    for pid, (_ppid, exe) in process_table().items():
        if exe.lower() == target:
            return pid
    return None


def _is_python(exe: str) -> bool:
    return exe.lower().startswith("python")


def resolve_python_pid(pid: int | None, table: dict[int, tuple[int, str]] | None = None) -> int | None:
    """Een venv-``python.exe`` op Windows is een launcher-stub die de echte
    interpreter als kind start. Geef dat Python-kind terug als het bestaat."""
    if not pid:
        return pid
    table = process_table() if table is None else table
    for child, (ppid, exe) in table.items():
        if ppid == pid and _is_python(exe) and _is_python(table.get(pid, (0, ""))[1]):
            return child
    return pid


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def find_main_window(pid: int) -> int | None:
    """Zichtbaar top-level venster zonder owner van ``pid``."""
    if not _IS_WIN or not pid:
        return None
    found: list[int] = []

    def _cb(hwnd: int, _lparam: int) -> bool:
        if _window_pid(hwnd) == pid and _u32.IsWindowVisible(hwnd) and not _u32.GetWindow(hwnd, GW_OWNER):
            found.append(int(hwnd))
            return False
        return True

    _u32.EnumWindows(_WNDENUMPROC(_cb), 0)
    return found[0] if found else None


def find_unity_window(exe_name: str) -> tuple[int, int] | None:
    """(hwnd, pid) van een ``UnityWndClass``-venster van ``exe_name``; < 1 ms."""
    if not _IS_WIN:
        return None
    target = exe_name.lower()
    hwnd = None
    for _ in range(32):
        hwnd = _u32.FindWindowExW(None, hwnd, "UnityWndClass", None)
        if not hwnd:
            return None
        pid = _window_pid(hwnd)
        if process_image_name(pid).lower() == target:
            return int(hwnd), pid
    return None


GAME_FULL_SCAN_EVERY = 20
"""Zonder Unity-venster: volledige processcan maar 1 op 20 samples (~1x per 5 min)."""


class Win32Probe:
    """Alle OS-metingen; cachet PID's en het game-venster zodat een sample < 5 ms blijft."""

    def __init__(self, game_name: str = GAME_PROCESS_NAME) -> None:
        self.game_name = game_name
        self._game_pid: int | None = None
        self._game_hwnd: int | None = None
        self._game_misses = 0
        self._resolved: dict[int, int] = {}

    def process(self, pid: int | None) -> dict[str, Any] | None:
        return process_stats(pid)

    def python_process(self, pid: int | None) -> dict[str, Any] | None:
        """Als ``process``, maar volgt een venv-launcher naar de echte interpreter."""
        if not pid:
            return None
        real = self._resolved.get(pid)
        if real is None:
            real = resolve_python_pid(pid) or pid
            if len(self._resolved) > 16:
                self._resolved.clear()
            self._resolved[pid] = real
        stats = process_stats(real)
        if stats is None and real != pid:
            self._resolved.pop(pid, None)
        return stats

    def system(self) -> dict[str, Any] | None:
        return system_stats()

    def _locate_game(self) -> None:
        self._game_hwnd = None
        self._game_pid = None
        found = find_unity_window(self.game_name)
        if found:
            self._game_hwnd, self._game_pid = found
            self._game_misses = 0
            return
        self._game_misses += 1
        if self._game_misses % GAME_FULL_SCAN_EVERY == 1:
            self._game_pid = find_process_pid(self.game_name)

    def game(self) -> tuple[dict[str, Any] | None, bool | None]:
        """(processtats, hung) van het spel; ``(None, None)`` als het niet draait."""
        stats = process_stats(self._game_pid) if self._game_pid else None
        if stats is None:
            self._locate_game()
            stats = process_stats(self._game_pid) if self._game_pid else None
        if stats is None:
            self._game_pid = None
            return None, None
        hwnd = self._game_hwnd
        if not hwnd or not _u32.IsWindow(hwnd) or _window_pid(hwnd) != self._game_pid:
            hwnd = self._game_hwnd = find_main_window(self._game_pid)
        hung = bool(_u32.IsHungAppWindow(hwnd)) if hwnd else None
        return stats, hung


# --------------------------------------------------------------------------- #
# Drempels
# --------------------------------------------------------------------------- #


class ThresholdChecker:
    """Geeft WARN-records bij overschrijding; één melding per overgang (niet elke sample)."""

    def __init__(self) -> None:
        self._history: dict[str, collections.deque[tuple[float, float]]] = {}
        self._active: set[str] = set()

    def check(self, sample: dict[str, Any], now: float | None = None) -> list[dict[str, Any]]:
        now = time.monotonic() if now is None else now
        hits: dict[str, dict[str, Any]] = {}
        procs = sample.get("procs") or {}
        for name, stats in procs.items():
            if not isinstance(stats, dict) or stats.get("private_mb") is None:
                continue
            priv = float(stats["private_mb"])
            limit = THRESHOLDS_PRIVATE_MB.get(name)
            if limit is not None and priv > limit:
                hits[f"{name}_private"] = {
                    "msg": f"{name}: private bytes {priv:.0f} MB > {limit:.0f} MB",
                    "proc": name,
                    "value_mb": priv,
                    "limit_mb": limit,
                }
            key = f"{name}:{stats.get('pid')}"
            hist = self._history.setdefault(key, collections.deque())
            hist.append((now, priv))
            while hist and now - hist[0][0] > GROWTH_WINDOW_S:
                hist.popleft()
            growth = priv - min(v for _, v in hist)
            if growth > GROWTH_LIMIT_MB:
                hits[f"{name}_growth"] = {
                    "msg": f"{name}: groei {growth:.0f} MB in {GROWTH_WINDOW_S / 60:.0f} min",
                    "proc": name,
                    "growth_mb": round(growth, 1),
                }
        live_keys = {f"{n}:{(s or {}).get('pid')}" for n, s in procs.items() if isinstance(s, dict)}
        for key in list(self._history):
            if key not in live_keys:
                del self._history[key]
        avail = (sample.get("sys") or {}).get("avail_mb")
        if avail is not None and float(avail) < MIN_AVAIL_RAM_MB:
            hits["low_ram"] = {
                "msg": f"weinig vrij RAM: {float(avail):.0f} MB < {MIN_AVAIL_RAM_MB:.0f} MB",
                "value_mb": float(avail),
            }

        warns = [
            {"type": "warn", "code": code, **info}
            for code, info in hits.items()
            if code not in self._active
        ]
        self._active = set(hits)
        return warns


# --------------------------------------------------------------------------- #
# Monitor
# --------------------------------------------------------------------------- #


class HealthMonitor:
    """Schrijft elke ``interval`` seconden een sample-regel naar de health-log."""

    def __init__(
        self,
        log: HealthLog,
        app_counters: Callable[[], dict[str, Any]] | None = None,
        worker_pid: Callable[[], int | None] | None = None,
        interval: float = SAMPLE_INTERVAL_S,
        probe: Any = None,
        overlay_pid: int | None = None,
    ) -> None:
        self.log = log
        self.app_counters = app_counters or (lambda: {})
        self.worker_pid = worker_pid or (lambda: None)
        self.interval = interval
        self.probe = probe if probe is not None else Win32Probe()
        self.overlay_pid = overlay_pid if overlay_pid is not None else detect_overlay_pid()
        self.thresholds = ThresholdChecker()
        self.started_at = time.monotonic()
        self._game_hung = False
        self._task: asyncio.Task[Any] | None = None
        self.samples_written = 0

    def collect(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        app = self.app_counters() or {}
        procs: dict[str, Any] = {
            "backend": self.probe.process(os.getpid()),
            "worker": self.probe.python_process(self.worker_pid()),
            "overlay": self.probe.process(self.overlay_pid) if self.overlay_pid else None,
        }
        game_stats, hung = self.probe.game()
        procs["game"] = game_stats
        sample: dict[str, Any] = {
            "type": "sample",
            "uptime_s": round(time.monotonic() - self.started_at, 1),
            "procs": procs,
            "sys": self.probe.system(),
            "game_hung": hung,
            "app": app,
        }
        sample["sample_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return sample

    def sample_once(self) -> dict[str, Any] | None:
        """Eén sample + eventuele WARN-regels. Gooit nooit."""
        try:
            sample = self.collect()
        except Exception as exc:  # noqa: BLE001
            self.log.write({"type": "error", "msg": f"sampler fout: {exc!r}"})
            return None
        self.log.write(sample)
        self.samples_written += 1
        try:
            warns = self.thresholds.check(sample)
            hung = bool(sample.get("game_hung"))
            if hung and not self._game_hung:
                app = sample.get("app") or {}
                warns.append({
                    "type": "warn",
                    "code": "game_hung",
                    "msg": "spel reageert niet (IsHungAppWindow)",
                    "mono_state": app.get("mono_state"),
                    "mono_hooked": bool(app.get("mono_hooked")),
                })
            elif not hung and self._game_hung:
                self.log.write({"type": "event", "source": "game", "msg": "spel reageert weer"})
            self._game_hung = hung
            for w in warns:
                self.log.write(w)
        except Exception as exc:  # noqa: BLE001
            self.log.write({"type": "error", "msg": f"drempelcontrole fout: {exc!r}"})
        return sample

    async def run(self) -> None:
        while True:
            try:
                # Off-loop: fsync en Win32-calls mogen de event loop nooit ophouden.
                await asyncio.to_thread(self.sample_once)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.debug("HealthMonitor fout: %s", exc)
            await asyncio.sleep(self.interval)

    def start(self, **info: Any) -> None:
        self.log.write({"type": "start", "pid": os.getpid(), "overlay_pid": self.overlay_pid, **info})
        self._task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._task = None
        self.log.write({"type": "stop", "uptime_s": round(time.monotonic() - self.started_at, 1)})


def detect_overlay_pid() -> int | None:
    """PID van de overlay (backend draait als subprocess van ``backend.overlay``).

    Tussen beide kan een venv-launcher-stub (~1 MB) zitten; van ouder en
    grootouder (als die Python zijn) nemen we degene met het meeste geheugen.
    """
    try:
        ppid = os.getppid()
        table = process_table()
        candidates = [ppid]
        parent = table.get(ppid)
        if parent and _is_python(parent[1]) and _is_python(table.get(parent[0], (0, ""))[1]):
            candidates.append(parent[0])
        best, best_mb = None, -1.0
        for pid in candidates:
            if not _is_python(table.get(pid, (0, ""))[1]):
                continue
            mb = float((process_stats(pid) or {}).get("private_mb") or 0.0)
            if mb > best_mb:
                best, best_mb = pid, mb
        return best
    except Exception:  # noqa: BLE001
        return None
