"""Windows display events that can arrive without a QWindow.screenChanged signal."""
import ctypes
from ctypes import wintypes
import sys
from functools import lru_cache
from uuid import UUID
from typing import NamedTuple


class _MonitorInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("monitor", wintypes.RECT),
                ("work", wintypes.RECT), ("flags", wintypes.DWORD),
                ("device", wintypes.WCHAR * 32)]


class WindowDisplay(NamedTuple):
    device: str
    dpi: int
    width: int
    height: int

    def fits(self, size, dpr):
        # Fractional scaling rounds the two edges independently.
        return (abs(size.width() * dpr - self.width) <= 2 and
                abs(size.height() * dpr - self.height) <= 2)


@lru_cache(maxsize=1)
def _display_api():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
    user32.MonitorFromWindow.restype = wintypes.HANDLE
    user32.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_MonitorInfo))
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
    user32.GetClientRect.restype = wintypes.BOOL
    if hasattr(user32, "GetDpiForWindow"):
        user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
        user32.GetDpiForWindow.restype = wintypes.UINT
    return user32


def window_display(hwnd):
    """Read the monitor that owns the largest part of the native window."""
    api = _display_api()
    monitor = api.MonitorFromWindow(hwnd, 0)  # NULL while the display is absent
    info = _MonitorInfo()
    info.cbSize = ctypes.sizeof(info)
    rect = wintypes.RECT()
    if not monitor or not api.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    if not api.GetClientRect(hwnd, ctypes.byref(rect)) or min(rect.right, rect.bottom) <= 0:
        return None
    dpi = api.GetDpiForWindow(hwnd) if hasattr(api, "GetDpiForWindow") else 0
    return WindowDisplay(info.device, dpi, rect.right, rect.bottom)


def align_window_screen(wh, size, native):
    """Rebind within the same virtual desktop without recreating the HWND."""
    current = wh.screen()
    if current is None or native.fits(size, wh.devicePixelRatio()):
        return False
    for screen in current.virtualSiblings():
        if screen == current or screen.name().casefold() != native.device.casefold():
            continue
        # Do not override custom QT_SCALE_FACTOR or act on a transient WM_SIZE.
        if not native.fits(size, screen.devicePixelRatio()):
            return False
        wh.setScreen(screen)
        return True
    return False


@lru_cache(maxsize=1)
def _backing_store_getter():
    """PyQt5 omits QWidget::backingStore(). Use only the loaded MSVC x64 Qt 5."""
    if sys.platform != "win32" or ctypes.sizeof(ctypes.c_void_p) != 8:
        return None
    get_module = ctypes.WinDLL("kernel32").GetModuleHandleW
    get_module.argtypes = (wintypes.LPCWSTR,)
    get_module.restype = wintypes.HMODULE
    handle = get_module("Qt5Widgets.dll")
    if not handle:
        return None
    widgets = ctypes.WinDLL("Qt5Widgets.dll", handle=handle)
    getter = getattr(widgets, "?backingStore@QWidget@@QEBAPEAVQBackingStore@@XZ", None)
    if getter:
        getter.argtypes = (ctypes.c_void_p,)
        getter.restype = ctypes.c_void_p
    return getter


def sync_backing_store(window):
    """Recalculate physical pixels without moving, resizing or recreating the HWND."""
    from PyQt5 import QtCore, QtGui, sip

    wh = window.windowHandle()
    if not wh or window.testAttribute(QtCore.Qt.WA_WState_InPaintEvent):
        return False
    getter = _backing_store_getter()
    if not getter:
        return False
    address = getter(sip.unwrapinstance(window))
    if not address:
        return False
    # Borrow only for this call. Qt owns the store and may replace it on hide.
    store = sip.wrapinstance(address, QtGui.QBackingStore)
    if store.window() != wh:
        return False
    # Qt 5 can skip this when logical size is unchanged on a 100% -> 150%
    # transition. resize() takes logical units and applies the new DPR itself.
    store.resize(window.size())
    return True


def is_display_change(message, wparam):
    if message in (0x007E, 0x02E0):  # WM_DISPLAYCHANGE, WM_DPICHANGED
        return True
    # WM_POWERBROADCAST: resume, automatic resume, or a registered power
    # setting. Refresh on both display off and on without dereferencing lParam.
    return message == 0x0218 and wparam in (0x0007, 0x0012, 0x8013)


def watch_display_power(window):
    """Subscribe this HWND to GUID_CONSOLE_DISPLAY_STATE until it is destroyed."""
    if sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    register = user32.RegisterPowerSettingNotification
    register.argtypes = (wintypes.HWND, ctypes.c_void_p, wintypes.DWORD)
    register.restype = wintypes.HANDLE
    unregister = user32.UnregisterPowerSettingNotification
    unregister.argtypes = (wintypes.HANDLE,)
    unregister.restype = wintypes.BOOL
    setting = UUID("6fe69556-704a-47a0-8f24-c28d936fda47")
    guid = ctypes.create_string_buffer(setting.bytes_le, 16)
    handle = register(int(window.winId()), guid, 0)  # DEVICE_NOTIFY_WINDOW_HANDLE
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    window.destroyed.connect(lambda: unregister(handle))
