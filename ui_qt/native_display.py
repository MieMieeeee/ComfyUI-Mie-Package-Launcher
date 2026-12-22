"""Windows display events that can arrive without a QWindow.screenChanged signal."""
import ctypes
from ctypes import wintypes
import sys
from functools import lru_cache
from uuid import UUID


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
