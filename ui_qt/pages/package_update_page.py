"""整合包更新中心页面 + PackageApplyWorker（plan §5）。

PackageUpdatePage：卡片式布局，展示当前环境 + manifest 摘要 + 4 类 item 卡片（可勾选），
加载入口（本地文件 / URL / 粘贴 JSON），跑完显示 report 卡片。

PackageApplyWorker：把同步的 PackageUpdateService.apply() 包成异步 worker（plan §6.5.1）。
信号发回主线程，worker 内部绝不直接碰 widget（Qt 线程安全）。

主题：所有配色走 theme_manager.colors，禁硬编码 #rrggbb（AGENTS.md 主题规范）。
"""
from __future__ import annotations

from core.i18n import tr
import os
from typing import Any

from PyQt5 import QtCore, QtWidgets

from .base_page import BasePage
from ui_qt.visual_icons import set_line_icon
from ui_qt.widgets import PrimaryButton, SecondaryButton
from ui_qt.widgets.dialog_helper import DialogHelper


# item kind → 风险徽章文案
_RISK_BADGE = {
    "core": (tr("package_update.high_risk"), "high"),
    "model": (tr("package_update.medium_risk"), "medium"),
    "plugin": (tr("package_update.low_risk"), "low"),
    "dependency": (tr("package_update.low_risk"), "low"),
}

# status → 报告卡片 marker
_STATUS_MARKER = {
    "ok": "✓", "ok_at_alt_path": "≈", "skipped": "⏭", "not_applicable": "○",
    "failed": "✗", "manual_required": "⏸", "pending": "·", "in_progress": "…",
}


class PackageApplyWorker(QtCore.QObject):
    """把同步的 PackageUpdateService.apply() 包成异步 worker。

    信号发回主线程；worker 内部绝不直接碰 widget（plan §6.5.1）。
    生命周期：page 持有引用（self._worker = worker），否则 Python GC 后 Qt 信号断；
    finished 触发后 thread.quit()+wait() 在 finally 做。
    """

    item_progress = QtCore.pyqtSignal(str, str, dict)  # (item_id, status, payload)
    finished = QtCore.pyqtSignal(dict)                 # (report)

    def __init__(self, service, manifest, item_ids=None, manual_decisions=None,
                 auto_yes=False, confirm_env_mismatch=None):
        super().__init__()
        self._service = service
        self._manifest = manifest
        self._item_ids = item_ids
        self._manual_decisions = manual_decisions or {}
        self._auto_yes = auto_yes
        self._confirm = confirm_env_mismatch
        self._thread = QtCore.QThread()
        self.moveToThread(self._thread)
        self._thread.started.connect(self._run)
        # 线程跑完自动清理（plan §6.5.1：不在 _run 的 finally 里调 thread.wait，会死锁）。
        # finished 信号 → quit 事件循环 → 线程真正退出后 deleteLater 释放 worker。
        self.finished.connect(self._thread.quit)
        self._thread.finished.connect(self.deleteLater)

    def start(self):
        self._thread.start()

    @QtCore.pyqtSlot()
    def _run(self):
        """在工作线程里跑 apply()。

        ⚠️ 不在 finally 里调 self._thread.quit()/wait() —— 那样 QThread 的事件循环会被
        自己卡死（slot 在自己的线程里跑，wait 等自己退出 = 死锁）。清理由主线程的
        finished 信号链完成：finished → thread.quit → thread.finished → deleteLater。
        """
        try:
            report = self._service.apply(
                self._manifest,
                item_ids=self._item_ids,
                manual_decisions=self._manual_decisions,
                auto_yes=self._auto_yes,
                confirm_env_mismatch=self._confirm,
                on_item=lambda iid, status, payload: self.item_progress.emit(iid, status, payload),
            )
            self.finished.emit(report)
        except Exception as e:
            self.finished.emit({"error": str(e), "summary": {"failed": 1}, "items": [],
                                "exit_hint": 1})


class PackageUpdatePage(BasePage):
    """整合包更新中心页面（plan §5.2 卡片式布局）。"""

    def __init__(self, app, theme_manager, parent=None):
        super().__init__(theme_manager, parent)
        self.app = app
        self._page_title_refs = []

        _styles = theme_manager.styles if theme_manager else None
        self._px = _styles._px if _styles else (lambda b: b)
        self._pt = _styles._pt if _styles else (lambda b: b)

        self._manifest: dict | None = None
        self._manifest_source: str = ""
        self._item_checkboxes: dict[str, QtWidgets.QCheckBox] = {}
        self._model_decisions: dict[str, QtWidgets.QCheckBox] = {}  # model item_id → 「我已下载」
        self._worker: PackageApplyWorker | None = None
        self._apply_task_id: str | None = None
        self._apply_env_token: int = 0

        self._setup_ui()
        self.update_theme()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _setup_ui(self):
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(self._px(16), self._px(16), self._px(16), self._px(16))
        layout.setSpacing(self._px(12))

        # 标题
        title = QtWidgets.QLabel(tr("package_update.comfyui_mie_package_updates"))
        title.setStyleSheet(f"font-size: {self._pt(18)}pt; font-weight: bold;")
        self._title_label = title
        layout.addWidget(title)

        # 当前环境信息
        self._env_label = QtWidgets.QLabel("")
        self._env_label.setWordWrap(True)
        layout.addWidget(self._env_label)

        # 加载入口
        load_box = QtWidgets.QHBoxLayout()
        self._btn_file = SecondaryButton(tr("package_update.choose_local_file"), self.theme_manager.styles)
        self._btn_file.clicked.connect(self._on_load_file)
        self._btn_url = SecondaryButton(tr("package_update.load_from_url"), self.theme_manager.styles)
        self._btn_url.clicked.connect(self._on_load_url)
        self._btn_paste = SecondaryButton(tr("package_update.paste_json"), self.theme_manager.styles)
        self._btn_paste.clicked.connect(self._on_load_paste)
        load_box.addWidget(self._btn_file)
        load_box.addWidget(self._btn_url)
        load_box.addWidget(self._btn_paste)
        load_box.addStretch()
        layout.addLayout(load_box)

        # manifest 摘要
        self._summary_label = QtWidgets.QLabel("")
        self._summary_label.setWordWrap(True)
        self._summary_label.setVisible(False)
        layout.addWidget(self._summary_label)

        # items 滚动区
        self._items_container = QtWidgets.QVBoxLayout()
        self._items_widget = QtWidgets.QWidget()
        self._items_widget.setLayout(self._items_container)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self._items_widget)
        layout.addWidget(scroll, stretch=1)

        # 底部按钮
        bottom = QtWidgets.QHBoxLayout()
        self._btn_select_all = SecondaryButton(tr("common.select_all"), self.theme_manager.styles)
        self._btn_select_all.clicked.connect(self._on_select_all)
        self._btn_select_none = SecondaryButton(tr("package_update.clear_selection"), self.theme_manager.styles)
        self._btn_select_none.clicked.connect(self._on_select_none)
        self._btn_apply = PrimaryButton(tr("package_update.apply_selected"), self.theme_manager.styles)
        self._btn_apply.clicked.connect(self._on_apply)
        bottom.addWidget(self._btn_select_all)
        bottom.addWidget(self._btn_select_none)
        bottom.addStretch()
        bottom.addWidget(self._btn_apply)
        layout.addLayout(bottom)

        # report 区（跑完显示）
        self._report_label = QtWidgets.QLabel("")
        self._report_label.setWordWrap(True)
        self._report_label.setVisible(False)
        layout.addWidget(self._report_label)

        self._refresh_env_display()
        self._update_apply_actions()

    # ------------------------------------------------------------------
    # 主题
    # ------------------------------------------------------------------

    def update_theme(self, theme_styles=None):
        super().update_theme(theme_styles)
        styles = theme_styles or self.theme_manager.styles
        c = self.theme_manager.colors
        # 标题
        self._title_label.setStyleSheet(
            f"font-size: {self._pt(18)}pt; font-weight: bold; color: {c.get('label')};")
        # env label
        self._env_label.setStyleSheet(f"color: {c.get('label_muted')};")
        self._summary_label.setStyleSheet(f"color: {c.get('label')};")
        self._report_label.setStyleSheet(f"color: {c.get('label')};")
        # 按钮
        self._btn_apply.setStyleSheet(styles.primary_button_style())
        set_line_icon(self._btn_apply, "launch", styles, color="#FFFFFF")
        for btn in (self._btn_file, self._btn_url, self._btn_paste,
                    self._btn_select_all, self._btn_select_none):
            btn.setStyleSheet(styles.secondary_button_style())
        for badge in self.findChildren(QtWidgets.QLabel, "PackageRiskBadge"):
            self._style_risk_badge(badge, styles)
        self._items_widget.setStyleSheet(self._item_card_style(styles))

    def _on_theme_changed(self, styles):
        self.update_theme(styles)

    def _item_card_style(self, styles):
        c = styles.c
        return f"""
            QFrame#PackageItemCard {{
                background: {c.get('card_bg')};
                border: 1px solid {c.get('card_border')};
                border-radius: {self._px(8)}px;
            }}
            QLabel#PackageItemTitle {{
                background: transparent;
                color: {c.get('label')};
                font: bold {self._pt(11)}pt "Microsoft YaHei UI";
            }}
            QLabel#PackageItemDetail {{
                background: transparent;
                color: {c.get('label_muted')};
                font-size: {self._pt(9)}pt;
            }}
        """

    def _style_risk_badge(self, badge, styles):
        level = badge.property("riskLevel")
        ink = styles.c.get(f"risk_{level}_text")
        bg = styles.c.get(f"risk_{level}_bg")
        badge.setStyleSheet(
            f"color: {ink}; background: {bg}; border-radius: {self._px(7)}px;"
            f" padding: {self._px(2)}px {self._px(8)}px; font-size: {self._pt(9)}pt;"
            " font-weight: bold;"
        )

    # ------------------------------------------------------------------
    # 当前环境显示
    # ------------------------------------------------------------------

    def _refresh_env_display(self):
        try:
            cfg = self.app.config
            envs = cfg.get("environments", [])
            aid = cfg.get("active_env_id", "")
            name = next((e.get("name", "") for e in envs if e.get("id") == aid), "?")
            paths = self.app.get_active_paths() if hasattr(self.app, "get_active_paths") else {}
            root = paths.get("comfyui_root", "?")
            self._env_label.setText(tr("package_update.environment_comfyui_root", name=name, root=root))
        except Exception:
            self._env_label.setText(tr("package_update.environment_unavailable"))

    # ------------------------------------------------------------------
    # 加载入口
    # ------------------------------------------------------------------

    def _svc(self):
        return self.app.services.package

    def _on_load_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, tr("package_update.choose_manifest"), "", "JSON (*.json);;All Files (*)")
        if not path:
            return
        try:
            manifest, resolved = self._svc().load_source(path)
        except ValueError as e:
            DialogHelper.show_error(self, tr("common.load_failed"), str(e))
            return
        # 与 _on_load_url / _on_load_paste 入口对齐：本地文件也要 validate
        # 否则篡改 / 损坏的本地 manifest 一路走到 apply 阶段才报错（issue 3）
        ok, err = self._svc().validate(manifest)
        if not ok:
            DialogHelper.show_error(self, tr("common.invalid_manifest"), err or "")
            return
        self._set_manifest(manifest, tr("package_update.file", resolved=resolved))

    def _on_load_url(self):
        from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog
        dlg = CustomConfirmDialog(
            self, title=tr("package_update.load_from_url_2"), content=tr("package_update.paste_the_https_url_of_the"),
            buttons=[{"text": tr("common.cancel"), "role": "normal"}, {"text": tr("package_update.load"), "role": "primary"}],
            show_input=True, input_placeholder="https://...",
            theme_manager=self.theme_manager, min_width=480)
        if dlg.exec_() != QtWidgets.QDialog.Accepted or dlg.get_result() != 1:
            return
        url = dlg.get_input_text().strip()
        if not url:
            return
        try:
            manifest, resolved = self._svc().load_source(url)
        except ValueError as e:
            DialogHelper.show_error(self, tr("common.load_failed"), str(e))
            return
        ok, err = self._svc().validate(manifest)
        if not ok:
            DialogHelper.show_error(self, tr("common.invalid_manifest"), err or "")
            return
        self._set_manifest(manifest, f"URL: {resolved}")

    def _on_load_paste(self):
        from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog
        dlg = CustomConfirmDialog(
            self, title=tr("package_update.paste_json"), content=tr("package_update.paste_the_full_json_manifest"),
            buttons=[{"text": tr("common.cancel"), "role": "normal"}, {"text": tr("package_update.load"), "role": "primary"}],
            show_input=True, input_placeholder='{"manifest_version": 1, ...}',
            theme_manager=self.theme_manager, min_width=520)
        if dlg.exec_() != QtWidgets.QDialog.Accepted or dlg.get_result() != 1:
            return
        text = dlg.get_input_text().strip()
        if not text:
            return
        try:
            from core.package_manifest import load_manifest_from_text
            manifest = load_manifest_from_text(text)
        except Exception as e:
            DialogHelper.show_error(self, tr("package_update.could_not_parse_json"), str(e))
            return
        ok, err = self._svc().validate(manifest)
        if not ok:
            DialogHelper.show_error(self, tr("common.invalid_manifest"), err or "")
            return
        self._set_manifest(manifest, tr("package_update.pasted_json"))

    # ------------------------------------------------------------------
    # manifest 设置 + 渲染卡片
    # ------------------------------------------------------------------

    def _set_manifest(self, manifest: dict, source: str):
        self._manifest = manifest
        self._manifest_source = source
        self._render_summary()
        self._render_items()
        self._report_label.setVisible(False)

    def _render_summary(self):
        m = self._manifest
        name = m.get("name") or m.get("id") or "(unnamed)"
        mid = m.get("id", "?")
        n = len(m.get("items", []))
        notes = m.get("notes_text", "")
        text = tr("package_update.source_items", name=name, mid=mid, _manifest_source=self._manifest_source, n=n)
        if notes:
            text += tr("package_update.notes", value1=notes[:200])
        self._summary_label.setText(text)
        self._summary_label.setVisible(True)

    def _render_items(self):
        # 清空旧卡片
        self._item_checkboxes.clear()
        self._model_decisions.clear()
        while self._items_container.count():
            w = self._items_container.takeAt(0).widget()
            if w:
                w.deleteLater()
        m = self._manifest
        for item in (m or {}).get("items", []):
            card = self._build_item_card(item)
            self._items_container.addWidget(card)
        self._items_container.addStretch()
        self._update_apply_actions()

    def _build_item_card(self, item: dict) -> QtWidgets.QWidget:
        kind = item.get("kind", "?")
        iid = item.get("id", "?")
        title = item.get("title", iid)
        card = QtWidgets.QFrame()
        card.setObjectName("PackageItemCard")
        card_layout = QtWidgets.QVBoxLayout(card)
        card_layout.setContentsMargins(*(self._px(v) for v in (12, 9, 12, 9)))
        card_layout.setSpacing(self._px(5))

        top = QtWidgets.QHBoxLayout()
        title_label = QtWidgets.QLabel(f"[{kind}] {title}")
        title_label.setTextFormat(QtCore.Qt.PlainText)
        title_label.setWordWrap(True)
        title_label.setObjectName("PackageItemTitle")
        top.addWidget(title_label, 1)
        if kind in _RISK_BADGE:
            risk, level = _RISK_BADGE[kind]
            risk_label = QtWidgets.QLabel(risk)
            risk_label.setObjectName("PackageRiskBadge")
            risk_label.setProperty("riskLevel", level)
            self._style_risk_badge(risk_label, self.theme_manager.styles)
            top.addWidget(risk_label, 0, QtCore.Qt.AlignTop)
        cb = QtWidgets.QCheckBox(tr("package_update.apply_this_item"))
        cb.setChecked(True)
        cb.toggled.connect(self._update_apply_actions)
        self._item_checkboxes[iid] = cb
        top.addWidget(cb, 0, QtCore.Qt.AlignTop)
        card_layout.addLayout(top)

        # 详情（按 kind）
        detail = self._item_detail(item)
        if detail:
            dl = QtWidgets.QLabel(detail)
            dl.setObjectName("PackageItemDetail")
            dl.setTextFormat(QtCore.Qt.PlainText)
            dl.setWordWrap(True)
            card_layout.addWidget(dl)

        # model 项特有：「我已下载」复选框 + 链接按钮
        if kind == "model":
            self._add_model_controls(card_layout, item)

        return card

    def _item_detail(self, item: dict) -> str:
        kind = item.get("kind")
        if kind == "core":
            sel = item.get("selection", {})
            return tr("package_update.mode_target", value1=sel.get('mode'), value3=sel.get('ref', ''))
        if kind == "plugin":
            return f"action: {item.get('action')}    spec: {item.get('spec', tr("package_update.all"))}"
        if kind == "dependency":
            pkgs = item.get("packages", [])
            specs = [p.get("spec", "") for p in pkgs]
            return f"packages: {', '.join(specs)}"
        if kind == "model":
            dest = item.get("dest", {})
            links = item.get("links", [])
            link_text = " | ".join(l.get("label", l.get("url", "")) for l in links) or tr("package_update.no_link")
            return tr("package_update.link", value1=dest.get('category', '?'), value3=dest.get('filename', '?'), link_text=link_text)
        return ""

    def _add_model_controls(self, layout: QtWidgets.QVBoxLayout, item: dict):
        iid = item.get("id", "?")
        row = QtWidgets.QHBoxLayout()
        cb = QtWidgets.QCheckBox(tr("package_update.verify_download"))
        cb.toggled.connect(lambda checked, i=iid: self._on_model_verified(i, checked))
        self._model_decisions[iid] = cb
        row.addWidget(cb)
        # 打开链接按钮
        links = item.get("links", [])
        if links:
            btn_link = SecondaryButton(tr("package_update.open_link"), self.theme_manager.styles)
            btn_link.clicked.connect(lambda _, ls=links: self._open_first_link(ls))
            row.addWidget(btn_link)
        row.addStretch()
        layout.addLayout(row)

    def _open_first_link(self, links: list):
        from services.model_service import ModelService
        from ui_qt.widgets.dialog_helper import DialogHelper
        if not links:
            return
        url = links[0].get("url", "")
        # 安全护栏（issue 7）：page 层先过一次协议白名单，file:/javascript:/ms-windows-store:
        # 一律拦截（model_service 内部还会再校验一次，深层防御）。
        if not url.startswith(("http://", "https://")):
            DialogHelper.show_warning(
                self,
                tr("package_update.unsafe_link_protocol"),
                tr("package_update.blocked_a_non_http_s_link", value1=url[:80]),
            )
            return
        ms = getattr(self.app.services, "model", None)
        if ms is None:
            ms = ModelService(self.app)
        ms.open_link(url)

    def _on_model_verified(self, item_id: str, checked: bool):
        """「我已下载」勾选 → 调 verify_manual → 显示徽章。"""
        if not checked or not self._manifest:
            return
        item = next((i for i in self._manifest["items"] if i.get("id") == item_id), None)
        if not item:
            return
        try:
            ms = getattr(self.app.services, "model", None) or self._svc()._model_service()
            r = ms.verify_manual(item)
            status = r["status"]
            cb = self._model_decisions.get(item_id)
            if cb:
                marker = {"ok": tr("package_update.file_ready"), "missing": tr("package_update.file_missing"),
                          "checksum_mismatch": tr("package_update.sha_256_mismatch")}.get(status, status)
                cb.setText(tr("package_update.verify_download_2", marker=marker))
        except Exception as e:
            cb = self._model_decisions.get(item_id)
            if cb:
                cb.setText(tr("package_update.download_verification_failed", e=e))

    # ------------------------------------------------------------------
    # 全选 / 全不选
    # ------------------------------------------------------------------

    def _on_select_all(self):
        for cb in self._item_checkboxes.values():
            cb.setChecked(True)

    def _on_select_none(self):
        for cb in self._item_checkboxes.values():
            cb.setChecked(False)

    def _update_apply_actions(self):
        available = bool(self._item_checkboxes) and self._worker is None
        self._btn_select_all.setEnabled(available)
        self._btn_select_none.setEnabled(available)
        self._btn_apply.setEnabled(available and any(cb.isChecked() for cb in self._item_checkboxes.values()))

    # ------------------------------------------------------------------
    # apply
    # ------------------------------------------------------------------

    def _on_apply(self):
        if not self._manifest:
            DialogHelper.show_info(self, tr("package_update.not_loaded"), tr("package_update.load_a_manifest_first"))
            return
        # 组 item_ids + manual_decisions
        item_ids = [iid for iid, cb in self._item_checkboxes.items() if cb.isChecked()]
        if not item_ids:
            DialogHelper.show_info(self, tr("package_update.nothing_selected"), tr("package_update.select_at_least_one_item"))
            return
        manual_decisions: dict[str, str] = {}
        for iid, cb in self._model_decisions.items():
            if cb.isChecked():
                manual_decisions[iid] = "yes"

        # env-mismatch 弹窗回调（plan §6.5.3）
        def confirm_env(m):
            target = m.get("package_target", {})
            return DialogHelper.show_confirmation(
                self, tr("package_update.environment_mismatch"),
                tr("package_update.this_manifest_targets_your_environment_may", value1=target.get('channel', '?')))

        # 注册后台 task（plan §6.5.1：env 切换护栏自动生效）
        try:
            registry = self.app._bg_task_registry
            self._apply_task_id = registry.register(f"manifest:{self._manifest.get('id', '?')}")
        except Exception:
            self._apply_task_id = None
        self._apply_env_token = getattr(self.app, "_env_token", 0)

        self._worker = PackageApplyWorker(
            self._svc(), self._manifest,
            item_ids=item_ids, manual_decisions=manual_decisions,
            auto_yes=False, confirm_env_mismatch=confirm_env,
        )
        self._worker.item_progress.connect(self._on_item_progress)
        self._worker.finished.connect(self._on_apply_done)
        self._update_apply_actions()
        self._worker.start()

    def _on_item_progress(self, item_id: str, status: str, payload: dict):
        if self._apply_task_id is not None:
            try:
                # 维护 cursor：每收到一个非 in_progress 事件就推进，进度条才会动。
                # in_progress 是「开始」，ok/failed/... 是「完成」——只在完成时 +1。
                if status != "in_progress":
                    self._progress_cursor = getattr(self, "_progress_cursor", 0) + 1
                cur = getattr(self, "_progress_cursor", 0)
                total = len(self._item_checkboxes)
                self.app._bg_task_registry.update(
                    self._apply_task_id,
                    status=f"[{item_id}] {status}",
                    progress=(cur, total) if total > 0 else (0, 0),
                )
            except Exception:
                pass

    def _on_apply_done(self, report: dict):
        # has_failed 从 report 读（plan §4.3：仅 failed 触发，not_applicable/manual_required 不算）
        summary = report.get("summary", {})
        has_failed = summary.get("failed", 0) > 0
        # env_token 竞态防护（plan §6.5.2）
        if getattr(self.app, "_env_token", 0) != self._apply_env_token:
            self._persist_report(report)
            DialogHelper.show_info(
                self, tr("package_update.update_finished"),
                tr("package_update.manifest_finished_in_the_background_results", value1=report.get('manifest_id', '?')))
            self._cleanup_worker(has_failed)
            return
        self._render_report(report)
        self._persist_report(report)
        self._cleanup_worker(has_failed)

    def _render_report(self, report: dict):
        items = report.get("items", [])
        summary = report.get("summary", {})
        lines = [tr("package_update.results")]
        for it in items:
            status = it.get("status", "?")
            marker = _STATUS_MARKER.get(status, "?")
            iid = it.get("id", "?")
            suffix = ""
            if it.get("error"):
                suffix = f" — {it['error'][:60]}"
            lines.append(f"  {marker} {iid}: {status}{suffix}")
        # 汇总补全 v3.3 加的两个 status（ok_at_alt_path / not_applicable），否则用户看不到
        lines.append(
            tr("package_update.summary_ok_ok_at_alt_path", value1=summary.get('ok', 0), value3=summary.get('ok_at_alt_path', 0), value5=summary.get('skipped', 0), value7=summary.get('not_applicable', 0), value9=summary.get('failed', 0), value11=summary.get('manual_required', 0)))
        if report.get("error"):
            lines.append(tr("package_update.error", value1=report['error']))
        self._report_label.setText("\n".join(lines))
        self._report_label.setVisible(True)

    def _persist_report(self, report: dict):
        """落盘 report 到 launcher/manifests/runs/<run_id>.json（plan §6.7）。

        复用 PackageUpdateService.save_report（review 遗留 2），消除两处重复的
        json 序列化 + 路径拼接逻辑。失败时仅写 logger.warning，不抛。
        """
        try:
            self._svc().save_report(report)
        except Exception as e:
            logger = getattr(self.app, "logger", None)
            if logger is not None:
                try:
                    logger.warning(f"[package] report 持久化失败: {e}")
                except Exception:
                    pass

    def _cleanup_worker(self, has_failed: bool = False):
        """清理后台 task + worker 引用。has_failed 控制 registry.complete 的 error 标记
        （影响侧栏按钮是否显示警告，plan §6.5.1）。

        ⚠️ has_failed 必须由 caller 从 report['summary']['failed'] 读后传入 ——
        本方法拿不到 report（_on_apply_done 已渲染完才调这里）。
        """
        if self._apply_task_id is not None:
            try:
                self.app._bg_task_registry.complete(self._apply_task_id, error=has_failed)
                self.app._bg_task_registry.remove(self._apply_task_id)
            except Exception:
                pass
            self._apply_task_id = None
        # worker 引用释放交给 thread.finished → deleteLater（见 PackageApplyWorker.__init__）；
        # 这里只解引用，让 Python 侧不再 hold，Qt 侧 deleteLater 接管。
        self._worker = None
        self._progress_cursor = 0
        self._update_apply_actions()
