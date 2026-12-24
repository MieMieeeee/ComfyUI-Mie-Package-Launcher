"""H3 短剧工作台页 (启停 / 端口 / 日志).

服务本体是 ComfyUI-Mie-H3-Engine 自带的 Flask 工作台 (webapp/__main__.py),
启动器把它当伴生服务管 (core.companion.h3_runtime).

与 openjutsu 页的差异:
  - 工作台可离线管理资产和剧本，提交渲染需要 ComfyUI，启动时可选联启。
  - 单端口 (app 8200), 没有 proxy 中转.
  - 更新引擎后重启 ComfyUI，以加载新版自定义节点。
  - 端口可改 (services.h3-engine.port), 引擎侧认 MIE_WEB_PORT.

主题: 所有配色走 theme_manager token, 禁硬编码 #rrggbb (AGENTS.md 规范).
"""
from __future__ import annotations

from core.i18n import tr
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Optional

from PyQt5 import QtCore, QtGui, QtWidgets

from .companion_service_page import CompanionServicePage
from ui_qt.widgets.dialog_helper import DialogHelper
from ui_qt.log_viewer import LogTailer, read_tail_lines, VirtualTerminal, strip_ansi


STATE_NOT_INSTALLED = "not_installed"
STATE_NO_DEPS = "no_deps"
STATE_READY = "ready"
STATE_RUNNING = "running"
STATE_STARTING = "starting"
STATE_STOPPING = "stopping"
STATE_CHECKING = "checking"
STATE_WAITING_COMFYUI = "waiting_comfyui"
STATE_DOWNLOADING = "downloading"        # 下载 H3 引擎中
STATE_INSTALLING_DEPS = "installing_deps"  # 安装 pip 依赖中
STATE_UPDATING = "updating"              # git 更新中
STATE_REMOVING = "removing"

_BUSY_STATES = frozenset({
    STATE_CHECKING, STATE_WAITING_COMFYUI, STATE_STARTING, STATE_STOPPING,
    STATE_DOWNLOADING, STATE_INSTALLING_DEPS, STATE_UPDATING, STATE_REMOVING,
})

_RECENT_HISTORY_LINES = 500
_BATCH_INTERVAL_MS = 50

_RESTART_NOTES = {
    "idle": (tr("h3.restart_comfyui_after_updating_the_engine"), None),
    "checking": (tr("h3.restarting_comfyui_checking_the_queue_and"), "table_selected"),
    "starting": (tr("h3.starting_comfyui_waiting_for_the_service"), "table_selected"),
    "launching": (tr("h3.starting_comfyui_h3_studio_will_start"), "table_selected"),
    "launched": (tr("h3.comfyui_is_ready"), "risk_low"),
    "launch_failed": (tr("h3.comfyui_startup_failed_h3_studio_did"), "risk_high"),
    "launch_cancelled": (tr("h3.canceled_startup_of_comfyui_and_h3"), "risk_medium"),
    "ready": (tr("h3.comfyui_restarted_and_is_ready"), "risk_low"),
    "timeout": (tr("h3.comfyui_is_still_running_but_did"), "risk_medium"),
    "failed": (tr("h3.comfyui_restart_failed_check_the_comfyui"), "risk_high"),
    "cancelled": (tr("h3.restart_canceled_h3_nodes_will_load"), "risk_medium"),
    "next_start": (tr("h3.h3_nodes_will_load_next_time"), None),
    "deferred": (tr("h3.comfyui_was_not_restarted_h3_nodes"), "risk_medium"),
}


def _line_emitter_cls():
    """_LineEmitter 延迟定义 (与 openjutsu/webui 页同构)."""
    class _LineEmitter(QtCore.QObject):
        line_received = QtCore.pyqtSignal(str)
    return _LineEmitter


_LineEmitter = _line_emitter_cls()


def read_h3_version(root) -> str:
    """H3 引擎版本显示字符串: git describe 优先, 回落「未安装」/「未知」.

    必须先验 <root>/.git 存在: git -C 对非 git 目录会**向上冒泡**找外层仓库,
    把恰好盖在外层仓库下的目录 describe 成别人的版本 (openjutsu 页踩过).
    """
    from pathlib import Path as _P
    if not root or not _P(root).exists():
        return tr("common.not_installed")
    try:
        if (_P(root) / ".git").exists():
            from utils.common import run_hidden
            r = run_hidden(["git", "-C", str(root), "describe", "--tags", "--always"],
                           capture_output=True, text=True, errors="ignore", timeout=10)
            if r.returncode == 0:
                v = (r.stdout or "").strip()
                if v:
                    return v
    except Exception:
        pass
    return tr("common.unknown")


class H3Page(CompanionServicePage):
    """H3 短剧工作台: 启停 / 端口 / 日志."""

    SERVICE_ID = "h3-engine"

    def __init__(self, app, theme_manager, parent=None):
        super().__init__(theme_manager, parent)
        self.app = app
        self._state: str = STATE_NOT_INSTALLED
        self._state_check_timer = None
        # 依赖探测缓存 (探测要 spawn python 验 import, 别每 5s 探一次)
        self._deps_cache_key: Optional[tuple] = None
        self._deps_cache_result: Optional[dict] = None
        # 日志 tail 状态 (复刻 openjutsu 页)
        self._tailer: Optional[LogTailer] = None
        self._emitter: Optional[_LineEmitter] = None
        self._batch_buffer: list[str] = []
        self._batch_timer: Optional[QtCore.QTimer] = None
        self._log_path: Optional[Path] = None
        self._history_loaded = False
        self._vt = VirtualTerminal()
        self._has_active_line = False
        self._setup_ui()
        self._refresh_state()
        self._start_log_tail()
        self.update_theme()
        self._start_status_polling()

    # ---------------- manager / registry ----------------

    def _mgr(self):
        from core.companion.manager import CompanionServiceManager
        return CompanionServiceManager(self.app, self.SERVICE_ID)

    def _spec(self):
        from core.companion.spec import BUILTIN_SERVICES
        return BUILTIN_SERVICES[self.SERVICE_ID]

    def _availability(self) -> dict:
        from core.companion import registry
        return registry.availability(self.app, self._spec())

    def _is_busy(self) -> bool:
        return self._state in _BUSY_STATES

    # ---------------- 主题 helper ----------------

    # ---------------- 配置读写 (services.h3-engine) ----------------

    def _svc_options(self) -> dict:
        cfg = getattr(self.app, "config", None)
        if isinstance(cfg, dict):
            svcs = cfg.get("services")
            if isinstance(svcs, dict):
                o = svcs.get(self.SERVICE_ID)
                if isinstance(o, dict):
                    return o
        return {}

    def _save_svc_option(self, key, value) -> None:
        try:
            cfg = getattr(self.app, "config", None)
            if not isinstance(cfg, dict):
                return
            svcs = cfg.setdefault("services", {})
            opts = svcs.setdefault(self.SERVICE_ID, {})
            opts[key] = value
            svc = getattr(self.app, "services", None)
            cfg_mgr = getattr(svc, "config", None) if svc else None
            if cfg_mgr is not None:
                saved = cfg_mgr.save(cfg)
                if saved is not None:
                    self.app.config = saved
        except Exception as e:
            try:
                self.app.logger.warning("保存 services.%s.%s 失败: %s",
                                        self.SERVICE_ID, key, e)
            except Exception:
                pass

    # ---------------- UI ----------------

    def _setup_ui(self):
        self._setup_service_ui(tr("common.h3_drama_studio"), self._svc_options, self._save_svc_option,
                               status_title=tr("h3.h3_studio_status"))
        self._btn_update.setToolTip(tr("h3.get_the_latest_h3_engine_code"))
        self._btn_remove.setToolTip(tr("h3.stop_h3_studio_and_comfyui_before"))
        self._asset_item = self._add_version_item(tr("h3.assets"), "archive", 1, 0, detail=True)
        self._keys_item = self._add_version_item(tr("h3.llm_keys"), "key", 2, 0, detail=True)
        self._settings_item = self._add_version_item(tr("h3.settings_file"), "settings", 3, 0, detail=True)
        self._restart_note = QtWidgets.QLabel()
        self._restart_note.setTextFormat(QtCore.Qt.PlainText)
        self._restart_note.setWordWrap(True)
        self._version_grid.addWidget(self._restart_note, 4, 0, 1, 4)
        self._restart_elapsed = QtCore.QElapsedTimer()
        self._restart_timer = QtCore.QTimer(self)
        self._restart_timer.timeout.connect(self._render_restart_note)
        self._set_restart_phase("idle")

    def _set_restart_phase(self, phase, detail=""):
        self._restart_phase = phase
        self._restart_note.setToolTip(detail)
        self._restart_time = QtCore.QTime.currentTime().toString("HH:mm:ss")
        if phase in ("checking", "launching"):
            self._restart_elapsed.start()
            self._restart_timer.start(1000)
        elif phase != "starting":
            self._restart_timer.stop()
        self._version_actions.parentWidget().setEnabled(not self._restart_timer.isActive())
        self._render_restart_note()
        self._style_restart_note(self.theme_manager.styles)

    def _render_restart_note(self):
        message, _ = _RESTART_NOTES[self._restart_phase]
        if self._restart_timer.isActive():
            message += tr("h3.s_elapsed", value1=self._restart_elapsed.elapsed() // 1000)
        elif self._restart_phase != "idle":
            message = f"{self._restart_time}  {message}"
        self._restart_note.setText(message)

    def _style_restart_note(self, styles):
        _, tone = _RESTART_NOTES[self._restart_phase]
        if not tone:
            self._style_version_note(self._restart_note, styles)
            return
        self._restart_note.setStyleSheet(
            f"color: {styles.c.get(tone + '_text')}; background: {styles.c.get(tone + '_bg')};"
            f"border-radius: {styles._px(6)}px; padding: {styles._px(3)}px {styles._px(8)}px;"
        )

    def update_theme(self, theme_styles=None):
        super().update_theme(theme_styles)
        self._style_restart_note(theme_styles or self.theme_manager.styles)

    def _setup_port_fields(self):
        self._port_edit = self._add_port(
            tr("h3.studio_port"), "port", 8200, tr("h3.lan_access_follows_the_launch_page"),
            self._svc_options, self._save_svc_option,
        )

    # ---------------- 状态机 ----------------

    def _detect_state(self) -> str:
        avail = self._availability()
        if not avail["available"]:
            return STATE_NOT_INSTALLED
        try:
            if self._mgr().is_running():
                return STATE_RUNNING
        except Exception:
            pass
        deps = self._deps_cached()
        if not deps.get("ok"):
            return STATE_NO_DEPS
        return STATE_READY

    def _deps_cached(self) -> dict:
        """依赖闸门 (带缓存): 入口 / 该环境 python / 资产库目录 / mie_* 依赖."""
        avail = self._availability()
        root = avail.get("root")
        if not root:
            return {"ok": False, "missing": [tr("h3.service_not_installed")]}
        key = (root,)
        if self._deps_cache_key == key and self._deps_cache_result is not None:
            return self._deps_cache_result
        try:
            from core.companion import h3_runtime
            paths = h3_runtime.resolve_paths(self.app)
            res = h3_runtime.check_deps(paths)
        except Exception:
            res = {"ok": False, "missing": [tr("h3.could_not_check_dependencies")]}
        self._deps_cache_key = key
        self._deps_cache_result = res
        return res

    def _reset_deps_cache(self):
        self._deps_cache_key = None
        self._deps_cache_result = None

    def _read_version(self) -> str:
        return read_h3_version(self._availability().get("root"))

    def _env_paths(self) -> dict:
        try:
            from core.companion import h3_runtime
            return h3_runtime.resolve_paths(self.app)
        except Exception:
            return {}

    def _refresh_state(self, force: bool = False):
        if self._is_busy() and not force:
            return
        self._set_state(self._detect_state())

    def _poll_status(self):
        if self._is_busy():
            return
        # 状态探测会一路走到 core/probe.py::find_pids_by_port_safe → Windows 上
        # 可能 spawn `netstat -ano` 并**同步等待**（几百 ms）。在 UI 主线程做这件事
        # = 每 5 秒把主线程堵一次 → 点别的页面时点击事件排在队列后面，体感就是
        # 「切换要卡一下才响应」（证据：launcher/stall_probe.log 里主线程栈顶是
        # probe.find_pids_by_port_safe → subprocess.run）。
        # 所以：后台线程探测 → 算好状态 → invokeMethod 回主线程应用。
        if getattr(self, "_poll_inflight", False):
            return
        self._poll_inflight = True

        def _worker():
            try:
                state = self._detect_state()
            except Exception:
                return
            finally:
                try:
                    self._poll_inflight = False
                except Exception:
                    pass
            try:
                QtCore.QMetaObject.invokeMethod(
                    self, "_apply_polled_state",
                    QtCore.Qt.QueuedConnection,
                    QtCore.Q_ARG(str, state),
                )
            except Exception:
                pass

        try:
            import threading
            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            self._poll_inflight = False

    @QtCore.pyqtSlot(str)
    def _apply_polled_state(self, state: str):
        """后台探测算出的状态 → 回主线程应用（等价原来的 _refresh_state）。"""
        try:
            if self._is_busy():
                return
            self._set_state(state)
        except Exception:
            pass

    def _update_ui_for_state(self):
        if self._restart_phase != "idle" and self._state in (
            STATE_NOT_INSTALLED, STATE_UPDATING, STATE_DOWNLOADING, STATE_INSTALLING_DEPS
        ):
            self._set_restart_phase("idle")
        avail = self._availability()
        paths = self._env_paths()
        ver_txt = self._read_version() if avail["available"] else "—"
        try:
            self._version_item.setToolTip(
                tr("h3.resolved_root_missing", value1=avail.get('root'), value3=', '.join(avail['missing_markers']) or tr("common.none")))
        except Exception:
            pass

        _STATUS_TXT = {
            STATE_NOT_INSTALLED: tr("common.not_installed"),
            STATE_NO_DEPS: tr("h3.missing_dependencies"),
            STATE_READY: tr("h3.installed_stopped"),
            STATE_RUNNING: tr("common.running"),
            STATE_CHECKING: tr("common.checking"),
            STATE_WAITING_COMFYUI: tr("h3.waiting_for_comfyui_to_be_ready"),
            STATE_STARTING: tr("common.starting"),
            STATE_STOPPING: tr("common.stopping"),
            STATE_DOWNLOADING: tr("common.downloading"),
            STATE_INSTALLING_DEPS: tr("common.installing_dependencies"),
            STATE_UPDATING: tr("common.updating"),
            STATE_REMOVING: tr("common.removing"),
        }
        self._set_version_item_value(self._config_status_item,
                                 _STATUS_TXT.get(self._state, self._state),
                                 is_error=self._state in (STATE_NOT_INSTALLED, STATE_NO_DEPS))
        self._set_version_item_value(self._version_item, ver_txt)

        library = paths.get("asset_library")
        self._set_version_item_value(
            self._asset_item,
            str(library) if library else "—",
            notice="" if library else tr("h3.not_found"))
        keys = paths.get("keys_file")
        keys_ok = bool(keys) and os.path.exists(str(keys))
        self._set_version_item_value(
            self._keys_item,
            str(keys) if keys else "—",
            notice="" if keys_ok else (tr("h3.file_not_found") if keys else tr("h3.not_found")))
        settings = paths.get("settings_file")
        self._set_version_item_value(self._settings_item,
                                 str(settings) if settings else tr("h3.unresolved"))

        _BTN_TEXT = {
            STATE_NOT_INSTALLED: tr("h3.get_h3_engine"),
            STATE_NO_DEPS: tr("common.install_dependencies"),
            STATE_READY: tr("launch.start"),
            STATE_RUNNING: tr("launch.stop"),
            STATE_CHECKING: tr("common.checking"),
            STATE_WAITING_COMFYUI: tr("h3.waiting_for_comfyui"),
            STATE_STARTING: tr("common.starting"),
            STATE_STOPPING: tr("common.stopping"),
            STATE_DOWNLOADING: tr("common.downloading"),
            STATE_INSTALLING_DEPS: tr("common.installing_dependencies"),
            STATE_UPDATING: tr("common.updating"),
            STATE_REMOVING: tr("common.removing"),
        }
        self._set_primary_action(_BTN_TEXT.get(self._state, "…"))
        comfyui_root = paths.get("comfyui_root")
        install_blocked = self._state == STATE_NOT_INSTALLED and (
            not comfyui_root or not (Path(comfyui_root) / "main.py").is_file())
        self._btn_primary.setEnabled(not self._is_busy() and not install_blocked)
        self._btn_primary.setToolTip(
            tr("h3.select_a_valid_comfyui_package_on") if install_blocked else "")
        self._btn_open.setEnabled(self._state == STATE_RUNNING)
        # 更新只在「已安装且没在跑」时可用 (跑着更新会换掉正在用的代码)
        self._btn_update.setEnabled(self._state in (STATE_READY, STATE_NO_DEPS)
                                    and not self._is_busy())
        self._btn_remove.setEnabled(self._state in (STATE_READY, STATE_NO_DEPS))
        # 端口编辑: 运行中禁改 (改了也不生效, 徒增困惑)
        self._port_edit.setEnabled(self._state != STATE_RUNNING)

    # ---------------- 启停 ----------------

    def _on_primary_clicked(self):
        if self._is_busy():
            return
        if self._state == STATE_NOT_INSTALLED:
            self._download_h3()
        elif self._state == STATE_NO_DEPS:
            self._setup_deps()
        elif self._state == STATE_READY:
            self._start_with_prompt()
        elif self._state == STATE_RUNNING:
            self._stop_service()

    # ---------------- 下载 / 依赖 / 更新 ----------------

    def _download_h3(self):
        """下载 H3 引擎本体 (git clone 到 custom_nodes 下)."""
        self._set_state(STATE_DOWNLOADING)

        def runner(on_progress):
            res = self._mgr().install(on_progress=on_progress)
            return {"ok": bool(res.get("ok")),
                    "error": res.get("error") or "",
                    "reload": self._check_engine_reload(res.get("ok") and not res.get("already_exists"))}

        def on_done(result):
            if not result.get("ok"):
                self._after_install(tr("common.download_failed") + (result.get("error") or tr("common.unknown")),
                                    retry="download")
                return
            self._after_install()
            if result.get("reload") is not None and self._state != STATE_NO_DEPS:
                self._prompt_engine_reload(result["reload"], tr("h3.h3_engine_installed"))

        self._run_with_progress(tr("h3.get_h3_engine"), runner, on_done)

    def _setup_deps(self):
        """装 pip 依赖 (进该环境的 embedded python)."""
        self._set_state(STATE_INSTALLING_DEPS)

        def runner(on_progress):
            res = self._mgr().setup(on_progress=on_progress)
            missing = res.get("deps_missing") or []
            failed = res.get("deps_failed") or []
            return {"ok": bool(res.get("ok")),
                    "error": res.get("deps_error") or res.get("error") or "",
                    "missing": missing, "failed": failed,
                    "reload": self._check_engine_reload(res.get("ok"))}

        def on_done(result):
            if result.get("ok"):
                self._after_install()
                self._prompt_engine_reload(result["reload"], tr("h3.h3_engine_installed"))
                return
            detail = []
            if result.get("missing"):
                detail.append(tr("h3.cannot_install") + ", ".join(result["missing"]))
            if result.get("failed"):
                detail.append(tr("h3.failed") + ", ".join(
                    str(f.get("spec") or f) for f in result["failed"]))
            msg = tr("h3.dependency_installation_failed")
            if result.get("error"):
                detail.append(result["error"])
            if detail:
                msg += "\n\n" + "\n".join(detail)
            self._after_install(msg, retry="setup")

        self._run_with_progress(tr("h3.install_h3_engine_dependencies"), runner, on_done)

    def _on_remove_clicked(self):
        self._remove_companion_service(self._mgr(), STATE_REMOVING)

    def _on_update_clicked(self):
        """独立安装走快进更新，目录链接由用户确认后换成本包的独立安装。"""
        from core.companion.h3_runtime import is_directory_link

        if self._is_busy():
            return
        avail = self._availability()
        if not avail["available"]:
            DialogHelper.show_warning(self, tr("common.cannot_update"), tr("h3.download_h3_engine_in_this_environment"))
            return
        # availability 返回的是解析后的源码目录，替换操作只能使用环境内的原始路径。
        root = self._env_paths().get("root") or avail.get("root")
        replace_link = None
        if root and is_directory_link(Path(root)):
            if not DialogHelper.show_confirmation(
                self, tr("h3.force_update_h3_engine"),
                tr("h3.download_the_latest_h3_engine_remove", root=root),
                yes_text=tr("h3.force_update"), no_text=tr("common.cancel"), destructive=True,
            ):
                return
            replace_link = Path(root)
        elif root and not (Path(root) / ".git").exists():
            DialogHelper.show_warning(self, tr("common.cannot_update"),
                                      tr("h3.cannot_update_the_h3_engine_folder"))
            return

        self._set_state(STATE_UPDATING)

        def runner(on_progress):
            res = self._mgr().update(on_progress=on_progress, replace_link=replace_link)
            return {"ok": bool(res.get("ok")),
                    "error": res.get("error") or "",
                    "reload": self._check_engine_reload(res.get("ok") and res.get("updated"))}

        def on_done(result):
            if not result.get("ok"):
                self._after_install(tr("h3.update_failed") + (result.get("error") or tr("common.unknown")),
                                    retry="update")
                return
            self._after_install()
            if result.get("reload") is not None:
                self._prompt_engine_reload(result["reload"], tr("h3.h3_engine_updated"))
            else:
                DialogHelper.show_info(self, tr("common.up_to_date"), tr("h3.h3_engine_is_up_to_date"))

        self._run_with_progress(tr("h3.force_update_h3_engine_2") if replace_link else tr("h3.update_h3_engine"), runner, on_done)

    def _check_engine_reload(self, changed):
        if not changed:
            return None
        try:
            return self.app.process_manager.inspect_comfyui_queue()
        except Exception as exc:
            self.app.logger.warning("H3 Engine 完成后检查 ComfyUI 状态失败: %s", exc)
            return ()

    def _prompt_engine_reload(self, inspection, headline):
        title = headline.rstrip("。")
        if not inspection:
            self._set_restart_phase("deferred")
            DialogHelper.show_info(self, title, tr("h3.cannot_determine_comfyui_status_in_this", headline=headline))
            return
        target, jobs = inspection
        if target is None:
            self._set_restart_phase("next_start")
            DialogHelper.show_info(self, title, tr("h3.h3_nodes_will_load_next_time_2", headline=headline))
            return
        if target[0] != self.app.config.get("active_env_id"):
            return
        if jobs is not False:
            self._set_restart_phase("deferred")
            message = (tr("h3.wait_for_active_and_queued_jobs") if jobs
                       else tr("h3.could_not_verify_that_the_comfyui"))
            DialogHelper.show_info(self, title, f"{headline}{message}")
            return
        if not DialogHelper.show_confirmation(
            self, title, tr("h3.restart_comfyui_to_load_the_h3", headline=headline),
            yes_text=tr("h3.restart_comfyui"), no_text=tr("h3.later"),
        ):
            self._set_restart_phase("deferred")
            return

        def status(phase, detail):
            if self._restart_timer.isActive() and target[0] == self.app.config.get("active_env_id"):
                self._set_restart_phase(phase, detail)

        def refused(message):
            status("deferred", message)
            DialogHelper.show_warning(self, tr("h3.comfyui_has_not_restarted"), message)

        self._set_restart_phase("checking")
        self.app.process_manager.restart_comfyui_when_idle(target, refused, on_status=status)

    def _after_install(self, error=None, *, retry=None):
        """重试只重复失败的维护操作，不能借用随状态变化的启停按钮。"""
        self._reset_deps_cache()
        if not error:
            self._set_state(self._detect_state())
            return
        from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

        label, action, allowed = {
            "download": (tr("h3.retry_download"), self._download_h3, (STATE_NOT_INSTALLED,)),
            "setup": (tr("h3.retry_dependencies"), self._setup_deps, (STATE_NO_DEPS,)),
            "update": (tr("h3.retry_update"), self._on_update_clicked, (STATE_READY, STATE_NO_DEPS)),
        }[retry]
        dialog = CustomConfirmDialog(
            parent=self, title=tr("h3.h3_studio_operation_failed"), content=error,
            buttons=[{"text": tr("common.close"), "role": "normal"},
                     {"text": label, "role": "primary"}],
            default_index=1, theme_manager=self.theme_manager,
        )
        dialog.exec_()
        self._set_state(self._detect_state())
        if dialog.get_result() == 1:
            if self._state in allowed:
                action()
            else:
                DialogHelper.show_info(self, tr("h3.did_not_retry"), tr("h3.the_studio_status_has_changed_check"))

    def _run_with_progress(self, task_title, runner, on_done_slot, parent=None):
        """后台任务调度 helper (复刻 webui_page._run_with_progress).

        弹进度窗 + 注册后台任务 + on_progress 派发; on_done_slot 必须回主线程
        (会动 _set_state / DialogHelper 等 Qt widgets).
        """
        from ui_qt.widgets.progress_dialog import ProgressDialog

        parent = parent or self.app
        registry = getattr(self.app, "_bg_task_registry", None)
        task_id = registry.register(task_title) if registry else None
        if isinstance(parent, QtWidgets.QWidget):
            pd = ProgressDialog(
                parent, title=task_title,
                theme_manager=getattr(self, "theme_manager", None),
                show_cancel=False, show_background=True,
            )
            pd.show()
            QtWidgets.QApplication.processEvents()
            if registry and task_id:
                registry.set_dialog(task_id, pd)
        else:
            pd = None

        def _apply_progress(text, percent):
            if pd is None:
                return
            try:
                pd.set_status(text)
                pd.set_progress(percent if percent is not None else None)
            except Exception:
                pass

        def on_progress(text, percent=None):
            _ui_post = getattr(self.app, "ui_post", None)
            if _ui_post:
                _ui_post(lambda: _apply_progress(text, percent))

        def _do_finish(success):
            if registry and task_id:
                try:
                    registry.complete(task_id, error=not success)
                except Exception:
                    pass
            if pd is not None:
                try:
                    pd.mark_complete(tr("common.done") if success else tr("common.finished_with_errors"))
                    pd.close()
                except Exception:
                    pass

        def _finish(success, result):
            _ui_post = getattr(self.app, "ui_post", None)
            if _ui_post:
                _ui_post(lambda: _do_finish(success))
                _ui_post(lambda: on_done_slot(result))
            else:
                _do_finish(success)
                on_done_slot(result)

        def _worker():
            result = None
            try:
                result = runner(on_progress)
            except Exception as e:
                result = {"ok": False, "error": str(e) or e.__class__.__name__}
            success = bool(result and result.get("ok"))
            _finish(success, result)

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    def _start_with_prompt(self):
        """Probe the port used by H3 off the UI thread, including GUI-started instances."""
        import threading
        from core.companion.h3_runtime import comfyui_port
        from core.probe import is_http_reachable

        if self._restart_timer.isActive():
            DialogHelper.show_info(self, tr("h3.comfyui_is_restarting"), tr("h3.wait_for_comfyui_to_restart_before"))
            return
        env_id = self.app.config.get("active_env_id")
        port = comfyui_port(self.app)
        self._set_state(STATE_CHECKING)

        def probe():
            try:
                running = is_http_reachable(self.app, _log=False, port=port)
            except Exception:
                running = False
            self.app.ui_post(lambda: self._after_comfyui_check(running, env_id, port))

        threading.Thread(target=probe, daemon=True).start()

    def _after_comfyui_check(self, running, env_id, port):
        from core.companion.h3_runtime import comfyui_port
        from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

        if self._state != STATE_CHECKING or env_id != self.app.config.get("active_env_id"):
            return
        if port != comfyui_port(self.app):
            self._set_state(STATE_READY)
            return
        if running:
            self._start_service()
            return
        dialog = CustomConfirmDialog(
            parent=self, title=tr("h3.start_h3_drama_studio"),
            content=(tr("h3.comfyui_is_not_ready_start_it")),
            buttons=[
                {"text": tr("common.cancel"), "role": "normal"},
                {"text": tr("h3.start_h3_only"), "role": "normal"},
                {"text": tr("h3.start_comfyui_and_h3"), "role": "primary"},
            ],
            default_index=2, theme_manager=self.theme_manager,
        )
        dialog.exec_()
        if self._state != STATE_CHECKING or env_id != self.app.config.get("active_env_id"):
            return
        choice = dialog.get_result()
        if choice == 1:
            self._start_service()
        elif choice == 2:
            self._set_state(STATE_WAITING_COMFYUI)
            self._set_restart_phase("launching")
            self.app.process_manager.start_comfyui_for_service(
                lambda phase, detail: self._after_comfyui_start(env_id, phase, detail))
        else:
            self._set_state(STATE_READY)

    def _after_comfyui_start(self, env_id, phase, detail):
        if self._state != STATE_WAITING_COMFYUI or env_id != self.app.config.get("active_env_id"):
            return
        if phase == "ready":
            self._set_restart_phase("launched")
            self._start_service()
            return
        note = {"timeout": "timeout", "cancelled": "launch_cancelled", "busy": "idle"}
        self._set_restart_phase(note.get(phase, "launch_failed"), detail)
        self._set_state(STATE_READY)
        if phase == "busy":
            DialogHelper.show_info(self, tr("h3.comfyui_is_not_ready"), detail)

    def _start_home_service(self, auto_open):
        self._start_service(auto_open=auto_open)

    def stop_from_home(self):
        if self._state == STATE_RUNNING:
            self._stop_service()

    def _start_service(self, *, auto_open=True):
        self._set_state(STATE_STARTING)

        def _worker():
            try:
                res = self._mgr().start(timeout=120)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            started_ok = bool(res.get("ok"))
            err = res.get("error")
            QtCore.QMetaObject.invokeMethod(
                self, "_after_action_done",
                QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, started_ok),
                QtCore.Q_ARG(str, err or ""),
            )
            if started_ok and auto_open and self._should_auto_open():
                QtCore.QMetaObject.invokeMethod(
                    self, "_open_url_after_start",
                    QtCore.Qt.QueuedConnection,
                )

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    def _stop_service(self):
        manager = self._mgr()
        health = manager.status().get("health") or {}
        busy = health.get("idle") is False
        if busy and not DialogHelper.show_confirmation(
                self, tr("h3.h3_studio_is_rendering"), tr("h3.stop_h3_studio_anyway"),
                yes_text=tr("h3.stop_studio"), no_text=tr("h3.keep_running"), destructive=True):
            return
        self._set_state(STATE_STOPPING)

        def _worker():
            res = manager.stop(timeout=10, force=busy)
            err = res.get("error")
            QtCore.QMetaObject.invokeMethod(
                self, "_after_action_done",
                QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, bool(res.get("ok"))),
                QtCore.Q_ARG(str, err or ""),
            )

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    @QtCore.pyqtSlot(bool, str)
    def _after_action_done(self, started_ok: bool, err: str):
        """启/停完成回主线程: 失败弹窗 (带日志路径), 成功 re-detect."""
        home_start = self._finish_home_start(started_ok, err)
        if not home_start and not started_ok and err:
            DialogHelper.show_warning(
                self, tr("h3.h3_studio_operation_failed"),
                tr("h3.s_log_launcher_h3_engine_log") % err,
            )
        self._reset_deps_cache()
        self._set_state(self._detect_state())

    @QtCore.pyqtSlot()
    def _open_url_after_start(self):
        self._open_url(self._browser_url())

    # ---------------- 浏览器 ----------------

    def _should_auto_open(self) -> bool:
        mode = (self._svc_options().get("browser_open_mode") or "default").strip().lower()
        return mode not in ("disable", "none")

    def _open_url(self, url: str) -> None:
        opts = self._svc_options()
        mode = opts.get("browser_open_mode") or "default"
        if mode == "disable":
            return
        if mode == "webbrowser":
            cpath = (opts.get("custom_browser_path") or "").strip()
            if cpath and os.path.exists(cpath):
                try:
                    subprocess.Popen([cpath, url])
                    return
                except Exception:
                    pass
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def _browser_url(self) -> str:
        from core.companion import registry
        ports = registry.resolved_ports(self.app, self._spec())
        return "http://127.0.0.1:%s/" % ports.get("app", 8200)

    def _on_open_browser(self):
        if self._state != STATE_RUNNING:
            return
        self._open_url(self._browser_url())

    # ---------------- 日志 (复刻 openjutsu 页) ----------------

    def _resolve_log_path(self) -> Path:
        try:
            cwd = Path(getattr(self.app, "_cwd", ".") or ".")
        except Exception:
            cwd = Path(".")
        return cwd / "launcher" / "h3-engine.log"

    def showEvent(self, event):
        super().showEvent(event)
        if not self._history_loaded:
            self._history_loaded = True
            try:
                self._load_recent_history()
            except Exception:
                pass

    def _load_recent_history(self):
        path = self._log_path
        if path is None:
            return
        try:
            lines = read_tail_lines(path, _RECENT_HISTORY_LINES)
        except Exception:
            return
        for line in lines:
            self._enqueue_batch(strip_ansi(line))

    def _start_log_tail(self) -> None:
        self._log_path = self._resolve_log_path()
        if self._log_path is None:
            return
        if self._tailer is not None:
            return
        self._tailer = LogTailer(
            self._log_path,
            on_line=self._on_line_from_tailer,
            start_from_beginning=False,
        )
        self._emitter = _LineEmitter()
        try:
            self._emitter.line_received.connect(
                self._on_line_main,
                QtCore.Qt.QueuedConnection | QtCore.Qt.UniqueConnection,
            )
        except TypeError:
            self._emitter.line_received.connect(
                self._on_line_main,
                QtCore.Qt.QueuedConnection,
            )
        self._tailer.start()

    def _stop_log_tail(self) -> None:
        if self._tailer is not None:
            try:
                self._tailer.stop()
            except Exception:
                pass
            self._tailer = None
        self._emitter = None
        active = self._vt.active_line
        if active:
            self._vt.reset()
            self._enqueue_batch(strip_ansi(active))

    def _on_line_from_tailer(self, line: str) -> None:
        emitter = self._emitter
        if emitter is None:
            return
        emitter.line_received.emit(line)

    def _on_line_main(self, line: str) -> None:
        finalized = self._vt.feed(line)
        for fl in finalized:
            if fl:
                self._enqueue_batch(strip_ansi(fl))
        self._enqueue_batch(None)

    def _enqueue_batch(self, line) -> None:
        if line is not None:
            self._batch_buffer.append(line)
            if len(self._batch_buffer) > 5000:
                self._batch_buffer = self._batch_buffer[-3000:]
        if self._batch_timer is None:
            self._batch_timer = QtCore.QTimer(self)
            self._batch_timer.setInterval(_BATCH_INTERVAL_MS)
            self._batch_timer.timeout.connect(self._flush_batch)
        if not self._batch_timer.isActive():
            self._batch_timer.start(_BATCH_INTERVAL_MS)

    def _flush_batch(self) -> None:
        active = strip_ansi(self._vt.active_line)
        if not self._batch_buffer and not active and not self._has_active_line:
            return
        text = "\n".join(self._batch_buffer)
        self._batch_buffer.clear()
        cursor = self._log_view.textCursor()
        cursor.movePosition(QtGui.QTextCursor.End)
        if self._has_active_line:
            cursor.movePosition(QtGui.QTextCursor.StartOfBlock)
            cursor.movePosition(QtGui.QTextCursor.EndOfBlock, QtGui.QTextCursor.KeepAnchor)
            cursor.removeSelectedText()
            self._has_active_line = False
        if text:
            cursor.insertText(text + "\n")
        if active:
            cursor.insertText(active)
            self._has_active_line = True
        bar = self._log_view.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def _on_clear_log(self):
        self._log_view.clear()
        self._vt.reset()
        self._has_active_line = False
        self._batch_buffer.clear()

    def _open_log_file(self):
        log_path = self._resolve_log_path()
        try:
            if sys.platform == "win32":
                os.startfile(str(log_path.parent))
            else:
                webbrowser.open("file://" + str(log_path))
        except Exception:
            pass

    # ---------------- 主题 / 外部 hook ----------------

    def refresh_after_env_switch(self):
        """环境切换后刷新 (依赖/资产/设置路径都随环境变)."""
        self._set_restart_phase("idle")
        self._reset_deps_cache()
        try:
            self._port_edit.setText(str(self._svc_options().get("port") or 8200))
        except Exception:
            pass
        self._refresh_state(force=True)
