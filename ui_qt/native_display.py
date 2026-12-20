"""Windows display events that can arrive without a QWindow.screenChanged signal."""
import ctypes
from ctypes import wintypes
import sys
from uuid import UUID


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
