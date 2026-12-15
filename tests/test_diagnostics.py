"""Tests voor de freeze-diagnose (HOME-174): health.log, drempels, rotatie."""

from __future__ import annotations

try:
    import _tmpdir  # noqa: F401
except ModuleNotFoundError:
    from tests import _tmpdir  # noqa: F401

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

from backend import diagnostics
from backend.diagnostics import (
    HealthLog,
    HealthMonitor,
    RateLimiter,
    ThresholdChecker,
    format_line,
    rotate_file,
)
from backend.mono_manager import MonoCaptureManager


class FakeProbe:
    def __init__(self, procs=None, sys_stats=None, game=(None, None), fail=False) -> None:
        self.procs = procs or {}
        self.sys_stats = sys_stats if sys_stats is not None else {"avail_mb": 16000.0}
        self.game_result = game
        self.fail = fail

    def process(self, pid):
        if self.fail:
            raise OSError("kapotte probe")
        return self.procs.get(pid)

    python_process = process

    def system(self):
        return self.sys_stats

    def game(self):
        return self.game_result


def _read_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class TestDiagnostics(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.path = self.dir / "health.log"

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_line_format_is_json_with_ts_first(self) -> None:
        line = format_line({"type": "sample", "ts": "overschreven", "x": "é"})
        self.assertNotIn("\n", line)
        obj = json.loads(line)
        self.assertEqual(list(obj)[0], "ts")
        self.assertNotEqual(obj["ts"], "overschreven")
        self.assertEqual(obj["type"], "sample")
        self.assertIn("é", line)

    def test_sample_line_contains_expected_fields(self) -> None:
        probe = FakeProbe(
            procs={os.getpid(): {"pid": os.getpid(), "private_mb": 400.0, "ws_mb": 300.0, "handles": 900}},
            game=({"pid": 42, "private_mb": 3000.0}, False),
        )
        log = HealthLog(self.path)
        mon = HealthMonitor(log, app_counters=lambda: {"ws_clients": 2}, probe=probe, overlay_pid=0)
        sample = mon.sample_once()
        self.assertIsNotNone(sample)
        lines = _read_lines(self.path)
        self.assertEqual(len(lines), 1)
        rec = lines[0]
        self.assertEqual(rec["type"], "sample")
        for key in ("ts", "uptime_s", "procs", "sys", "game_hung", "app", "sample_ms"):
            self.assertIn(key, rec)
        self.assertEqual(rec["procs"]["backend"]["private_mb"], 400.0)
        self.assertEqual(rec["procs"]["game"]["pid"], 42)
        self.assertEqual(rec["app"]["ws_clients"], 2)

    def test_thresholds_fire_once_per_transition(self) -> None:
        chk = ThresholdChecker()
        ok = {"procs": {"backend": {"pid": 1, "private_mb": 500.0}}, "sys": {"avail_mb": 8000.0}}
        self.assertEqual(chk.check(ok, now=0.0), [])
        bad = {
            "procs": {
                "backend": {"pid": 1, "private_mb": 1600.0},
                "worker": {"pid": 2, "private_mb": 600.0},
                "game": {"pid": 3, "private_mb": 11000.0},
            },
            "sys": {"avail_mb": 1000.0},
        }
        codes = {w["code"] for w in chk.check(bad, now=15.0)}
        self.assertIn("backend_private", codes)
        self.assertIn("worker_private", codes)
        self.assertIn("game_private", codes)
        self.assertIn("low_ram", codes)
        self.assertIn("backend_growth", codes)  # 500 -> 1600 binnen 10 min
        # Zelfde toestand opnieuw: geen herhaalde melding.
        self.assertEqual(chk.check(bad, now=30.0), [])

    def test_growth_window_expires(self) -> None:
        chk = ThresholdChecker()
        chk.check({"procs": {"worker": {"pid": 9, "private_mb": 100.0}}}, now=0.0)
        warns = chk.check({"procs": {"worker": {"pid": 9, "private_mb": 350.0}}}, now=700.0)
        self.assertEqual(warns, [])  # oude sample valt buiten het venster van 10 min
        warns = chk.check({"procs": {"worker": {"pid": 9, "private_mb": 560.0}}}, now=760.0)
        self.assertEqual({w["code"] for w in warns}, {"worker_private", "worker_growth"})

    def test_new_pid_resets_growth_history(self) -> None:
        chk = ThresholdChecker()
        chk.check({"procs": {"worker": {"pid": 1, "private_mb": 10.0}}}, now=0.0)
        warns = chk.check({"procs": {"worker": {"pid": 2, "private_mb": 300.0}}}, now=15.0)
        self.assertEqual(warns, [])

    def test_game_hung_transition_writes_warn_with_mono_status(self) -> None:
        probe = FakeProbe(game=({"pid": 5, "private_mb": 100.0}, True))
        log = HealthLog(self.path)
        mon = HealthMonitor(
            log,
            app_counters=lambda: {"mono_state": "hooks_active", "mono_hooked": 7},
            probe=probe,
            overlay_pid=0,
        )
        mon.sample_once()
        mon.sample_once()  # blijft hung: geen tweede WARN
        probe.game_result = ({"pid": 5, "private_mb": 100.0}, False)
        mon.sample_once()
        lines = _read_lines(self.path)
        warns = [r for r in lines if r["type"] == "warn" and r["code"] == "game_hung"]
        self.assertEqual(len(warns), 1)
        self.assertEqual(warns[0]["mono_state"], "hooks_active")
        self.assertTrue(warns[0]["mono_hooked"])
        self.assertTrue(any(r["type"] == "event" and r["source"] == "game" for r in lines))

    def test_rotation_keeps_backups_and_never_truncates_on_restart(self) -> None:
        log = HealthLog(self.path, max_bytes=300, backups=3)
        for i in range(40):
            log.write({"type": "event", "i": i, "pad": "x" * 40})
        self.assertTrue(self.path.exists())
        self.assertTrue((self.dir / "health.log.1").exists())
        self.assertTrue((self.dir / "health.log.3").exists())
        self.assertFalse((self.dir / "health.log.4").exists())
        self.assertLessEqual(self.path.stat().st_size, 300)
        # Herstart = nieuwe HealthLog op hetzelfde pad: bestaande inhoud blijft staan.
        big = self.dir / "big.log"
        HealthLog(big).write({"type": "stop"})
        HealthLog(big).write({"type": "start"})
        self.assertEqual([r["type"] for r in _read_lines(big)], ["stop", "start"])

    def test_rotate_file_shifts_numbered_backups(self) -> None:
        p = self.dir / "backend.log"
        for content in ("a", "b", "c"):
            p.write_text(content, encoding="utf-8")
            rotate_file(p, 2)
        self.assertFalse(p.exists())
        self.assertEqual((self.dir / "backend.log.1").read_text(encoding="utf-8"), "c")
        self.assertEqual((self.dir / "backend.log.2").read_text(encoding="utf-8"), "b")
        self.assertFalse((self.dir / "backend.log.3").exists())

    def test_sampler_errors_do_not_break(self) -> None:
        log = HealthLog(self.path)
        mon = HealthMonitor(log, probe=FakeProbe(fail=True), overlay_pid=0)
        self.assertIsNone(mon.sample_once())
        lines = _read_lines(self.path)
        self.assertEqual(lines[-1]["type"], "error")

        def boom():
            raise RuntimeError("tellers kapot")

        mon2 = HealthMonitor(log, app_counters=boom, probe=FakeProbe(), overlay_pid=0)
        self.assertIsNone(mon2.sample_once())

    def test_unwritable_log_does_not_raise(self) -> None:
        log = HealthLog(self.dir)  # een map als pad: schrijven faalt
        self.assertFalse(log.write({"type": "x"}))
        mon = HealthMonitor(log, probe=FakeProbe(), overlay_pid=0)
        self.assertIsNotNone(mon.sample_once())

    def test_event_rate_limit(self) -> None:
        log = HealthLog(self.path, events_per_minute=3)
        results = [log.event("mono_perf", f"trage hook {i}") for i in range(10)]
        self.assertEqual(results.count(True), 3)
        rl = RateLimiter(2, window_s=60.0)
        self.assertTrue(rl.allow(0.0))
        self.assertTrue(rl.allow(1.0))
        self.assertFalse(rl.allow(2.0))
        self.assertTrue(rl.allow(61.0))

    def test_mono_manager_routes_diag_events(self) -> None:
        events: list[tuple[str, str, dict]] = []
        mgr = MonoCaptureManager(
            None, None, None, enabled=False,  # type: ignore[arg-type]
            on_diag_event=lambda src, msg, **kw: events.append((src, msg, kw)),
        )
        mgr.handle_ndjson_line(json.dumps({"kind": "log", "level": "error", "msg": "JIT fail"}))
        mgr.handle_ndjson_line(json.dumps({"kind": "log", "level": "info", "msg": "CombatSim parsed: frames=505 cards=12 parse_ms=40"}))
        mgr.handle_ndjson_line(json.dumps({"kind": "log", "level": "info", "msg": "Hooking X"}))
        self.assertEqual(
            mgr.handle_ndjson_line(json.dumps({"kind": "perf", "data": {"stage": "hook", "hook": "A::b", "hook_duration": 12}})),
            "perf",
        )
        sources = [e[0] for e in events]
        self.assertEqual(sources, ["mono_error", "combat_parse", "mono_perf"])
        self.assertEqual(events[2][2]["hook_duration"], 12)

    @unittest.skipUnless(sys.platform == "win32", "Win32-metingen")
    def test_real_probe_is_cheap(self) -> None:
        log = HealthLog(self.path)
        mon = HealthMonitor(log, worker_pid=lambda: None)
        mon.collect()  # warm-up (game-PID zoeken)
        durations = []
        for _ in range(5):
            t0 = time.perf_counter()
            sample = mon.collect()
            durations.append((time.perf_counter() - t0) * 1000.0)
        self.assertIsNotNone(sample["procs"]["backend"])
        self.assertIn("avail_mb", sample["sys"])
        self.assertLess(min(durations), 5.0)

    @unittest.skipUnless(sys.platform == "win32", "Win32-metingen")
    def test_resolve_python_pid_follows_launcher_stub(self) -> None:
        table = {10: (1, "python.exe"), 11: (10, "python.exe"), 20: (1, "cmd.exe"), 21: (20, "python.exe")}
        self.assertEqual(diagnostics.resolve_python_pid(10, table), 11)
        self.assertEqual(diagnostics.resolve_python_pid(21, table), 21)
        self.assertEqual(diagnostics.resolve_python_pid(20, table), 20)


if __name__ == "__main__":
    unittest.main()
