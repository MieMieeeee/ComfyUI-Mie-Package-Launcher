"""Verify the About → Author page without opening an external browser."""
from PyQt5 import QtCore, QtGui, QtWidgets

from ui_qt.pages.about_me_page import AboutMePage, PLATFORMS, RESOURCES
from ui_qt.theme_manager import ThemeManager


def test_author_links(qtbot, monkeypatch):
    calls = []
    monkeypatch.setattr(QtGui.QDesktopServices, "openUrl", lambda url: calls.append(url.toString()) or True)
    page = AboutMePage(ThemeManager(dark=True))
    qtbot.addWidget(page)
    assert page.domain.text() == "miemieeeee.github.io"
    for button in (page.visit_btn, page.domain):
        button.click()
    assert calls == ["https://miemieeeee.github.io/"] * 2
    for button in page.findChildren(QtWidgets.QPushButton, "Platform"):
        button.click()
    assert calls[2:] == [p[-1] for p in PLATFORMS]
    for button in page.findChildren(QtWidgets.QPushButton, "Download"):
        button.click()
    assert calls[6:] == [url for resource in RESOURCES for url in resource[-2:]]
    assert len(set(calls)) == 11


def test_author_home_visible_above_other_links_after_theme_and_scale(qtbot):
    # Qt's offscreen backend can run without fonts and assign a full em to every glyph.
    has_fonts = bool(QtGui.QFontDatabase().families())
    theme = ThemeManager(dark=True)
    page = AboutMePage(theme)
    qtbot.addWidget(page)
    page.resize(660, 680)
    page.show()
    for dark, scale in [(True, 1.0), (False, 1.25), (True, 0.75)]:
        theme.set_theme(dark)
        theme.set_scale(scale)
        page.resize(round(660 * scale), round(680 * scale))
        QtWidgets.QApplication.processEvents()
        assert page.minimumSizeHint().width() <= round(660 * scale)
        assert page._avatar.width() == theme.styles._px(86)
        domain = page.domain
        visit = page.visit_btn
        assert domain.isVisible() and visit.isVisible()
        assert domain.mapTo(page, domain.rect().topRight()).x() < visit.mapTo(page, QtCore.QPoint()).x()
        bottom = visit.mapTo(page, visit.rect().bottomRight()).y()
        for button in page.findChildren(QtWidgets.QPushButton):
            if button not in (domain, visit):
                assert button.mapTo(page, QtCore.QPoint()).y() > bottom
            if has_fonts:
                assert button.width() >= button.fontMetrics().horizontalAdvance(button.text())
