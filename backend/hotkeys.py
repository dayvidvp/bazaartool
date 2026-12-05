"""Global Windows hotkeys (F8 scan, F9 hover-scan, F10 clear) using ctypes."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes
import logging
import threading
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79
MOD_NOREPEAT = 0x4000


class HotkeyListener:
    """Background daemon thread running a Win32 message loop for RegisterHotKey."""

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        callbacks: dict[str, Callable[[], Coroutine[Any, Any, None]]],
    ) -> None:
        self.loop = loop
        self.callbacks = callbacks
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self.registered: dict[str, bool] = {}

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="HotkeyThread")
        self._thread.start()

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        mapping = {
            1: ("scan", VK_F8),
            2: ("hover_toggle", VK_F9),
            3: ("clear_offers", VK_F10),
        }
        for hk_id, (name, vk) in mapping.items():
            ok = bool(user32.RegisterHotKey(None, hk_id, MOD_NOREPEAT, vk))
            self.registered[name] = ok
            if not ok:
                logger.warning("Hotkey %s (VK 0x%X) kon niet geregistreerd worden (mogelijk al in gebruik).", name, vk)

        msg = ctypes.wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == WM_HOTKEY:
                hk_id = int(msg.wParam)
                if hk_id in mapping:
                    action_name = mapping[hk_id][0]
                    coro_fn = self.callbacks.get(action_name)
                    if coro_fn is not None:
                        asyncio.run_coroutine_threadsafe(coro_fn(), self.loop)
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        for hk_id in mapping:
            user32.UnregisterHotKey(None, hk_id)

    def stop(self) -> None:
        if self._thread_id is not None:
            try:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
