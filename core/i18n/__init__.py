"""Offline launcher messages. Only the GUI selects a locale, once before imports."""
import json
from pathlib import Path

from .zh_CN import MESSAGES as CHINESE

LANGUAGES = ("auto", "zh-CN", "en")
_language = "zh-CN"
_messages = CHINESE


def preference(config):
    """Existing installations keep Chinese even if the display locale differs."""
    ui = config.get("ui_settings") if isinstance(config, dict) else None
    value = ui.get("language") if isinstance(ui, dict) else None
    return value if value in LANGUAGES else "zh-CN"


def read_preference(path):
    try:
        return preference(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    except FileNotFoundError:
        return "auto"
    except (OSError, ValueError, TypeError):
        return "zh-CN"


def resolve(choice, system_locale):
    if choice == "auto":
        primary = (system_locale or "zh").replace("_", "-").split("-")[0].lower()
        return "zh-CN" if primary == "zh" else "en"
    return choice if choice in LANGUAGES else "zh-CN"


def system_language():
    # Prefer the Windows UI language over date/number format preferences.
    import sys
    if sys.platform == "win32":
        import ctypes
        import locale
        lang = locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage())
        if lang:
            return lang
    from PyQt5.QtCore import QLocale
    return QLocale.system().name()


def initialize(path=Path("launcher/config.json")):
    global _messages, _language
    selected = read_preference(path)
    try:
        _language = resolve(selected, system_language() if selected == "auto" else None)
    except Exception:
        _language = "zh-CN"
    if _language == "en":
        from .en import MESSAGES
        _messages = MESSAGES
    else:
        _messages = CHINESE


def language():
    return _language


def environment_name(env):
    """Translate the built-in default for display only. Never rename a user environment."""
    name = env.get("name")
    if env.get("id") == "env_default" and name == CHINESE["environment_selector.default"]:
        return tr("environment_selector.default")
    return name


def tr(message_id, /, **fields):
    text = _messages.get(message_id)
    if text is None:
        import logging
        logging.getLogger("comfyui_launcher").warning("Missing translation: %s", message_id)
        text = CHINESE.get(message_id, message_id)
    return text.format(**fields) if fields else text
