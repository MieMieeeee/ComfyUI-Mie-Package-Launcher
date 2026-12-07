"""Apply the launcher theme to the Windows-managed title bar."""
import ctypes
import sys
from ctypes import wintypes


def set_titlebar_theme(hwnd, dark):
    if sys.platform != "win32" or not hwnd:
        return
    try:
        setter = ctypes.windll.dwmapi.DwmSetWindowAttribute
        setter.argtypes = (wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
        setter.restype = ctypes.c_long

        def set_attr(attribute, value):
            return setter(hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value))

        immersive_dark = wintypes.BOOL(dark)
        if set_attr(20, immersive_dark):
            set_attr(19, immersive_dark)  # Older Windows 10 DWM builds.

        # Windows 11 caption colors also follow the app when Windows itself is light.
        set_attr(35, wintypes.DWORD(0x271811 if dark else 0xFFFFFFFF))
        set_attr(36, wintypes.DWORD(0xFBECEF if dark else 0xFFFFFFFF))
    except (AttributeError, OSError):
        pass
