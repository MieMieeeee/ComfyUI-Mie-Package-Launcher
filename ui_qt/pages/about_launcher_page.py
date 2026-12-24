"""
关于启动器页面
"""

from core.i18n import language, tr
from PyQt5 import QtWidgets, QtCore, QtGui
from .base_page import BasePage
from ui_qt.widgets import LinkButton
from ui_qt.theme_styles import ThemeStyles


class AboutLauncherPage(BasePage):
    """关于启动器页面"""

    def __init__(self, app, theme_manager, parent=None):
        super().__init__(theme_manager, parent)
        _styles = theme_manager.styles if theme_manager else None
        self._px = _styles._px if _styles else (lambda b: b)
        self._pt = _styles._pt if _styles else (lambda b: b)
        self.app = app
        self._checking_update = False
        self._setup_ui()

    def _setup_ui(self):
        """设置 UI"""
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(25, 25, 25, 25)
        layout.setSpacing(15)

        # 外部容器
        outer = QtWidgets.QHBoxLayout()
        outer.addStretch(1)

        container = QtWidgets.QFrame()
        container.setObjectName("ContentWrapper")
        container.setStyleSheet("background: transparent; border: none;")
        container.setMaximumWidth(self._px(800))

        # 内容区域
        inner_layout = QtWidgets.QVBoxLayout(container)
        inner_layout.setContentsMargins(20, 10, 20, 10)
        inner_layout.setSpacing(10)

        # 英雄卡片
        hero_card = self._create_hero_card()
        inner_layout.addWidget(hero_card)
        inner_layout.addSpacing(10)

        # 资源卡片（同关于我页面样式）

        # 启动器相关链接
        launcher_links = [
            {
                "icon": "commit",
                "text": tr("about_launcher.github_repository"),
                "url": "https://github.com/MieMieeeee/ComfyUI-Mie-Package-Launcher",
                "tooltip": tr("about_launcher.open_the_launcher_repository")
            },
            {
                "icon": "help",
                "text": tr("about_launcher.troubleshooting"),
                "url": "https://dcn8q5lcfe3s.feishu.cn/wiki/ELY2wwPgciIA56kS3eBciY4RnPd",
                "tooltip": tr("about_launcher.find_answers_to_common_questions")
            },
            {
                "icon": "info",
                "text": tr("about_launcher.report_an_issue"),
                "url": "https://github.com/MieMieeeee/ComfyUI-Mie-Package-Launcher/issues/new",
                "tooltip": tr("about_launcher.report_a_problem_or_request_a")
            },
            {
                "icon": "info",
                "text": tr("about_launcher.announcements"),
                "url": "internal:announcement",
                "tooltip": tr("about_launcher.read_the_latest_announcements"),
                "internal": True
            },
        ]

        resources_card = self._create_card(tr("about_comfyui.related_links"), launcher_links)
        inner_layout.addWidget(resources_card)
        inner_layout.addSpacing(15)

        # 更新检查卡片
        update_card = self._create_update_card()
        inner_layout.addWidget(update_card)

        inner_layout.addStretch(1)

        outer.addWidget(container)
        outer.addStretch(1)

        layout.addLayout(outer)

    def _create_hero_card(self):
        """创建英雄卡片"""
        from ui_qt.widgets.cards import HeroCard
        from ui import assets_helper as ASSETS

        card = HeroCard(tr("app.title"), self.theme_manager.styles, title_font_size=26)

        layout = card.layout()
        layout.setContentsMargins(0, 24, 0, 16)
        # 增大 spacing: 兔子和描述之间留足明确间距. 原来靠 minimumHeight 勉强塞下,
        # offscreen 算出 gap 仅 3px, 实际 Windows + DPI 缩放下字体/图标度量略大,
        # 3px 余量会变负 -> 兔子和描述重叠. 这里直接拉大 spacing 留足余量.
        layout.setSpacing(20)
        layout.setAlignment(QtCore.Qt.AlignTop | QtCore.Qt.AlignHCenter)
        # minimumHeight 留足余量 (标题 + 兔子 180 + 描述 + 间距), 不靠刚好塞下.
        card.setMinimumHeight(self._px(420))

        # Logo (Rabbit Image)
        logo_label = QtWidgets.QLabel()
        logo_label.setAlignment(QtCore.Qt.AlignCenter)
        logo_label.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)
        logo_label.setStyleSheet("background: transparent;")

        # 尝试加载 Logo 图片
        rabbit_path = ASSETS.resolve_asset('rabbit.png')
        if rabbit_path and rabbit_path.exists():
            pix = QtGui.QPixmap(str(rabbit_path))
            if not pix.isNull():
                scaled = pix.scaled(self._px(180), self._px(180), QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
                logo_label.setPixmap(scaled)
                logo_label.setFixedSize(scaled.size())
            else:
                logo_label.setText("ComfyUI")
                logo_label.setStyleSheet(f"font: bold {self._pt(30)}pt 'Microsoft YaHei UI'; color: {self.theme_manager.colors.get('text')}; background: transparent;")
        else:
            logo_label.setStyleSheet(f"""
                QLabel {{
                    font: bold {self._pt(30)}pt "Microsoft YaHei UI";
                    color: {self.theme_manager.colors.get('text')};
                    background: transparent;
                }}
            """)

        layout.addWidget(logo_label, 0, QtCore.Qt.AlignHCenter)

        # 描述文本和版本信息

        muted_color = self.theme_manager.colors.get('label_muted')

        desc = QtWidgets.QLabel(
            tr("about_launcher.a_lightweight_launcher_for_comfyui_manage", value1=self._pt(10), muted_color=muted_color)
        )
        desc.setStyleSheet("background: transparent;")
        desc.setWordWrap(True)
        desc.setAlignment(QtCore.Qt.AlignCenter)
        try:
            desc.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        except Exception:
            pass

        content = QtWidgets.QWidget()
        content.setStyleSheet("background: transparent;")
        content_layout = QtWidgets.QVBoxLayout(content)
        content_layout.setAlignment(QtCore.Qt.AlignCenter)
        # 对称小 margins, 不再收窄描述行宽 (原 40/30 非对称把文字挤在窄区).
        content_layout.setContentsMargins(10, 0, 10, 0)
        content_layout.setSpacing(10)
        content_layout.addWidget(desc)

        layout.addWidget(content)

        return card

    def _create_card(self, title: str, links: list):
        """创建链接卡片（同关于我页面样式）"""
        from ui_qt.widgets.cards import InfoCard
        card = InfoCard(title=title, theme_styles=self.theme_manager.styles)
        for item in links:
            # 创建链接按钮
            btn = LinkButton(text=item["text"], theme_styles=self.theme_manager.styles, icon_name=item["icon"])
            btn.setToolTip(item.get("tooltip", item["text"]))
            if item.get("internal", False):
                btn.clicked.connect(lambda _, u=item["url"]: self._handle_link_click(u))
            else:
                btn.clicked.connect(lambda _, u=item["url"]: self._handle_link_click(u))
            try:
                if card.layout():
                    card.layout().addWidget(btn)
            except Exception:
                pass
        return card

    def _create_update_card(self):
        """创建更新检查卡片"""
        from ui_qt.widgets.cards import InfoCard
        from ui_qt.widgets.buttons import PrimaryButton

        card = InfoCard(title=tr("common.launcher_updates"), theme_styles=self.theme_manager.styles)

        # 内容容器
        content = QtWidgets.QWidget()
        content.setStyleSheet("background: transparent;")
        rows = QtWidgets.QVBoxLayout(content)
        rows.setContentsMargins(0, 8, 0, 8)
        rows.setSpacing(self._px(10))
        layout = QtWidgets.QHBoxLayout()
        rows.addLayout(layout)
        layout.setSpacing(12)

        # 版本信息
        version_str = self._get_version_display()
        version_label = QtWidgets.QPushButton(tr("about_launcher.current_version", version_str=version_str))
        version_label.setObjectName("launcherVersionCopy")
        version_label.setFlat(True)
        version_label.setCursor(QtCore.Qt.PointingHandCursor)
        version_label.setToolTip(tr("about_launcher.click_to_copy_the_version_and"))
        version_label.setAccessibleName(tr("about_launcher.copy_launcher_version_and_build_time"))
        version_label.setStyleSheet(f"""
            QPushButton {{
                color: {self.theme_manager.colors.get('text', '#E5E7EB')};
                font: {self._pt(10)}pt "Microsoft YaHei UI";
                background: transparent;
                text-align: left;
            }}
            QPushButton:hover, QPushButton:focus {{ text-decoration: underline; }}
        """)

        def copy_version():
            QtWidgets.QApplication.clipboard().setText(version_str)
            QtWidgets.QToolTip.showText(
                version_label.mapToGlobal(version_label.rect().bottomLeft()), tr("about_launcher.copied"), version_label)

        version_label.clicked.connect(copy_version)
        layout.addWidget(version_label)
        layout.addStretch()

        # 检查更新按钮
        self.btn_check_update = QtWidgets.QPushButton(tr("common.check_for_updates"))
        self.btn_check_update.setCursor(QtCore.Qt.PointingHandCursor)
        btn_bg = self.theme_manager.colors.get('btn_primary_bg', '#6366F1')
        btn_hover = self.theme_manager.colors.get('btn_primary_hover', '#818CF8')
        btn_text = '#FFFFFF'
        self.btn_check_update.setStyleSheet(f"""
            QPushButton {{
                background-color: {btn_bg};
                color: {btn_text};
                border: none;
                border-radius: 6px;
                padding: 8px 16px;
                font: bold {self._pt(10)}pt "Microsoft YaHei UI";
            }}
            QPushButton:hover {{
                background-color: {btn_hover};
            }}
            QPushButton:disabled {{
                background-color: {self.theme_manager.colors.get('btn_secondary_bg', '#374151')};
                color: {self.theme_manager.colors.get('label_muted', '#9CA3AF')};
            }}
        """)
        self.btn_check_update.clicked.connect(self._check_for_update)
        layout.addWidget(self.btn_check_update)

        self.update_source_combo = None
        service = getattr(getattr(self.app, "services", None), "launcher_update", None)
        if service and service.get_current_channel() == service.CHANNEL_STABLE:
            from ui_qt.widgets.custom import NoWheelComboBox

            row = QtWidgets.QHBoxLayout()
            label = QtWidgets.QLabel(tr("about_launcher.update_source"))
            label.setStyleSheet(f"color: {self.theme_manager.colors.get('text', '#E5E7EB')};")
            combo = self.update_source_combo = NoWheelComboBox()
            combo.setAccessibleName(label.text())
            combo.setStyleSheet(self.theme_manager.styles.input_style())
            label.setBuddy(combo)
            default = "GitHub" if language() == "en" else "Gitee"
            combo.addItem(tr("about_launcher.source_auto", source=default), "auto")
            for name in ("Gitee", "GitHub"):
                combo.addItem(tr("about_launcher.prefer_source", source=name), name.lower())
            combo.setCurrentIndex(combo.findData(service.source_preference()))
            combo.setToolTip(tr("about_launcher.source_hint"))
            combo.activated.connect(self._change_update_source)
            row.addWidget(label)
            row.addWidget(combo, 1)
            rows.addLayout(row)

        try:
            if card.layout():
                card.layout().addWidget(content)
        except Exception:
            pass

        return card

    def _change_update_source(self, index):
        from ui_qt.widgets.dialog_helper import DialogHelper

        service = self.app.services.launcher_update
        combo = self.update_source_combo
        old = service.source_preference()
        choice = combo.itemData(index)
        if choice != old:
            try:
                service.set_source_preference(choice)
            except Exception as exc:
                combo.setCurrentIndex(combo.findData(old))
                import logging
                logging.getLogger("comfyui_launcher").warning("Could not save launcher update source: %s", exc)
                DialogHelper.show_error(self.window(), tr("about_launcher.update_source"),
                                        tr("about_launcher.source_save_failed"))

    def _set_checking(self, checking):
        self._checking_update = checking
        self.btn_check_update.setEnabled(not checking)
        self.btn_check_update.setText(tr("about_launcher.checking") if checking else tr("common.check_for_updates"))
        if self.update_source_combo is not None:
            self.update_source_combo.setEnabled(not checking)

    def _get_version_only(self) -> str:
        """只获取版本号：代码常量 + build_parameters.json 的 built_at 拼展示。"""
        try:
            from core.version import LAUNCHER_VERSION
            from core.build_meta import (
                actual_build_time, format_version_display,
            )
            return format_version_display(LAUNCHER_VERSION, actual_build_time())
        except Exception:
            return "Dev Build"

    def _get_version_display(self) -> str:
        return self._get_version_only()

    def check_on_startup(self):
        self._check_for_update(silent=True)

    def _check_for_update(self, *, silent=False):
        """检查更新"""
        if self._checking_update:
            return

        self._set_checking(True)

        import threading

        def worker():
            try:
                if hasattr(self.app, 'services') and hasattr(self.app.services, 'launcher_update'):
                    info = self.app.services.launcher_update.check_update()
                else:
                    info = None

                def on_result():
                    self._set_checking(False)

                    if info and info.get("has_update"):
                        self._show_update_dialog(info)
                    elif silent:
                        return
                    elif info and info.get("reason") == "not_configured":
                        # 更新服务尚未配置（404）
                        from ui_qt.widgets.dialog_helper import DialogHelper
                        DialogHelper.show_info(
                            self.window(),
                            tr("common.check_for_updates"),
                            tr("about_launcher.current_version_no_update_information_available", value1=info.get('current', '?'))
                        )
                    elif info:
                        # 已是最新版本
                        from ui_qt.widgets.dialog_helper import DialogHelper
                        DialogHelper.show_info(
                            self.window(),
                            tr("common.check_for_updates"),
                            tr("about_launcher.you_have_the_latest_version", value1=info.get('current', '?'))
                        )
                    else:
                        from ui_qt.widgets.dialog_helper import DialogHelper
                        DialogHelper.show_warning(
                            self.window(),
                            tr("common.check_for_updates"),
                            tr("about_launcher.update_check_failed_check_your_connection")
                        )

                self.app.ui_post(on_result)

            except Exception as e:
                def on_error(error=str(e)):
                    self._set_checking(False)
                    if not silent:
                        from ui_qt.widgets.dialog_helper import DialogHelper
                        DialogHelper.show_warning(self.window(), tr("common.check_for_updates"), tr("about_launcher.update_check_failed", error=error))
                self.app.ui_post(on_error)

        threading.Thread(target=worker, daemon=True).start()

    def _show_update_dialog(self, info: dict):
        """显示更新对话框"""
        from ui_qt.widgets.update_dialog import UpdateDialog

        sources = self.app.services.launcher_update.download_sources(info)
        dialog = UpdateDialog(
            parent=self.window(),
            update_info={**info, "download_sources": sources},
            theme_manager=self.theme_manager
        )

        # 连接信号
        dialog.downloadRequested.connect(lambda url: self._start_download(dialog, info, url))

        if dialog.exec_() == dialog.Accepted:
            self.app.restart_for_update()

    def _start_download(self, dialog, info: dict, url: str):
        """开始下载更新"""
        import threading

        def worker():
            try:
                service = self.app.services.launcher_update

                expected_sha256 = info.get("sha256", "")
                expected_size = info.get("file_size", 0)

                # 定义进度回调
                def on_progress(current, total):
                    self.app.ui_post(lambda: dialog.set_progress(current, total))

                downloaded_file = service.download_update(url, on_progress, expected_sha256, expected_size)

                if downloaded_file:
                    # 准备更新
                    if service.prepare_update(downloaded_file, expected_sha256, info["latest"]):
                        self.app.ui_post(lambda: dialog.show_complete())
                    else:
                        self.app.ui_post(lambda: dialog.show_error(tr("about_launcher.could_not_prepare_the_update")))
                else:
                    self.app.ui_post(lambda: dialog.show_error(tr("about_launcher.try_again_or_change_the_download")))

            except Exception as e:
                self.app.ui_post(lambda error=str(e): dialog.show_error(error))

        threading.Thread(target=worker, daemon=True).start()

    def _handle_link_click(self, url: str):
        """处理链接点击"""

        if url == "internal:announcement":
            # 显示公告
            try:
                if hasattr(self.app, 'services') and hasattr(self.app.services, 'announcement'):
                    self.app.services.announcement.show_cached_popup()
                else:
                    from ui_qt.widgets.dialog_helper import DialogHelper
                    DialogHelper.show_info(self.window(), tr("notice.title"), tr("about_launcher.announcements_are_unavailable"))
            except Exception:
                pass
        else:
            # 打开外部链接
            try:
                from PyQt5.QtGui import QDesktopServices
                from PyQt5.QtCore import QUrl
                QDesktopServices.openUrl(QUrl(url))
            except Exception:
                pass

    def _get_build_badge_str(self):
        """获取构建版本字符串"""
        try:
            from pathlib import Path
            import json, sys
            p_base = Path(getattr(self, "base_root", Path.cwd()))
            candidates = []
            try:
                candidates.append(Path(getattr(sys, "_MEIPASS", "")) / "build_parameters.json")
            except Exception:
                pass
            try:
                candidates.append(Path(sys.executable).resolve().parent / "build_parameters.json")
            except Exception:
                pass
            try:
                candidates.append(p_base / "build_parameters.json")
                candidates.append(p_base / "launcher" / "build_parameters.json")
                candidates.append(Path(__file__).resolve().parents[1] / "build_parameters.json")
            except Exception:
                pass
            target = None
            for p in candidates:
                try:
                    if p and p.exists():
                        target = p
                        break
                except Exception:
                    pass
            if target and target.exists():
                with open(target, "r", encoding="utf-8") as f:
                    params = json.load(f) or {}
                ver = str(params.get("version") or "").strip()
                suf = str(params.get("suffix") or "").strip()
                if ver and suf:
                    return f"{ver} {suf}"
                if ver:
                    return f"{ver}"
                if suf:
                    return suf
        except Exception:
            pass
        return "Dev Build"

    def update_theme(self, theme_styles: ThemeStyles):
        """更新主题样式"""
        super().update_theme(theme_styles)
        # 更新英雄卡片和CTA单元卡片样式
        try:
            # 遍历顶层布局内的所有控件，更新卡片样式
            layout = self.layout()
            if layout:
                def _update_widget_styles(item):
                    w = item.widget()
                    if w and hasattr(w, "update_theme"):
                        try:
                            w.update_theme(self.theme_manager.styles)
                        except Exception:
                            pass
                    child_layout = item.layout()
                    if child_layout:
                        for i in range(child_layout.count()):
                            _update_widget_styles(child_layout.itemAt(i))
                for i in range(layout.count()):
                    _update_widget_styles(layout.itemAt(i))
        except Exception:
            pass
