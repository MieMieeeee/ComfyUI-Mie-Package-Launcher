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


def test_language_save_is_deferred_and_preserves_other_settings(tmp_path, qtbot, english, monkeypatch):
    from services.config_service import ConfigService
    from ui_qt.widgets.language import LanguagePicker, DialogHelper
    path = tmp_path / "config.json"
    service = ConfigService(path)
    service.set("ui_settings.language", "en")
    service.set("proxy_settings.hf_mirror_mode", "自定义")
    service.save()
    before = json.loads(path.read_text("utf-8"))
    app = SimpleNamespace(services=SimpleNamespace(config=service),
                          config_manager=service.cm, config=service.get_config())
    picker = LanguagePicker("en")
    qtbot.addWidget(picker)
    monkeypatch.setattr(DialogHelper, "show_info", lambda *args: None)
    picker.save(app, "zh-CN")
    before["ui_settings"]["language"] = "zh-CN"
    assert json.loads(path.read_text("utf-8")) == before
    assert i18n.language() == "en" and picker.combo.currentData() == "zh-CN"
    i18n.initialize(path)
    assert i18n.language() == "zh-CN"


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
