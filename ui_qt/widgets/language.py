"""Language controls and stable item data for translated selectors."""
from PyQt5 import QtCore, QtWidgets

from core.i18n import LANGUAGES, read_preference, tr
from ui_qt.widgets.custom import NoWheelComboBox
from ui_qt.widgets.dialog_helper import DialogHelper


class LanguagePicker(QtWidgets.QWidget):
    requested = QtCore.pyqtSignal(str)

    def __init__(self, choice):
        super().__init__()
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        title = QtWidgets.QLabel("语言 / Language")
        self.combo = NoWheelComboBox()
        self.combo.setAccessibleName(title.text())
        title.setBuddy(self.combo)
        layout.addWidget(title)
        layout.addStretch()
        layout.addWidget(self.combo)
        for name, code in zip(("跟随系统 / System", "简体中文", "English"), LANGUAGES):
            self.combo.addItem(name, code)
        self.select(choice)
        self.combo.activated.connect(lambda _: self.requested.emit(self.combo.currentData()))

    def select(self, code):
        self.combo.setCurrentIndex(self.combo.findData(code))

    def save(self, app, choice):
        if choice not in LANGUAGES:
            return
        cfg = app.services.config
        old = cfg.get("ui_settings.language", "zh-CN")
        try:
            if choice != old:
                cfg.set("ui_settings.language", choice)
                cfg.save(None)
                # ConfigManager absorbs write errors. Verify before confirming.
                path = app.config_manager.config_file
                if not path.is_file() or read_preference(path) != choice:
                    raise OSError("config.json")
                app.config.setdefault("ui_settings", {})["language"] = choice
        except Exception as exc:
            cfg.set("ui_settings.language", old)
            self.select(old)
            DialogHelper.show_error(self, "语言 / Language",
                                    f"无法保存设置 / Could not save settings.\n{exc}")
            return
        self.select(choice)
        DialogHelper.show_info(self, "语言 / Language",
                               f"{self.combo.currentText()}\n\n下次启动启动器时生效。\n"
                               "Takes effect next time you open the launcher.")


# Keep the original HF config tokens and shared legacy UI variables stable.
_MIRROR_KEYS = {"不使用": "proxy.none", "自定义": "proxy.custom", "阿里云": "proxy.aliyun",
                "清华": "proxy.tsinghua", "华为云": "proxy.huaweicloud"}


def add_mirrors(combo, values):
    for value in values:
        label = tr(_MIRROR_KEYS[value]) if value in _MIRROR_KEYS else value
        combo.addItem(label, value)


def select_mirror(combo, value):
    index = combo.findData(value)
    if index >= 0 and index != combo.currentIndex():
        combo.setCurrentIndex(index)
