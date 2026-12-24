"""GUI language selection, catalog contracts and compatibility with existing clients."""
import ast
import json
import re
import string
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import i18n
from core.i18n.en import MESSAGES as EN
from core.i18n.zh_CN import MESSAGES as ZH

ROOT = Path(__file__).resolve().parents[2]


def fields(message):
    return sorted((name, spec, conversion) for _, name, spec, conversion in
                  string.Formatter().parse(message) if name is not None)


def test_catalog_parity():
    assert ZH.keys() == EN.keys()
    for key, source in ZH.items():
        assert EN[key].strip() and not re.search(r"[\u3400-\u9fff]", EN[key]), key
        assert fields(source) == fields(EN[key]), key
        assert re.findall(r"%[sd]", source) == re.findall(r"%[sd]", EN[key]), key


def test_call_sites_have_keys_and_correct_fields():
    paths = [ROOT / "comfyui_launcher_pyqt.py"]
    for name in ("ui_qt", "services", "core", "utils"):
        paths.extend((ROOT / name).rglob("*.py"))
    for path in paths:
        if path.parent.name == "i18n":
            continue
        tree = ast.parse(path.read_text("utf-8-sig"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "tr" and isinstance(node.args[0], ast.Constant)):
                continue
            key = node.args[0].value
            assert key in ZH, (path, node.lineno, key)
            if "{new}" in ZH[key]:  # formatted by the theme confirmation
                continue
            assert {kw.arg for kw in node.keywords} == {f[0] for f in fields(ZH[key])}, key


@pytest.mark.parametrize("locale,expected", [
    ("zh_CN", "zh-CN"), ("zh-Hant", "zh-CN"), ("en_US", "en"), ("fr_FR", "en"),
])
def test_new_and_existing_installs(tmp_path, locale, expected):
    from config.manager import ConfigManager
    path = tmp_path / "config.json"
    assert i18n.resolve(i18n.read_preference(path), locale) == expected
    assert ConfigManager(path).load_config()["ui_settings"]["language"] == "auto"
    for old in ({}, {"language": "bad"}, {"language": ["en"]}):
        path.write_text(json.dumps({"ui_settings": old}), "utf-8")
        assert i18n.read_preference(path) == "zh-CN"
        assert ConfigManager(path).load_config()["ui_settings"]["language"] == "zh-CN"
    assert i18n.resolve("en", locale) == "en"


@pytest.fixture
def english(monkeypatch):
    monkeypatch.setattr(i18n, "_language", "en")
    monkeypatch.setattr(i18n, "_messages", EN)


@pytest.fixture
def language_ui(tmp_path, qtbot, english, monkeypatch):
    from unittest.mock import Mock
    from services.config_service import ConfigService
    from ui_qt.widgets.language import LanguagePicker, DialogHelper
    path = tmp_path / "config.json"
    service = ConfigService(path)
    service.set("ui_settings.language", "en")
    service.set("proxy_settings.hf_mirror_mode", "自定义")
    service.save()
    app = SimpleNamespace(services=SimpleNamespace(config=service),
                          has_active_background_tasks=Mock(return_value=False),
                          _restart_app=Mock(),
                          config_manager=service.cm, config=service.get_config())
    picker = LanguagePicker("en")
    qtbot.addWidget(picker)
    monkeypatch.setattr(DialogHelper, "show_confirmation", Mock(return_value=True))
    monkeypatch.setattr(DialogHelper, "show_info", Mock())
    monkeypatch.setattr(DialogHelper, "show_error", Mock())
    return app, picker, path, DialogHelper


def test_language_restarts_after_saving_only_the_preference(language_ui, qtbot):
    app, picker, path, dialog = language_ui
    before = json.loads(path.read_text("utf-8"))
    picker.save(app, "zh-CN")
    qtbot.waitUntil(lambda: app._restart_app.called)
    app._restart_app.assert_called_once_with()
    dialog.show_info.assert_not_called()
    assert "简体中文" in dialog.show_confirmation.call_args.args[2]
    before["ui_settings"]["language"] = "zh-CN"
    assert json.loads(path.read_text("utf-8")) == before
    assert i18n.language() == "en" and picker.combo.currentData() == "zh-CN"
    i18n.initialize(path)
    assert i18n.language() == "zh-CN"


@pytest.mark.parametrize("reason", ["cancel", "busy", "save_error", "unchanged"])
def test_skipped_language_switch_keeps_config_and_combo(language_ui, reason, monkeypatch, qapp):
    app, picker, path, dialog = language_ui
    before = path.read_bytes()
    choice = "zh-CN" if reason != "unchanged" else "en"
    picker.select(choice)
    dialog.show_confirmation.return_value = reason != "cancel"
    app.has_active_background_tasks.return_value = reason == "busy"
    if reason == "save_error":
        monkeypatch.setattr(app.services.config, "save", lambda _: None)
    picker.save(app, choice)
    qapp.processEvents()
    assert path.read_bytes() == before
    assert app.services.config.get("ui_settings.language") == picker.combo.currentData() == "en"
    assert dialog.show_error.called == (reason == "save_error")
    assert dialog.show_info.called == (reason == "busy")
    app._restart_app.assert_not_called()


def test_same_display_language_saves_auto_without_restart(language_ui, monkeypatch, qapp):
    app, picker, path, dialog = language_ui
    monkeypatch.setattr("ui_qt.widgets.language.system_language", lambda: "en-US")
    picker.save(app, "auto")
    qapp.processEvents()
    assert i18n.read_preference(path) == "auto"
    dialog.show_confirmation.assert_not_called()
    app._restart_app.assert_not_called()


def test_ui_restart_waits_for_old_instance_lock(monkeypatch):
    from unittest.mock import Mock
    from comfyui_launcher_pyqt import _wait_for_restart_lock
    monkeypatch.setattr("time.sleep", lambda _: None)
    lock = Mock()
    lock.acquire.side_effect = [False, False, True]
    assert _wait_for_restart_lock(lock)
    lock.acquire.side_effect = None
    lock.acquire.return_value = False
    assert not _wait_for_restart_lock(lock)


def test_about_update_source_persists_and_rolls_back_on_failure(language_ui, qtbot, monkeypatch):
    from services.launcher_update_service import LauncherUpdateService
    from ui_qt.pages.about_launcher_page import AboutLauncherPage
    from ui_qt.theme_manager import ThemeManager

    app, _, path, dialogs = language_ui
    service = app.services.launcher_update = LauncherUpdateService(app)
    page = AboutLauncherPage(app, ThemeManager(dark=True))
    qtbot.addWidget(page)
    combo = page.update_source_combo
    assert combo.currentData() == "auto" and "GitHub" in combo.currentText()
    before = json.loads(path.read_text("utf8"))
    combo.setCurrentIndex(combo.findData("gitee"))
    combo.activated.emit(combo.currentIndex())
    before.setdefault("launcher_update", {})["source"] = "gitee"
    assert json.loads(path.read_text("utf8")) == before
    assert service.get_update_url().startswith("https://gitee.com/")
    page._set_checking(True)
    assert not combo.isEnabled()
    page._set_checking(False)
    assert combo.isEnabled()
    monkeypatch.setattr(app.services.config, "save", lambda _: None)
    combo.setCurrentIndex(combo.findData("github"))
    combo.activated.emit(combo.currentIndex())
    dialogs.show_error.assert_called_once()
    assert "launcher/config.json" in dialogs.show_error.call_args.args[2]
    assert combo.currentData() == service.source_preference() == "gitee"


def test_source_survives_settings_and_language_change(tmp_path, qtbot, monkeypatch, english):
    from unittest.mock import Mock
    from config.manager import ConfigManager
    from services.di import ServiceContainer
    from ui_qt.widgets.language import LanguagePicker, DialogHelper

    path = tmp_path / "config.json"
    manager = ConfigManager(path)
    app = SimpleNamespace(config_manager=manager, config=manager.load_config(),
                          process_manager=Mock(), has_active_background_tasks=lambda: False,
                          _restart_app=Mock())
    app.services = ServiceContainer.from_app(app)
    service = app.services.config
    app.config = service.get_config()
    manager.set("ui_settings.theme", "light")
    manager.save_config()
    app.services.launcher_update.set_source_preference("github")
    assert json.loads(path.read_text("utf8"))["ui_settings"]["theme"] == "light"
    manager.save_config()
    assert json.loads(path.read_text("utf8"))["launcher_update"]["source"] == "github"
    assert service.cm is manager
    service.set("ui_settings.language", "en")
    service.save()
    picker = LanguagePicker("en")
    qtbot.addWidget(picker)
    monkeypatch.setattr(DialogHelper, "show_confirmation", lambda *a, **kw: True)
    picker.save(app, "zh-CN")
    qtbot.waitUntil(lambda: app._restart_app.called)
    saved = json.loads(path.read_text("utf8"))
    assert saved["ui_settings"]["language"] == "zh-CN"
    assert saved["launcher_update"]["source"] == "github"
    i18n.initialize(path)
    assert app.services.launcher_update.preferred_source() == "github"


def test_test_channel_ignores_github_preference(language_ui, qtbot):
    from services.launcher_update_service import LauncherUpdateService
    from ui_qt.pages.about_launcher_page import AboutLauncherPage
    from ui_qt.theme_manager import ThemeManager

    app, _, _, _ = language_ui
    service = app.services.launcher_update = LauncherUpdateService(app)
    service.set_source_preference("github")
    service.set_channel("test")
    page = AboutLauncherPage(app, ThemeManager(dark=True))
    qtbot.addWidget(page)
    assert page.update_source_combo is None
    sources = service.download_sources({"download_url": "https://github.com/test.zip",
                                        "backup_urls": ["https://gitee.com/test.zip"]})
    assert sources[0][1] == "https://gitee.com/test.zip"


@pytest.mark.parametrize("section", [None, "invalid", []])
def test_invalid_source_section_and_failed_save(language_ui, monkeypatch, section):
    from services.launcher_update_service import LauncherUpdateService

    app, _, path, _ = language_ui
    service = LauncherUpdateService(app)
    cfg = app.services.config
    cfg.set("launcher_update", section)
    app.config = cfg.save()
    before = path.read_bytes()
    monkeypatch.setattr(cfg, "save", lambda _: None)
    with pytest.raises(OSError, match="config.json"):
        service.set_source_preference("github")
    assert cfg.get("launcher_update") == section
    assert service.source_preference() == "auto"
    assert path.read_bytes() == before


def test_invalid_app_config_does_not_write_source(language_ui):
    from services.launcher_update_service import LauncherUpdateService

    app, _, path, _ = language_ui
    before = path.read_bytes()
    app.config = None
    with pytest.raises(OSError):
        LauncherUpdateService(app).set_source_preference("github")
    assert path.read_bytes() == before


def test_translated_proxy_values_do_not_leak_into_config(qtbot, english):
    from PyQt5.QtWidgets import QComboBox
    from ui_qt.widgets.language import add_mirrors, select_mirror
    combo = QComboBox()
    qtbot.addWidget(combo)
    add_mirrors(combo, ["不使用", "自定义", "华为云"])
    for value, label in [("自定义", "Custom"), ("华为云", "Huawei Cloud"), ("不使用", "None")]:
        select_mirror(combo, value)
        assert (combo.currentData(), combo.currentText()) == (value, label)


@pytest.mark.parametrize("aggregate", [False, True])
def test_notice_id_does_not_change_with_language(aggregate, monkeypatch):
    from services.announcement_service import AnnouncementService
    service = AnnouncementService(None)
    notice = {"title": "更新", "content": "新版本", "title_en": "Update", "content_en": "New version"}
    raw = json.dumps({"items": [notice]} if aggregate else notice)
    def read():
        return service._parse_json_payload(raw, "https://example.test/", {})
    normal = read()
    assert "新版本" in normal["content"]
    monkeypatch.setattr(i18n, "_language", "en")
    monkeypatch.setattr(i18n, "_messages", EN)
    translated = read()
    assert "New version" in translated["content"]
    assert service._compute_id(normal) == service._compute_id(translated)


def test_localized_update_notes(english):
    from services.launcher_update_service import LauncherUpdateService
    assert LauncherUpdateService._release_notes({"changelog": "更新", "changelog_en": "Update"}) == "Update"
    assert "Original in Chinese" in LauncherUpdateService._release_notes({"changelog": "修复"})
