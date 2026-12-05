"""Reusable pieces of the Object Spy: the red highlight overlay, Ctrl-to-capture (or timed) picking,
and click recording. Used by the Spy window and the workflow designer."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import time
import tkinter as tk
from typing import Callable

from . import core

POLL_MS = 120
VK_LBUTTON, VK_RBUTTON = 0x01, 0x02


GWL_EXSTYLE = -20
WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x20, 0x80, 0x08000000
HWND_TOPMOST = -1
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040
SW_HIDE = 0

_u32 = ctypes.WinDLL("user32", use_last_error=True)
# Without argtypes ctypes passes HWND_TOPMOST (-1) as a 32-bit int: an invalid handle on 64-bit Windows.
_u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND] + [ctypes.c_int] * 4 + [wintypes.UINT]
_u32.SetWindowPos.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_u32.GetWindowLongW.restype = wintypes.LONG
_u32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
_u32.SetWindowLongW.restype = wintypes.LONG


class _HelperWindow:
    """A borderless topmost window that can never be activated or clicked.

    Showing it must not take focus from the application being spied: Qt popup menus and
    drop-down lists close as soon as they lose focus. So after Tk creates the window it is
    shown, hidden and placed only with Win32 calls that do not activate it (Tk's deiconify
    and lift would activate it).
    """

    def __init__(self, root: tk.Misc, bg: str):
        self.t = tk.Toplevel(root)
        self.t.overrideredirect(True)
        self.t.attributes("-topmost", True)
        self.t.configure(bg=bg)
        self.t.geometry("1x1+-32000+-32000")
        self.t.update_idletasks()
        self.hwnd = int(self.t.wm_frame(), 16)
        _u32.SetWindowLongW(self.hwnd, GWL_EXSTYLE, _u32.GetWindowLongW(self.hwnd, GWL_EXSTYLE)
                           | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT)
        self.hide()

    def place(self, x: int, y: int, w: int, h: int):
        _u32.SetWindowPos(self.hwnd, HWND_TOPMOST, int(x), int(y), max(int(w), 1), max(int(h), 1),
                                          SWP_NOACTIVATE | SWP_SHOWWINDOW)

    def hide(self):
        _u32.ShowWindow(self.hwnd, SW_HIDE)


class Overlay:
    """Red rectangle drawn with four thin topmost windows (the centre stays click/pick-through)."""

    def __init__(self, root: tk.Misc, color: str = "#e0245e", width: int = 3):
        self.w = width
        self.edges = [_HelperWindow(root, color) for _ in range(4)]
        self._hide_job = None
        self.root = root

    def show(self, rect, ms: int | None = None):
        if rect is None:
            return self.hide()
        l, t, r, b, w = rect.left, rect.top, rect.right, rect.bottom, self.w
        geoms = [(l - w, t - w, r - l + 2 * w, w), (l - w, b, r - l + 2 * w, w),
                 (l - w, t, w, b - t), (r, t, w, b - t)]
        for edge, g in zip(self.edges, geoms):
            edge.place(*g)
        if self._hide_job:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None
        if ms:
            self._hide_job = self.root.after(ms, self.hide)

    def hide(self):
        for e in self.edges:
            e.hide()


class Countdown(_HelperWindow):
    """Small "Capturing in 3..." label next to the cursor (never takes focus)."""

    def __init__(self, root: tk.Misc):
        super().__init__(root, "#e0245e")
        self.label = tk.Label(self.t, bg="#e0245e", fg="white", font=("Segoe UI Semibold", 10), padx=8, pady=3)
        self.label.pack()

    def show(self, text: str, x: int, y: int):
        self.label.configure(text=text)
        self.t.update_idletasks()
        self.place(x + 18, y + 22, self.label.winfo_reqwidth(), self.label.winfo_reqheight())


def _foreign_element_at(x: int, y: int):
    """Element under the point, ignoring this process's own windows (designer, overlay)."""
    try:
        el = core.element_at(x, y)
        return None if el.process_id == os.getpid() else el
    except Exception:
        return None


class Picker:
    """Hover to highlight; Ctrl captures, Esc cancels.

    start(delay=N) also captures, with no key press, whatever is under the cursor after N
    seconds. Use it for popup menus and drop-down lists: they close on any key press, Ctrl
    included, so open the menu, hover over the item and wait for the countdown.
    """

    def __init__(self, root: tk.Misc, overlay: Overlay, on_capture: Callable, on_hover: Callable | None = None,
                 on_cancel: Callable | None = None):
        self.root, self.overlay = root, overlay
        self.on_capture, self.on_hover, self.on_cancel = on_capture, on_hover, on_cancel
        self.active = False
        self.hover = None
        self.countdown = Countdown(root)
        self._deadline = None

    def start(self, delay: float | None = None):
        if self.active:
            return
        self.active, self.hover = True, None
        self._deadline = time.monotonic() + delay if delay else None
        # Wait for Ctrl to be released first (e.g. if the user started with a Ctrl shortcut).
        self._armed = not core.key_down(core.VK_CONTROL)
        self.root.after(POLL_MS, self._tick)

    def _finish(self):
        self.active = False
        self.countdown.hide()

    def cancel(self):
        if self.active:
            self._finish()
            self.overlay.hide()
            if self.on_cancel:
                self.on_cancel()

    def _tick(self):
        if not self.active:
            return
        if core.key_down(core.VK_ESCAPE):
            return self.cancel()
        ctrl = core.key_down(core.VK_CONTROL)
        if not ctrl:
            self._armed = True
        x, y = core.cursor_pos()
        el = _foreign_element_at(x, y)
        if el is not None and not core.same(el, self.hover):
            self.hover = el
            try:
                self.overlay.show(el.rectangle)
            except Exception:
                pass
            if self.on_hover:
                self.on_hover(el, x, y)
        timed_out = False
        if self._deadline is not None:
            left = self._deadline - time.monotonic()
            timed_out = left <= 0
            if not timed_out:
                self.countdown.show(f"Capturing in {left:.0f}s  (Esc = cancel)" if left >= 1 else "Capturing...", x, y)
        if el is not None and ((ctrl and self._armed) or timed_out):
            self._finish()
            self.overlay.show(el.rectangle, ms=1200)
            self.on_capture(el)
            return
        if timed_out:  # nothing capturable under the cursor (e.g. our own window): keep trying briefly
            self.countdown.show("Point at a control...", x, y)
        self.root.after(POLL_MS, self._tick)


class ClickRecorder:
    """Records left/right clicks on other applications' controls (Esc stops).

    The element is identified at mouse-down, before the click takes effect,
    so a button that closes its dialog is still captured correctly.
    """

    def __init__(self, root: tk.Misc, overlay: Overlay, on_click: Callable[[object, str], None],
                 on_stop: Callable | None = None, poll_ms: int = 30):
        self.root, self.overlay, self.on_click, self.on_stop = root, overlay, on_click, on_stop
        self.poll_ms, self.active = poll_ms, False
        self._down = {VK_LBUTTON: False, VK_RBUTTON: False}

    def start(self):
        self.active = True
        self._down = {k: core.key_down(k) for k in self._down}
        self.root.after(self.poll_ms, self._tick)

    def stop(self):
        if self.active:
            self.active = False
            self.overlay.hide()
            if self.on_stop:
                self.on_stop()

    def _tick(self):
        if not self.active:
            return
        if core.key_down(core.VK_ESCAPE):
            return self.stop()
        for vk, kind in ((VK_LBUTTON, "left"), (VK_RBUTTON, "right")):
            state = ctypes.windll.user32.GetAsyncKeyState(vk)
            down = bool(state & 0x8000)
            # bit 0: pressed since the last poll, so a click shorter than the poll interval still counts
            if (state & 1) or (down and not self._down[vk]):
                el = _foreign_element_at(*core.cursor_pos())
                if el is not None:
                    try:
                        self.overlay.show(el.rectangle, ms=600)
                    except Exception:
                        pass
                    self.on_click(el, kind, time.monotonic())
            self._down[vk] = down
        self.root.after(self.poll_ms, self._tick)
