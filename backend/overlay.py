"""Frameless always-on-top PyWebView overlay launcher for Bazaar Helper.

Window geometry/collapse persistence pattern adapted from hearn1/bazaar_coach
``overlay.py`` (MIT).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from .config import HOST, LOGS_DIR, PORT, load_settings, save_settings
from .diagnostics import rotate_file

MIN_WIDTH = 300
MIN_HEIGHT = 36
MIN_EXPANDED_HEIGHT = 320
COLLAPSED_HEIGHT = 64
MAX_COLLAPSED_HEIGHT = 160
COLLAPSED_OPACITY = 0.58
BACKEND_LOG_BACKUPS = 5
EXPANDED_OPACITY = 1.0
AUTOSIZE_MIN_DELTA = 6
"""Ignore autosize requests that differ less than this (logical px) from the
current height, so small re-renders don't make the window jitter."""
DEFAULT_GEOMETRY = {"x": 24, "y": 24, "width": 410, "height": 740}


APP_USER_MODEL_ID = "BazaarTool.BazaarHelper"
"""Must match Launcher.AppId in launcher/BazaarHelper.cs, so the pinned
launcher and the overlay window share one taskbar button."""

APP_ICON = Path(__file__).resolve().parent.parent / "assets" / "bazaar_helper.ico"

GAME_EXE_NAMES = ("thebazaar.exe", "the bazaar.exe")
FOCUS_POLL_S = 0.25


def _set_app_user_model_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _clamp_collapsed_height(value: Any) -> int:
    try:
        h = int(round(float(value)))
    except (TypeError, ValueError):
        return COLLAPSED_HEIGHT
    return max(MIN_HEIGHT, min(MAX_COLLAPSED_HEIGHT, h))


def _window_hwnd(win: Any) -> int:
    """Native window handle of a PyWebView window, or 0 when unavailable."""
    if win is None or sys.platform != "win32":
        return 0
    try:
        from webview.platforms import winforms

        uid = getattr(win, "uid", None)
        form = winforms.BrowserView.instances.get(uid) if uid else None
        if form is None or not hasattr(form, "Handle"):
            return 0
        return int(form.Handle.ToInt64())
    except Exception:
        return 0


def _process_exe_name(pid: int) -> str:
    """Lowercase exe name of a *running* process, or "" when gone/unreadable."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return ""  # 259 = STILL_ACTIVE
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(handle)


def _foreground_pid() -> int:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _show_without_focus(hwnd: int, visible: bool) -> None:
    """Hide or show a window without activating it.

    PyWebView's ``show()`` activates the window, which would steal focus from the
    game right after the player switches back to it.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow(hwnd, 8 if visible else 0)  # SW_SHOWNA / SW_HIDE


class FocusTracker:
    """Decide whether the overlay should be visible, based on the foreground app.

    Visible while the game or the overlay itself has focus. Also visible while
    the game is not running (not focused yet, or closed): a hidden window has no
    taskbar button, so the user could no longer reach or close the overlay.
    """

    def __init__(self, own_pid: int, exe_name_fn: Any = _process_exe_name) -> None:
        self._own_pid = own_pid
        self._exe_name = exe_name_fn
        self._game_pid = 0
        self.visible = True

    def update(self, foreground_pid: int) -> bool:
        if foreground_pid == self._own_pid:
            self.visible = True
        elif foreground_pid and self._exe_name(foreground_pid) in GAME_EXE_NAMES:
            self._game_pid = foreground_pid
            self.visible = True
        elif not self._game_pid or self._exe_name(self._game_pid) not in GAME_EXE_NAMES:
            self._game_pid = 0
            self.visible = True
        elif foreground_pid:  # 0 = focus is changing hands; keep current state
            self.visible = False
        return self.visible


def _follow_game_focus(win: Any, stop: threading.Event) -> None:
    tracker = FocusTracker(os.getpid())
    applied = True
    while not stop.wait(FOCUS_POLL_S):
        try:
            want = tracker.update(_foreground_pid())
            if want != applied:
                hwnd = _window_hwnd(win)
                if hwnd:
                    _show_without_focus(hwnd, want)
                    applied = want
        except Exception:
            pass


def _set_window_opacity(win: Any, opacity: float) -> bool:
    """Apply native Win32 layered-window alpha transparency to a PyWebView window."""
    if win is None or sys.platform != "win32":
        return False
    try:
        import ctypes

        hwnd = _window_hwnd(win)
        if not hwnd:
            return False

        user32 = ctypes.windll.user32
        gwl_exstyle = -20
        ws_ex_layered = 0x00080000
        lwa_alpha = 0x00000002
        alpha = max(40, min(255, int(round(max(0.15, min(1.0, float(opacity))) * 255))))

        cur_style = int(user32.GetWindowLongW(hwnd, gwl_exstyle))
        if not (cur_style & ws_ex_layered):
            user32.SetWindowLongW(hwnd, gwl_exstyle, cur_style | ws_ex_layered)
        user32.SetLayeredWindowAttributes(hwnd, 0, alpha, lwa_alpha)
        return True
    except Exception:
        return False


def _max_height_to_work_area(win: Any) -> int | None:
    """Logical px from the window's top edge to the bottom of its monitor's work area.

    Used by autosize (HOME-189) so a long pane never grows the window past the
    taskbar/screen bottom. ``None`` when it can't be determined.
    """
    if win is None or sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        from webview.platforms import winforms

        uid = getattr(win, "uid", None)
        form = winforms.BrowserView.instances.get(uid) if uid else None
        if form is None or not hasattr(form, "Handle"):
            return None
        hwnd = int(form.Handle.ToInt64())
        if not hwnd:
            return None

        class _MonitorInfo(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        user32 = ctypes.windll.user32
        rect = wintypes.RECT()
        if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect)):
            return None
        monitor_default_to_nearest = 2
        hmon = user32.MonitorFromWindow(wintypes.HWND(hwnd), monitor_default_to_nearest)
        info = _MonitorInfo()
        info.cbSize = ctypes.sizeof(_MonitorInfo)
        if not hmon or not user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            return None
        try:
            scale = float(form._scale) or 1.0
        except Exception:
            scale = 1.0
        return int((info.rcWork.bottom - rect.top) / scale)
    except Exception:
        return None


def _clamp_geometry(raw: Any) -> dict[str, int]:
    geom = dict(DEFAULT_GEOMETRY)
    if isinstance(raw, dict):
        for k in ("x", "y", "width", "height"):
            if raw.get(k) is not None:
                try:
                    geom[k] = int(raw[k])
                except (TypeError, ValueError):
                    pass
    if geom["x"] < -50 or geom["x"] > 8000:
        geom["x"] = DEFAULT_GEOMETRY["x"]
    if geom["y"] < 0 or geom["y"] > 4000:
        geom["y"] = DEFAULT_GEOMETRY["y"]
    geom["width"] = max(MIN_WIDTH, geom["width"])
    geom["height"] = max(MIN_EXPANDED_HEIGHT, geom["height"])
    return geom


class OverlayApi:
    """JS <-> Python bridge exposed via ``window.pywebview.api``.

    IMPORTANT: Keep all internal references (especially ``_window``) private
    with a leading underscore so PyWebView's JS-bridge introspector never walks
    WinForms/WebView2 COM properties across threads.
    """

    def __init__(
        self,
        host: str,
        port: int,
        initial_geom: dict[str, int],
        initial_collapsed: bool,
        shutdown_fn: Any = None,
        initial_autosize: bool = True,
    ) -> None:
        self._host = host
        self._port = port
        self._geom = dict(initial_geom)
        self._collapsed = bool(initial_collapsed)
        self._collapsed_height = COLLAPSED_HEIGHT
        self._autosize = bool(initial_autosize)
        self._shutdown_fn = shutdown_fn
        self._window: Any = None
        self._shutdown_lock = threading.Lock()
        self._shutdown_requested = False

    def get_window_state(self) -> dict[str, Any]:
        return {
            "x": self._geom["x"],
            "y": self._geom["y"],
            "width": self._geom["width"],
            "height": self._collapsed_height if self._collapsed else self._geom["height"],
            "expanded_height": self._geom["height"],
            "collapsed_height": self._collapsed_height,
            "collapsed": self._collapsed,
            "autosize": self._autosize,
        }

    def move_window(self, x: int, y: int) -> bool:
        win = self._window
        if win is None:
            return False
        try:
            nx, ny = int(x), int(y)
            self._geom["x"] = nx
            self._geom["y"] = ny
            win.move(nx, ny)
            return True
        except Exception:
            return False

    def resize_window(self, width: int, height: int) -> bool:
        win = self._window
        if win is None:
            return False
        try:
            nw = max(MIN_WIDTH, int(width))
            nh = max(MIN_HEIGHT, int(height))
            self._geom["width"] = nw
            if not self._collapsed and nh >= MIN_EXPANDED_HEIGHT:
                self._geom["height"] = nh
            win.resize(nw, nh)
            return True
        except Exception:
            return False

    def save_geometry(self, x: int, y: int, width: int, height: int) -> bool:
        try:
            nx = int(x)
            ny = int(y)
            nw = max(MIN_WIDTH, int(width))
            nh = int(height)
            self._geom["x"] = nx
            self._geom["y"] = ny
            self._geom["width"] = nw
            if not self._collapsed and nh >= MIN_EXPANDED_HEIGHT:
                self._geom["height"] = nh

            settings = load_settings()
            settings["overlay_geometry"] = dict(self._geom)
            save_settings(settings)
            return True
        except Exception:
            return False

    def set_collapsed(
        self,
        collapsed: bool,
        expanded_height: int | None = None,
        collapsed_height: int | None = None,
    ) -> dict[str, Any]:
        try:
            want_collapsed = bool(collapsed)
            if collapsed_height is not None:
                self._collapsed_height = _clamp_collapsed_height(collapsed_height)
            if not self._collapsed and expanded_height is not None:
                try:
                    eh = int(expanded_height)
                    if eh >= MIN_EXPANDED_HEIGHT:
                        self._geom["height"] = eh
                except (TypeError, ValueError):
                    pass

            self._collapsed = want_collapsed
            settings = load_settings()
            settings["overlay_collapsed"] = self._collapsed
            settings["overlay_geometry"] = dict(self._geom)
            save_settings(settings)

            target_h = (
                self._collapsed_height
                if self._collapsed
                else max(MIN_EXPANDED_HEIGHT, self._geom["height"])
            )
            win = self._window
            if win is not None:
                win.resize(max(MIN_WIDTH, self._geom["width"]), target_h)
                _set_window_opacity(
                    win, COLLAPSED_OPACITY if self._collapsed else EXPANDED_OPACITY
                )
        except Exception:
            pass
        return self.get_window_state()

    def sync_collapsed_height(self, collapsed_height: int) -> bool:
        clamped = _clamp_collapsed_height(collapsed_height)
        self._collapsed_height = clamped
        if not self._collapsed:
            return False
        win = self._window
        if win is None:
            return False
        try:
            win.resize(max(MIN_WIDTH, self._geom["width"]), clamped)
            return True
        except Exception:
            return False

    def set_autosize(self, enabled: bool) -> bool:
        """Toggle automatic window height (HOME-189); persisted in settings."""
        self._autosize = bool(enabled)
        try:
            settings = load_settings()
            settings["overlay_autosize"] = self._autosize
            save_settings(settings)
        except Exception:
            pass
        return self._autosize

    def autosize_height(self, height: int) -> int:
        """Fit the expanded window height to the content height the page measured.

        Only the height changes; the width stays what the user chose. Clamped to
        ``MIN_EXPANDED_HEIGHT`` and to the bottom of the monitor's work area.
        Returns the resulting window height, or 0 when nothing was resized.
        """
        win = self._window
        if win is None or not self._autosize or self._collapsed:
            return 0
        try:
            want = int(round(float(height)))
        except (TypeError, ValueError):
            return 0
        target = max(MIN_EXPANDED_HEIGHT, want)
        max_h = _max_height_to_work_area(win)
        if max_h is not None:
            target = min(target, max(MIN_EXPANDED_HEIGHT, max_h))
        if abs(target - self._geom["height"]) < AUTOSIZE_MIN_DELTA:
            return 0
        try:
            win.resize(max(MIN_WIDTH, self._geom["width"]), target)
        except Exception:
            return 0
        self._geom["height"] = target
        return target

    def set_opacity(self, opacity: float) -> bool:
        return _set_window_opacity(self._window, opacity)

    def open_dashboard(self) -> bool:
        try:
            webbrowser.open(f"http://{self._host}:{self._port}/", new=2)
            return True
        except Exception:
            return False

    def open_url(self, url: str) -> bool:
        if not isinstance(url, str):
            return False
        cleaned = url.strip()
        if not cleaned.startswith(("https://", "http://")):
            return False
        try:
            webbrowser.open(cleaned, new=2)
            return True
        except Exception:
            return False

    def request_shutdown(self) -> bool:
        """Close the overlay immediately, then stop the backend.

        Idempotent: a repeated click/call while shutdown is in progress is a
        no-op. The window is destroyed first so the user gets instant feedback;
        the backend (incl. graceful Mono/Frida detach) is stopped afterwards and
        ``launch_overlay`` only returns once that has finished.
        """
        with self._shutdown_lock:
            if self._shutdown_requested:
                return True
            self._shutdown_requested = True
        win = self._window
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        try:
            if self._shutdown_fn is not None:
                self._shutdown_fn()
            else:
                req = urllib.request.Request(
                    f"http://{self._host}:{self._port}/api/control/shutdown",
                    data=b"",
                    method="POST",
                )
                urllib.request.urlopen(req, timeout=1.5)
        except Exception:
            pass
        return True


def _is_server_up(host: str, port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/api/state", timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _resolve_backend_python() -> str:
    """Prefer sibling python.exe when launched via pythonw.exe (safe with CREATE_NO_WINDOW)."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.with_name("python.exe")
        if sibling.is_file():
            return str(sibling)
    return sys.executable


def _start_backend_subprocess(host: str, port: int) -> subprocess.Popen[Any]:
    cmd = [
        _resolve_backend_python(),
        "-m",
        "uvicorn",
        "backend.main:app",
        "--host",
        host,
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    # Keep backend output (incl. Mono worker warnings/errors) in a log file so
    # crashes can be investigated; earlier runs are kept as backend.log.1 … .5
    # (HOME-174: the run before a hard freeze/reboot must survive restarts).
    log_target: Any = subprocess.DEVNULL
    try:
        LOGS_DIR.mkdir(exist_ok=True)
        log_path = LOGS_DIR / "backend.log"
        rotate_file(log_path, BACKEND_LOG_BACKUPS)
        log_target = open(log_path, "ab")
    except Exception:
        log_target = subprocess.DEVNULL
    kwargs: dict[str, Any] = {
        "env": os.environ.copy(),
        "stdin": subprocess.DEVNULL,
        "stdout": log_target,
        "stderr": subprocess.STDOUT if log_target is not subprocess.DEVNULL else subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.Popen(cmd, **kwargs)
    finally:
        if log_target is not subprocess.DEVNULL:
            log_target.close()


def _start_marker_subprocess(host: str, port: int) -> subprocess.Popen[Any] | None:
    """De doorklikbare markeringen over het spel (HOME-195)."""
    if sys.platform != "win32":
        return None
    try:
        return subprocess.Popen(
            [_resolve_backend_python(), "-m", "backend.marker_overlay", "--host", host, "--port", str(port)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except OSError:
        return None


def _stop_backend_subprocess(proc: subprocess.Popen[Any] | None, host: str, port: int) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        req = urllib.request.Request(
            f"http://{host}:{port}/api/control/shutdown",
            data=b"",
            method="POST",
        )
        urllib.request.urlopen(req, timeout=1.0)
    except Exception:
        pass
    if proc.poll() is None:
        # The backend first lets the Mono worker unload its agent and detach
        # from the game (up to ~6s). Force-killing the process tree before that
        # leaves the agent injected and can crash the game.
        try:
            proc.wait(timeout=12.0)
        except Exception:
            pass
    if proc.poll() is None and sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            proc.wait(timeout=2.0)
        except Exception:
            pass
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass


def launch_overlay(
    host: str = HOST,
    port: int = PORT,
    no_mono: bool = False,
    open_browser: bool = False,
) -> int:
    if no_mono:
        os.environ["BAZAAR_NO_MONO"] = "1"
    _set_app_user_model_id()

    backend_proc: subprocess.Popen[Any] | None = None
    if not _is_server_up(host, port):
        backend_proc = _start_backend_subprocess(host, port)
        deadline = time.time() + 15.0
        while time.time() < deadline:
            if backend_proc.poll() is not None:
                break
            if _is_server_up(host, port):
                break
            time.sleep(0.15)

    if open_browser:
        webbrowser.open(f"http://{host}:{port}/", new=2)

    import webview

    settings = load_settings()
    geom = _clamp_geometry(settings.get("overlay_geometry"))
    collapsed = bool(settings.get("overlay_collapsed", False))
    autosize = bool(settings.get("overlay_autosize", True))
    init_h = COLLAPSED_HEIGHT if collapsed else geom["height"]

    # Called from the JS-bridge thread (quit button) and from the main thread
    # once the window is gone; the lock makes the second caller wait until the
    # backend has stopped cleanly instead of stopping it twice.
    stop_lock = threading.Lock()
    stopped = False

    def _shutdown() -> None:
        nonlocal stopped
        with stop_lock:
            if stopped:
                return
            _stop_backend_subprocess(backend_proc, host, port)
            stopped = True

    api = OverlayApi(
        host=host,
        port=port,
        initial_geom=geom,
        initial_collapsed=collapsed,
        shutdown_fn=_shutdown,
        initial_autosize=autosize,
    )

    url = f"http://{host}:{port}/overlay"
    window = webview.create_window(
        "Bazaar Helper Overlay",
        url,
        width=geom["width"],
        height=init_h,
        x=geom["x"],
        y=geom["y"],
        frameless=True,
        easy_drag=False,
        on_top=True,
        resizable=True,
        background_color="#0d1117",
        min_size=(MIN_WIDTH, MIN_HEIGHT),
        js_api=api,
    )
    api._window = window
    if collapsed and hasattr(window, "events") and hasattr(window.events, "shown"):
        def _on_shown() -> None:
            _set_window_opacity(window, COLLAPSED_OPACITY)

        window.events.shown += _on_shown
    focus_stop = threading.Event()
    if sys.platform == "win32" and hasattr(window, "events") and hasattr(window.events, "shown"):
        # Start only once the form exists, so its handle is never created off-thread.
        def _start_focus_follow() -> None:
            threading.Thread(
                target=_follow_game_focus, args=(window, focus_stop), daemon=True
            ).start()

        window.events.shown += _start_focus_follow
    marker_proc = _start_marker_subprocess(host, port)
    try:
        webview.start(debug=False, icon=str(APP_ICON) if APP_ICON.is_file() else None)
    finally:
        focus_stop.set()
        if marker_proc is not None:
            marker_proc.kill()  # alleen vensters, geen spel-hooks: hard stoppen mag
        _shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bazaar Helper Always-On-Top Overlay")
    parser.add_argument("--host", default=HOST)
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-mono", action="store_true", default=False)
    parser.add_argument("--open-browser", action="store_true", default=False)
    args = parser.parse_args(argv)
    return launch_overlay(
        host=args.host,
        port=args.port,
        no_mono=args.no_mono,
        open_browser=args.open_browser,
    )


if __name__ == "__main__":
    raise SystemExit(main())
