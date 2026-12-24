"""WebUI工作台页面 (Comfyui-Workbench-Mie 启停 / 配置 / 更新 / 日志).

布局 (纵向三段式; 启动控制段内部是左右结构, 仿首页 launch_page):
  ┌─ 启动控制 ──────────────────────────────────────┐
  │ 端口号 [8199] ☑允许局域网访问   ┌────────────┐ │
  │ 自动打开浏览器 [默认▾]          │ 🚀一键启动 │ │
  │                                 ├────────────┤ │
  │                                 │ 🌐打开网页 │ │
  │                                 └────────────┘ │
  └────────────────────────────────────────────────┘
  ┌─ 版本与更新 ────────────────────────────────────┐
  │ 版本：xxxx，已安装配置              [🔄更新]   │
  └────────────────────────────────────────────────┘
  ┌─ 实时日志 ──────────────────────────────────────┐
  │ ...实时 tail 日志...                            │
  │ [🧹清空] [📂打开日志文件]                       │
  └────────────────────────────────────────────────┘

状态机 (状态靠一键启动按钮文字体现):
  not_installed -> [下载WebUI工作台]  打开网页/更新禁用
  no_deps       -> [安装依赖]         打开网页/更新禁用
  ready         -> [一键启动]         打开网页/更新可用
  running       -> [停止]             打开网页可用 / 更新禁用

主题: 全部走 theme_manager (跟 launch_page 一致), 实现 update_theme 响应深/浅切换.
配置: 直接读写 config["webui_options"] + app.services.config.save (webui 无 app Var).
日志: 复用 ui_qt.log_viewer.LogTailer (后台线程 + Qt 信号 + 50ms 批量渲染), 与实时日志页一致.
弹窗: 走共享 DialogHelper / CustomConfirmDialog, 不用原生 QMessageBox.
"""
from __future__ import annotations

from core.i18n import tr
import os
import shutil
import sys
import subprocess
import webbrowser
from pathlib import Path
from typing import Optional

from PyQt5 import QtCore, QtGui, QtWidgets

from .companion_service_page import CompanionServicePage
from utils.paths import webui_path_from_config, WEBUI_DIR_NAME, stable_project_root
from config.migrations import resolve_active_paths_for_webui
from core.webui_launcher_cmd import build_webui_launch_params, resolve_webui_host
from core.webui_process_manager import WebuiProcessManager
from core.webui_dependencies import check_webui_dependencies, install_webui_requirements
from core.webui_installer import clone_webui, pull_webui
from utils.net import resolve_pypi_index_url, describe_git_proxy, describe_webui_proxy_for_mirror
from core.webui_installer import resolve_webui_repo_url, WEBUI_DEFAULT_MIRROR, WEBUI_REPOS
from ui_qt.widgets.dialog_helper import DialogHelper
from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog
from ui_qt.widgets.custom import NoWheelComboBox
from ui_qt.log_viewer import LogTailer, read_tail_lines, VirtualTerminal, strip_ansi


STATE_NOT_INSTALLED = "not_installed"
STATE_NO_DEPS = "no_deps"
STATE_READY = "ready"
STATE_RUNNING = "running"
STATE_STARTING = "starting"            # WebUI 工作台启动中
STATE_STOPPING = "stopping"
STATE_CHECKING = "checking"            # 检测 ComfyUI 是否在跑
STATE_WAITING_COMFYUI = "waiting_comfyui"  # 等待 ComfyUI 启动就绪
STATE_DOWNLOADING = "downloading"      # 下载 WebUI 工作台中
STATE_INSTALLING_DEPS = "installing_deps"  # 安装依赖中

# 所有"中间态"——有后台操作进行中, 按钮禁用, 轮询/刷新不覆盖.
_BUSY_STATES = frozenset({
    STATE_CHECKING, STATE_WAITING_COMFYUI,
    STATE_STARTING, STATE_STOPPING,
    STATE_DOWNLOADING, STATE_INSTALLING_DEPS,
})

# 日志: 历史回填行数 + 批量渲染间隔 (与实时日志页 LogViewerPage 一致)
_RECENT_HISTORY_LINES = 500
_BATCH_INTERVAL_MS = 50


def _read_workbench_version(webui_root: Optional[Path]) -> Optional[str]:
    """从 <webui_root>/app/config.py 解析 WORKBENCH_VERSION."""
    if not webui_root:
        return None
    cfg = webui_root / "app" / "config.py"
    if not cfg.exists():
        return None
    try:
        text = cfg.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return None
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("WORKBENCH_VERSION"):
            parts = s.split("=", 1)
            if len(parts) == 2:
                v = parts[1].strip().strip("'").strip('"')
                if v:
                    return v
    return None


class _LineEmitter(QtCore.QObject):
    """tailer 线程 → UI 线程的行投递信号桥 (复刻 log_viewer)."""
    line_received = QtCore.pyqtSignal(str)


class WebuiPage(CompanionServicePage):
    """WebUI工作台 启停 / 配置 / 更新 / 日志."""
    SERVICE_ID = "webui"

    def __init__(self, app, theme_manager, parent=None):
        super().__init__(theme_manager, parent)
        self.app = app
        self._state: str = STATE_NOT_INSTALLED
        self._state_check_timer = None
        self._pm: Optional[WebuiProcessManager] = None
        self._updating = False  # 更新进行中标志 (禁用按钮)
        # 依赖探测缓存: 同一 (py, webui_path) 不重复 spawn 3 个 python 子进程.
        # 失效点: _after_setup / refresh_after_env_switch (路径或依赖可能变).
        self._deps_cache_key: Optional[tuple] = None
        self._deps_cache_result: Optional[dict] = None
        # 日志实时 tail 状态 (复刻 LogViewerPage)
        self._tailer: Optional[LogTailer] = None
        self._emitter: Optional[_LineEmitter] = None
        self._batch_buffer: list[str] = []
        self._batch_timer: Optional[QtCore.QTimer] = None
        self._log_path: Optional[Path] = None
        self._history_loaded = False
        # VirtualTerminal 解释 \r/\n 覆盖语义 (tqdm 进度条), 与 LogViewerPage 一致。
        # LogTailer 现在按 \r/\n 边界 emit 含边界字符的段, webui 日志也走 VT 解释,
        # 否则 \r 会原样显示成乱码。
        self._vt = VirtualTerminal()
        self._has_active_line = False
        self._setup_ui()
        self.update_theme()
        self._refresh_state()
        self._start_log_tail()
        self._start_status_polling()

    def _is_busy(self) -> bool:
        """是否有后台操作进行中 (启动/停止/检测/下载/装依赖等中间态).

        这些状态期间: 主按钮禁用; 轮询 (_poll_status) 和刷新 (_refresh_state) 不覆盖
        _state (中间态退出权交给 worker 回调 _after_*); _on_primary_clicked 拒绝重复点击.
        """
        return self._state in _BUSY_STATES

    def _resolve_hf_endpoint(self) -> Optional[str]:
        """HF 镜像端点 —— 走公共解析器 (utils.net.resolve_hf_endpoint).

        与 core/launcher_cmd.py:build_launch_env 给 ComfyUI 子进程设 HF_ENDPOINT
        同口径, 数据来源统一是首页（启动与更新页的环境区）那套配置
        (utils.net.mirror_settings)。伴生服务将来要下 HF 模型时也走它, 不要各自
        读 config —— 否则会漂移成「首页配了镜像, 装着却直连」。
        """
        try:
            from utils.net import resolve_hf_endpoint
            return resolve_hf_endpoint(self.app)
        except Exception:
            return None

    # ---------------- 配置读写 (直接读写 config["webui_options"]) ----------------
    def _webui_options(self) -> dict:
        cfg = getattr(self.app, "config", None)
        if isinstance(cfg, dict):
            return cfg.get("webui_options") or {}
        return {}

    def _save_webui_option(self, key, value) -> None:
        """写单个 webui_options 字段并持久化."""
        try:
            cfg = getattr(self.app, "config", None)
            if not isinstance(cfg, dict):
                return
            opts = cfg.setdefault("webui_options", {})
            opts[key] = value
            svc = getattr(self.app, "services", None)
            cfg_mgr = getattr(svc, "config", None) if svc else None
            if cfg_mgr is not None:
                saved = cfg_mgr.save(cfg)
                if saved is not None:
                    self.app.config = saved
        except Exception as e:
            try:
                self.app.logger.warning("保存 webui_options.%s 失败: %s", key, e)
            except Exception:
                pass

    # ---------------- 主 UI ----------------
    def _setup_ui(self):
        self._setup_service_ui(tr("common.webui_studio"), self._webui_options, self._save_webui_option)
        self._mirror_combo = NoWheelComboBox()
        self._mirror_combo.setMaxVisibleItems(2)
        self._mirror_combo.setToolTip(
            tr("webui.source_for_webui_studio_downloads_and"))
        self._mirror_combo.addItem(tr("webui.gitee_china"), "gitee")
        self._mirror_combo.addItem(tr("webui.github_global"), "github")
        mirror = (self._webui_options().get("download_mirror") or WEBUI_DEFAULT_MIRROR).strip().lower()
        index = self._mirror_combo.findData(mirror)
        if index >= 0:
            self._mirror_combo.setCurrentIndex(index)
        self._mirror_combo.currentIndexChanged.connect(self._on_mirror_changed)
        self._add_setting_row(2, tr("webui.repository"), self._mirror_combo)

        self._btn_update.setToolTip(tr("webui.get_the_latest_webui_studio_code"))
        self._btn_remove.setToolTip(tr("webui.delete_the_webui_studio_folder_stop"))

    def _setup_port_fields(self):
        self._port_edit = self._add_port(
            tr("h3.studio_port"), "port", 8199, tr("webui.webui_studio_port_default_8199"),
            self._webui_options, self._save_webui_option,
        )
        self._lan_hint = QtWidgets.QLabel(tr("webui.lan_access_follows_the_launch_page"))
        self._lan_hint.setToolTip(tr("webui.change_allow_lan_access_on_the"))
        self._add_port_widget(self._lan_hint)

    # ---------------- 配置控件回调 ----------------
    @QtCore.pyqtSlot(int)
    def _on_mirror_changed(self, idx: int) -> None:
        """仓库源切换 handler (Gitee / GitHub).

        流程:
          1. 解析 idx -> new_mirror (gitee / github).
          2. 读当前持久化的 old_mirror; 相同则 no-op.
          3. 持久化 new_mirror.
          4. 已安装 (webui_path/.git 存在): 弹 [仅保存配置 / 立即切换 origin].
             选立即切换 -> git remote set-url origin <new_url>; 失败弹 DialogHelper.
        """
        if not (0 <= idx < self._mirror_combo.count()):
            return
        new_mirror = (self._mirror_combo.itemData(idx) or "").strip().lower()
        if new_mirror not in WEBUI_REPOS:
            return
        old_mirror = (
            self._webui_options().get("download_mirror") or WEBUI_DEFAULT_MIRROR
        ).strip().lower()
        if old_mirror not in WEBUI_REPOS:
            old_mirror = WEBUI_DEFAULT_MIRROR
        if new_mirror == old_mirror:
            return

        # 持久化新 mirror.
        self._save_webui_option("download_mirror", new_mirror)

        # 已安装 (.git 存在) 才考虑同步 git remote.origin.url.
        info = self._resolve_paths()
        webui_path = info.get("webui_path")
        new_url = info.get("download_url") or ""
        if not (webui_path and (webui_path / ".git").exists()):
            return

        dlg = CustomConfirmDialog(
            parent=self,
            title=tr("webui.switch_repository"),
            content=(tr("webui.webui_studio_location_new_git_remote", webui_path=webui_path, new_url=new_url)),            buttons=[
                {"text": tr("webui.save_settings_only"), "role": "normal"},
                {"text": tr("webui.change_origin_now"), "role": "primary"},
            ],
            default_index=1,
            theme_manager=self.theme_manager,
        )
        dlg.exec_()
        if dlg.get_result() != 1:
            return
        try:
            kwargs = dict(
                cwd=str(webui_path),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=10,
            )
            if sys.platform.startswith("win"):
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                kwargs["startupinfo"] = si
                kwargs["creationflags"] = (
                    kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
                )
            r = subprocess.run(
                ["git", "remote", "set-url", "origin", new_url], **kwargs
            )
        except Exception as e:
            try:
                self.app.logger.warning("git remote set-url 异常: %s", e)
            except Exception:
                pass
            DialogHelper.show_error(self, tr("common.switch_failed"), tr("webui.git_remote_set_url_error", e=e))
            return
        if r.returncode != 0:
            err = (getattr(r, "stderr", "") or getattr(r, "stdout", "") or "").strip()
            DialogHelper.show_error(
                self, tr("common.switch_failed"), tr("webui.git_remote_set_url_failed", value1=err or tr("common.unknown_error")),
            )
            return
        try:
            self.app.logger.info(
                "webui 仓库源已切换: %s -> %s", old_mirror, new_url,
            )
        except Exception:
            pass
        DialogHelper.show_info(
            self,
            tr("common.switched"),
            tr("webui.webui_studio_origin_changed_to_the", new_url=new_url),
        )
    # ---------------- 状态探测 ----------------
    def _resolve_paths(self) -> dict:
        """返回 webui 路径 + python 路径 + 端口等."""
        cfg = getattr(self.app, "config", None)
        webui_options = (cfg or {}).get("webui_options") or {}
        port = int(webui_options.get("port") or 8199)
        display_host = resolve_webui_host(self.app)
        # 镜像源: gitee / github.
        # 未设 (None 或 空) 默认跳 gitee, 国内推荐.
        download_mirror = (webui_options.get("download_mirror") or WEBUI_DEFAULT_MIRROR).strip().lower()
        if download_mirror not in WEBUI_REPOS and download_mirror != "custom":
            download_mirror = WEBUI_DEFAULT_MIRROR
        download_url = resolve_webui_repo_url(
            download_mirror, webui_options.get("download_url")
        )

        def _anchor(v):
            p = Path(v)
            if p.is_absolute():
                return p.resolve()
            # Relative config value -- anchor to launcher project root, NOT
            # to Path.cwd(); see stable_project_root docstring.
            return (stable_project_root() / v).resolve()

        pw = resolve_active_paths_for_webui(cfg if isinstance(cfg, dict) else {})
        webui_path = _anchor(pw["webui_path"]) if pw.get("webui_path") else None
        py_path = _anchor(pw["python_path"]) if pw.get("python_path") else None
        env_id = pw.get("env_id")

        return {
            "webui_path": webui_path,
            "python_path": py_path,
            "env_id": env_id,
            "port": port,
            "display_host": display_host,
            "download_url": download_url,
            "download_mirror": download_mirror,
            "mirror_options": list(WEBUI_REPOS.keys()),
        }

    def _reset_deps_cache(self, reason: str) -> None:
        """失效依赖探测缓存. install/download/update 等改动 webui 文件系统后调用."""
        try:
            if self._deps_cache_result is not None or self._deps_cache_key is not None:
                self.app.logger.info(
                    "依赖探测缓存失效: reason=%s old_key=%s",
                    reason, self._deps_cache_key,
                )
        except Exception:
            pass
        self._deps_cache_key = None
        self._deps_cache_result = None

    def _safe_rmtree(self, path: Path) -> tuple[bool, list]:
        """Best-effort recursive delete with anti-handle-leak retries.

        Context (user-observed failure): on LAN shares / 装了实时防护的
        环境下, shutil.rmtree 经常会因 .git/objects/pack/pack-*.idx 这类
        内部索引文件被防病毒扫描器或 SMB 层短暂持有句柄而报 [WinError 5].
        而同一目录手动在文件资源管理器里删除很快, 说明是瞬时共享冲突.

        策略 (per attempt):
        1. chmod-writable 全树 (cp / mv / smb 可能留了 read-only bit)
        2. shutil.rmtree 走 full tree, onerror 抓单个文件失败:
           重新 chmod + retry 该文件; 失败累积到 errors list, 不让整棵挂.
        3. 外层多 retry 几轮 (间隔递增), 处理 SMB 多次确认的现象.

        Returns (ok, remaining_errors). ok=True 即目录已不存在;
        ok=False 时 remaining_errors 列出仍未删掉的文件.
        """
        import stat
        import time as _time
        if not path.exists():
            return True, []

        def _chmod_w(p):
            try:
                os.chmod(str(p), stat.S_IWRITE | stat.S_IWGRP | stat.S_IWOTH)
            except Exception:
                pass

        def _onerror(func, p, exc_info):
            try:
                _chmod_w(p)
                func(str(p))
                return
            except Exception as e2:
                errors.append((str(p), str(e2)))

        errors = []
        for attempt in range(4):
            del errors[:]
            try:
                for p in path.rglob("*"):
                    _chmod_w(p)
            except Exception:
                pass
            _chmod_w(path)
            try:
                shutil.rmtree(path, onerror=_onerror)
            except Exception as e:
                errors.append((str(path), str(e)))
            if not path.exists():
                return True, []
            if not errors:
                break
            _time.sleep(0.3 + 0.3 * attempt)
        if path.exists():
            return False, errors
        return True, []


    def _detect_state(self) -> str:
        """综合判定当前状态."""
        info = self._resolve_paths()
        webui_path = info["webui_path"]
        py_path = info["python_path"]

        if self._pm is None:
            self._pm = WebuiProcessManager(self.app)
        running = self._pm.is_running()
        if running:
            return STATE_RUNNING

        if webui_path is None or not webui_path.exists():
            return STATE_NOT_INSTALLED
        if not (webui_path / "app" / "flask_app.py").exists():
            return STATE_NOT_INSTALLED

        if py_path is None or not py_path.exists():
            return STATE_NO_DEPS
        cache_key = (str(py_path), str(webui_path))
        if self._deps_cache_key == cache_key and self._deps_cache_result is not None:
            dep = self._deps_cache_result
        else:
            dep = check_webui_dependencies(py_path)
            self._deps_cache_key = cache_key
            self._deps_cache_result = dep
        if not dep["ok"]:
            return STATE_NO_DEPS

        return STATE_READY

    def _refresh_state(self, force: bool = False):
        # 中间态期间不覆盖: 探测到的状态可能 "跑赢" worker (如 STARTING 时进程还没起,
        # _detect_state 返 READY), 会把按钮刷回可点击态, 破坏状态机. 中间态退出权交给
        # worker 的 _after_* 回调 (它们用 _set_state 显式切到稳定态).
        # force=True: env 切换/主题切换等场景, 路径或上下文可能变了, 需强制重新探测.
        if not force and self._is_busy():
            return
        self._state = self._detect_state()
        self._update_ui_for_state()

    def _poll_status(self):
        """定时器: running 状态会变, 勤跑探测. 中间态跳过 (防覆盖, 见 _refresh_state).

        探测在**后台线程**做: 状态查询会一路走到
        core/probe.py::find_pids_by_port_safe → Windows 上可能 spawn
        `netstat -ano` 并同步等待(几百 ms)。放在 UI 主线程 = 每 5 秒把主线程
        堵一次 → 点别的页面时点击事件排在队列后面，体感「切换要卡一下才响应」
        (证据: launcher/stall_probe.log 主线程栈顶就是 probe.find_pids_by_port_safe
        → subprocess.run)。算好状态后 invokeMethod 回主线程应用。
        """
        if self._is_busy():
            return
        if getattr(self, "_poll_inflight", False):
            return
        self._poll_inflight = True

        def _worker():
            try:
                new_state = self._detect_state()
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
                    QtCore.Q_ARG(str, new_state),
                )
            except Exception:
                pass

        try:
            import threading
            threading.Thread(target=_worker, daemon=True).start()
        except Exception:
            self._poll_inflight = False

    @QtCore.pyqtSlot(str)
    def _apply_polled_state(self, new_state: str):
        """后台探测算出的状态 → 回主线程应用（状态变了才刷 UI）。"""
        try:
            if self._is_busy():
                return
            if new_state != self._state:
                self._state = new_state
                self._update_ui_for_state()
        except Exception:
            pass

    def _update_ui_for_state(self):
        info = self._resolve_paths()
        webui_path = info["webui_path"]
        version = _read_workbench_version(webui_path) if webui_path else None

        # 版本与更新段: 拆成两个独立卡片条目 (版本 / 配置状态), 仿首页格式.
        ver_txt = version if version else "—"
        # 配置状态文案: _state -> 中文 (中间态也中文化, 不再露英文 key).
        _STATUS_TXT = {
            STATE_NOT_INSTALLED: tr("common.not_installed"),
            STATE_NO_DEPS: tr("webui.dependencies_required"),
            STATE_READY: tr("webui.configured"),
            STATE_RUNNING: tr("common.running"),
            STATE_CHECKING: tr("common.checking"),
            STATE_WAITING_COMFYUI: tr("webui.waiting_for_comfyui"),
            STATE_STARTING: tr("common.starting"),
            STATE_STOPPING: tr("common.stopping"),
            STATE_DOWNLOADING: tr("common.downloading"),
            STATE_INSTALLING_DEPS: tr("common.installing_dependencies"),
        }
        status_txt = _STATUS_TXT.get(self._state, self._state)
        self._set_version_item_value(self._version_item, ver_txt)
        self._set_version_item_value(self._config_status_item, status_txt)

        # 主按钮文案: _state -> 单行文字. 中间态显示进度文案 + 禁用.
        _BTN_TEXT = {
            STATE_NOT_INSTALLED: tr("webui.get_webui_studio"),
            STATE_NO_DEPS: tr("common.install_dependencies"),
            STATE_READY: tr("launch.start"),
            STATE_RUNNING: tr("launch.stop"),
            STATE_CHECKING: tr("common.checking"),
            STATE_WAITING_COMFYUI: tr("common.waiting_for_comfyui"),
            STATE_STARTING: tr("common.starting"),
            STATE_STOPPING: tr("common.stopping"),
            STATE_DOWNLOADING: tr("common.downloading"),
            STATE_INSTALLING_DEPS: tr("common.installing_dependencies"),
        }
        self._set_primary_action(_BTN_TEXT.get(self._state, "…"))
        # 中间态禁用按钮 (防重复点击); 四个稳定态可点.
        self._btn_primary.setEnabled(not self._is_busy())

        # 打开网页按钮: 仅 running 可用 (没跑起来打开无意义)
        self._btn_open.setEnabled(self._state == STATE_RUNNING)
        # 更新按钮: 仅 ready (已安装未跑) 可用; 更新中/启动停止中禁用
        self._btn_update.setEnabled(self._state == STATE_READY and not self._updating)
        # 移除按钮: 仅 NO_DEPS/READY 可用 (有目录可删); NOT_INSTALLED 没东西删, RUNNING 必须先停, busy 全禁用.
        self._btn_remove.setEnabled(self._state in (STATE_NO_DEPS, STATE_READY))

    # ---------------- 按钮回调 ----------------
    def _on_primary_clicked(self):
        # 中间态 (检测/启动/停止/下载/装依赖/等 ComfyUI) 拒绝重复点击.
        # (按钮已 setEnabled(False), 这里是双保险: 防定时器竞态把态刷回稳定态)
        if self._is_busy():
            return
        if self._state == STATE_NOT_INSTALLED:
            self._download_webui()
        elif self._state == STATE_NO_DEPS:
            self._setup_deps()
        elif self._state == STATE_READY:
            self._start_with_prompt()
        elif self._state == STATE_RUNNING:
            self._stop_webui()

    def _on_update_clicked(self):
        """更新按钮: git pull WebUI工作台."""
        if self._updating:
            return
        info = self._resolve_paths()
        webui_path = info["webui_path"]
        if not webui_path or not webui_path.exists():
            DialogHelper.show_warning(self, tr("common.cannot_update"), tr("webui.download_webui_studio_first"))
            return
        if not (webui_path / ".git").exists():
            DialogHelper.show_warning(self, tr("common.cannot_update"), tr("webui.cannot_update_the_webui_studio_folder"))
            return

        self._updating = True
        self._btn_update.setText(tr("common.updating"))
        self._btn_update.setEnabled(False)

        def runner(on_progress):
            res = pull_webui(
                self.app, webui_path,
                on_progress=on_progress,
                logger=self.app.logger,
            )
            return {
                "ok": bool(res.get("ok")),
                "updated": bool(res.get("updated", False)),
                "error": res.get("error") or "",
            }

        def on_done(result):
            self._after_update(result.get("ok"), result.get("updated"), result.get("error", ""))

        # Task title explicitly says which proxy / 直连 + which repo so the
        # progress dialog makes the fetch path obvious from the first second.
        # Mirror-aware: Gitee 永远直连 (gh-proxy 不适用), GitHub 才走用户配置的代理.
        # 之前只用 describe_git_proxy, 即使用户切到 Gitee 仍显示 通过 gh-proxy ", 误导.
        _mirror_name = info.get("download_mirror") or WEBUI_DEFAULT_MIRROR
        proxy_desc = describe_webui_proxy_for_mirror(_mirror_name, getattr(self.app, "config", None))
        task_title = tr("webui.fetch_comfyui_workbench_mie", _mirror_name=_mirror_name, proxy_desc=proxy_desc)
        self._run_with_progress(task_title, runner, on_done)

    @QtCore.pyqtSlot(bool, bool, str)
    def _after_update(self, ok: bool, updated: bool, err: str):
        self._updating = False
        self._btn_update.setText(tr("common.update"))
        # success 路径显式 re-detect: _refresh_state 在 busy 时直接 return, 会卡死状态.
        if not ok:
            # User feedback: when the proxy fetch fails the only button used
            # to be "OK" -- users could not retry from this dialog. Replace
            # with [close / retry]; user picks retry and we re-trigger
            # _on_update_clicked so the GUI immediately tries again.
            err_msg = err or tr("webui.unknown_possible_5_minute_git_timeout")
            dlg = CustomConfirmDialog(
                parent=self,
                title=tr("common.update_failed"),
                content=(
                    tr("webui.could_not_fetch_comfyui_workbench_mie", err_msg=err_msg)
                ),
                buttons=[
                    {"text": tr("common.close"), "role": "normal"},
                    {"text": tr("common.retry_now"), "role": "primary"},
                ],
                default_index=1,
                theme_manager=self.theme_manager,
            )
            dlg.exec_()
            retry = (dlg.get_result() == 1)
            self._set_state(self._detect_state())
            if retry:
                try:
                    self._on_update_clicked()
                except Exception:
                    pass
        else:
            self._reset_deps_cache("update")
            self._set_state(self._detect_state())
            if updated:
                DialogHelper.show_info(self, tr("common.update_complete"), tr("webui.webui_studio_updated"))
            else:
                DialogHelper.show_info(self, tr("common.up_to_date"), tr("webui.webui_studio_is_up_to_date"))

    def _start_with_prompt(self):
        """点「一键启动」后: 先进入「检测中」, 后台线程探活 ComfyUI 是否在跑.

        探活挪到后台线程: is_http_reachable 是 HTTP 探活 (最长 ~1.9s), 在主线程做会
        短暂冻 UI 且来不及显示「检测中…」. 探活完经 _after_comfyui_check 回主线程:
        在跑 → 直接启 WebUI工作台; 没跑 → 弹 3 选 1 询问框.
        """
        self._set_state(STATE_CHECKING)

        def _worker():
            running = self._is_comfyui_running()
            QtCore.QMetaObject.invokeMethod(
                self, "_after_comfyui_check",
                QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, running),
            )

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    @QtCore.pyqtSlot(bool)
    def _after_comfyui_check(self, comfyui_running: bool):
        """ComfyUI 探活完成后回主线程: 在跑 -> 直接启; 没跑 -> 弹询问框."""
        if comfyui_running:
            self._start_webui(with_comfyui=False)
            return
        self._set_state(STATE_READY)  # 先恢复可点击态, 弹框期间按钮可用
        dlg = CustomConfirmDialog(
            parent=self,
            title=tr("webui.start_webui_studio"),
            content=(
                tr("webui.webui_studio_needs_comfyui_to_run")
            ),
            buttons=[
                {"text": tr("common.cancel"), "role": "normal"},
                {"text": tr("webui.start_studio_only"), "role": "destructive"},
                {"text": tr("webui.start_comfyui_and_studio"), "role": "primary"},
            ],
            default_index=2,
            theme_manager=self.theme_manager,
        )
        dlg.exec_()
        result = dlg.get_result()
        if result == 2:
            self._start_comfyui_then_webui()
        elif result == 1:
            self._start_webui(with_comfyui=False)

    def _is_comfyui_running(self) -> bool:
        """ComfyUI 是否在跑 (直接 HTTP 探活 /system_stats).

        不能依赖 pidfile: 首页 GUI 启动 ComfyUI (走 core/runner_start + ProcessManager)
        不写 pidfile (只有 CLI 路径 start_service 才写). 用 pidfile 判断会让"首页启的
        ComfyUI"永远探不到, 误弹"是否同时启动". 这里跟首页 process_manager.py 用同款
        is_http_reachable(app), 端口读 app.custom_port, 不碰 pidfile.
        """
        try:
            from core.probe import is_http_reachable
            return bool(is_http_reachable(self.app, _log=False))
        except Exception:
            return False

    def _start_comfyui_then_webui(self):
        """先启 ComfyUI (后台线程), 成功后再启 WebUI工作台.

        必须在后台线程调 start_service: start_service 阻塞等就绪, 而 ready 信号
        (pm.on_start_success) 是经 _post_to_ui 投递到 UI 线程执行的 —— 若在 UI 主线程
        同步调, 主线程被 wait_for_start 占住收不到那个投递, 死锁到 60s 超时再误判失败
        (界面也会冻死). 跟 _start_webui/_stop_webui 一样走"后台线程 + invokeMethod 回主线程".
        """
        self._set_state(STATE_WAITING_COMFYUI)

        def _worker():
            try:
                from core.cli.runner import start_service
                res = start_service(self.app, no_wait=False, timeout=60) or {}
                # start_service 返回 started/ready (无 ok 字段); ready=True 才算真就绪.
                ok = bool(res.get("ready"))
                err = res.get("error")
            except Exception as e:
                ok = False
                err = str(e)
                try:
                    self.app.logger.warning("ComfyUI 启动异常: %s", e)
                except Exception:
                    pass
            QtCore.QMetaObject.invokeMethod(
                self, "_after_comfyui_start",
                QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, ok),
                QtCore.Q_ARG(str, err or ""),
            )

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    @QtCore.pyqtSlot(bool, str)
    def _after_comfyui_start(self, ok: bool, err: str):
        """ComfyUI 启动完成后回主线程: 成功 -> 继续启 WebUI工作台; 失败 -> 弹窗."""
        if not ok:
            self._refresh_state()  # 恢复按钮状态
            DialogHelper.show_warning(
                self, tr("openjutsu.comfyui_startup_failed"),
                tr("webui.comfyui_startup_failed_webui_studio_did") % (err or ""),
            )
            return
        self._start_webui(with_comfyui=False)

    def _start_home_service(self, auto_open):
        self._start_webui(with_comfyui=False, auto_open=auto_open)

    def stop_from_home(self):
        if self._state == STATE_RUNNING:
            self._stop_webui()

    def _start_webui(self, with_comfyui: bool, *, auto_open=True):
        """后台启 WebUI工作台."""
        if self._pm is None:
            self._pm = WebuiProcessManager(self.app)
        self._set_state(STATE_STARTING)

        def _worker():
            try:
                res = self._pm.start_webui(timeout=60)
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            started_ok = bool(res.get("ok"))
            err = res.get("error")
            # _state 切换交回主线程 slot 做 (不跨线程写); err 在主线程弹窗.
            QtCore.QMetaObject.invokeMethod(
                self, "_after_action_done",
                QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, started_ok),
                QtCore.Q_ARG(str, err or ""),
            )
            # 自动打开浏览器必须在主线程做: webbrowser.open 在后台线程会静默失败
            # (Windows 上注册表查询/COM 初始化依赖主线程). 启动成功才考虑打开.
            if started_ok and auto_open and self._should_auto_open():
                QtCore.QMetaObject.invokeMethod(
                    self, "_open_url_after_start",
                    QtCore.Qt.QueuedConnection,
                )

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    def _should_auto_open(self) -> bool:
        """是否启动后自动打开浏览器.

        browser_open_mode 缺省视为 "default" (跟下拉框默认选中 "使用默认浏览器" 一致),
        不再回退到老的 auto_open_browser 布尔 (老字段默认 False, 会让"看起来已开启"的
        下拉选项静默失效). 只有显式 disable / none 才不打开.
        """
        mode = (self._webui_options().get("browser_open_mode") or "default").strip().lower()
        return mode not in ("disable", "none")

    def _open_url(self, url: str) -> None:
        """按 browser_open_mode 打开 URL (disable/default/webbrowser)."""
        opts = self._webui_options()
        mode = opts.get("browser_open_mode") or "default"
        if mode == "disable":
            return
        if mode == "webbrowser":
            cpath = (opts.get("custom_browser_path") or "").strip()
            if cpath and os.path.exists(cpath):
                try:
                    subprocess.Popen([cpath, url])
                    return
                except Exception as e:
                    try:
                        self.app.logger.warning("用指定浏览器打开失败: %s, 回退默认", e)
                    except Exception:
                        pass
        try:
            webbrowser.open(url)
        except Exception as e:
            try:
                self.app.logger.warning("打开浏览器失败: %s", e)
            except Exception:
                pass

    def _browser_url(self) -> str:
        """供"打开浏览器"用的 URL: 永远走 127.0.0.1, 不用 display_host.

        display_host 是服务端 *绑定* 地址, listen_lan 勾选时为 0.0.0.0 ——
        浏览器把 0.0.0.0 当客户端地址打不开 (跟首页 open_web 一律用 127.0.0.1 同理).
        """
        info = self._resolve_paths()
        return "http://127.0.0.1:%s/" % info["port"]

    def _on_open_browser(self):
        """打开网页按钮."""
        self._open_url(self._browser_url())

    def _stop_webui(self):
        if self._pm is None:
            self._pm = WebuiProcessManager(self.app)
        self._set_state(STATE_STOPPING)

        def _worker():
            self._pm.stop_webui(timeout=10)
            # _state 切换交回主线程 slot 做 (不跨线程写).
            QtCore.QMetaObject.invokeMethod(
                self, "_after_action_done",
                QtCore.Qt.QueuedConnection,
                QtCore.Q_ARG(bool, False),  # is_start=False -> 停止完成
                QtCore.Q_ARG(str, ""),
            )

        import threading
        threading.Thread(target=_worker, daemon=True).start()

    @QtCore.pyqtSlot(bool, str)
    def _after_action_done(self, started_ok: bool, err: str):
        """启动/停止 worker 完成后回主线程切换 _state + 刷新 UI.

        统一入口: 启动成功 -> RUNNING; 启动失败 -> READY (弹 err); 停止完成 -> READY.
        _state 只在此 (主线程) 写, 避免 worker 跨线程写.
        """
        home_start = self._finish_home_start(started_ok, err)
        if started_ok:
            self._set_state(STATE_RUNNING)
            return
        # 启动失败或停止完成: 回 READY. 启动失败且有 err 则弹窗 (停止无 err 不弹).
        self._set_state(STATE_READY)
        if err and not home_start:
            DialogHelper.show_warning(
                None, tr("webui.webui_studio_startup_failed"),
                tr("webui.webui_studio_startup_failed_s_see") % err,
            )

    def _on_remove_clicked(self):
        """移除工作台: 弹确认 -> 删 webui 目录.

        双保险: 按钮 setEnabled(False) 已经禁用了 NOT_INSTALLED/RUNNING/busy 状态,
        这里再补一道 _is_busy / running 检查防定时器竞态.
        """
        # 双保险: 中间态拒绝 (防定时器竞态把态刷回稳定态)
        if self._is_busy():
            return
        info = self._resolve_paths()
        webui_path = info["webui_path"]
        if webui_path is None or not webui_path.exists():
            DialogHelper.show_warning(self, tr("common.cannot_remove"), tr("webui.webui_studio_folder_not_found_nothing"))
            return
        # 双保险: 检查 webui 仍在跑 (按钮已禁用但兜底)
        if self._pm is None:
            self._pm = WebuiProcessManager(self.app)
        if self._pm.is_running():
            DialogHelper.show_warning(
                self, tr("common.cannot_remove"),
                tr("webui.stop_webui_studio_before_removing_it"),
            )
            return

        dlg = CustomConfirmDialog(
            parent=self,
            title=tr("webui.remove_webui_studio"),
            content=(
                tr("webui.permanently_delete_this_folder_and_all", webui_path=webui_path)
            ),
            buttons=[
                {"text": tr("common.cancel"), "role": "normal"},
                {"text": tr("companion.confirm_removal"), "role": "destructive"},
            ],
            default_index=0,
            theme_manager=self.theme_manager,
        )
        dlg.exec_()
        result = dlg.get_result()
        if result != 1:
            # 取消 (或弹窗关闭)
            return

        # 确认 -> rmtree (带 .git handle-leak 重试)
        ok, remaining = self._safe_rmtree(webui_path)
        if not ok:
            try:
                self.app.logger.warning(
                    "WebUI 工作台删除残留 %d 项: %s",
                    len(remaining),
                    "; ".join(f"{p} -> {e}" for p, e in remaining[:5]),
                )
            except Exception:
                pass
            sample = "; ".join(f"{p}" for p, _ in remaining[:3])
            hint = (
                tr("webui.could_not_delete_files_antivirus_software", value1=len(remaining), sample=sample)
            )
            DialogHelper.show_warning(self, tr("companion.removal_failed"), hint)
            return

        # 失效 deps 缓存, 重新探测状态
        self._reset_deps_cache('remove')
        self._refresh_state(force=True)

    @QtCore.pyqtSlot()
    def _open_url_after_start(self):
        """启动成功后在主线程打开浏览器 (webbrowser.open 在后台线程会静默失败)."""
        if self._should_auto_open():
            self._open_url(self._browser_url())

    def _download_webui(self):
        """下载 (git clone) + 完成后自动 setup deps."""
        info = self._resolve_paths()
        webui_path = info["webui_path"]
        if not webui_path:
            return
        download_url = info["download_url"]

        self._set_state(STATE_DOWNLOADING)

        def runner(on_progress):
            # clone
            try:
                res = clone_webui(
                    self.app, webui_path, repo_url=download_url,
                    on_progress=on_progress,
                    logger=self.app.logger,
                )
            except Exception as e:
                res = {"ok": False, "error": str(e)}
            if not res.get("ok"):
                return {"ok": False, "error": res.get("error") or tr("common.unknown")}
            # 同一 worker 内继续装依赖, 不走 self._setup_deps(silent=True)
            # 那个起新 thread 的旧路径 (双 worker 竞态隐患源头).
            py = info["python_path"]
            req = info["webui_path"] / "requirements.txt" if info["webui_path"] else None
            if py and py.exists() and req and req.exists():
                idx_url = resolve_pypi_index_url(self.app)
                install_webui_requirements(
                    py, req, index_url=idx_url,
                    on_progress=on_progress,
                    logger_=self.app.logger,
                    hf_endpoint=self._resolve_hf_endpoint(),
                )
            return {"ok": True}

        def on_done(result):
            if not result.get("ok"):
                self._after_download(tr("common.download_failed") + (result.get("error") or tr("common.unknown")))
            else:
                self._after_download(tr("webui.download_complete"))

        # 任务标题明确说出在拉哪个仓库 (repo short name + full owner/repo)
        # 和走哪条代理 (与更新工作台一致; 用户在弹窗打开第一秒就知道走了哪条路).
        dl_repo_url = info.get("download_url") or "https://github.com/MieMieeeee/Comfyui-Workbench-Mie.git"
        dl_repo_short = (dl_repo_url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git") or "WebUI")
        # 镜像名必须在 describe_webui_proxy_for_mirror 之前赋值, 否则触发 UnboundLocalError.
        dl_mirror_name = info.get("download_mirror") or WEBUI_DEFAULT_MIRROR
        dl_proxy_desc = describe_webui_proxy_for_mirror(dl_mirror_name, getattr(self.app, "config", None))
        dl_task_title = tr("webui.download_mirror", dl_repo_short=dl_repo_short, dl_mirror_name=dl_mirror_name, dl_proxy_desc=dl_proxy_desc)
        self._run_with_progress(dl_task_title, runner, on_done)

    @QtCore.pyqtSlot(str, str)
    def _after_download(self, msg: str, repo: str = ""):
        # 下载流程可能顺带跑 install_webui_requirements; 不论成功失败都得
        # 失效 deps 探测缓存, 否则下次 _detect_state 会命中装之前的 
        # `ok=False` 缓存, UI 永远停在 STATE_NO_DEPS ("安装依赖").
        self._reset_deps_cache("download")
        if msg.startswith(tr("webui.download_failed")):
            self._set_state(STATE_NOT_INSTALLED)
            err_text = msg.replace(tr("common.download_failed"), "", 1) if msg.startswith(tr("common.download_failed")) else msg
            retry_dlg = CustomConfirmDialog(
                parent=self,
                title=tr("webui.download_failed"),
                content=(
                    tr("webui.could_not_download_reason_the_repository", value1=repo or tr("webui.proxy_repository"), err_text=err_text)
                ),
                buttons=[
                    {"text": tr("common.close"), "role": "normal"},
                    {"text": tr("common.retry_now"), "role": "primary"},
                ],
                default_index=1,
                theme_manager=self.theme_manager,
            )
            retry_dlg.exec_()
            retry = (retry_dlg.get_result() == 1)
            if retry:
                try:
                    self._on_primary_clicked()
                except Exception:
                    pass
        else:
            # success: 显式离开 busy 态 (re-detect). _refresh_state 在 busy 时直接 return.
            self._set_state(self._detect_state())

    def _run_with_progress(self, task_title, runner, on_done_slot, parent=None):
        """后台任务调度 helper: 弹进度窗 + 注册后台任务 + on_progress 派发.

        流程:
        - parent 是 QWidget 则建 ProgressDialog (show_cancel=False, show_background=True)
        - app._bg_task_registry 非空则注册后台任务 (侧边栏"后台任务"可看)
        - runner 跑后台线程; on_progress(文本, percent) 经 ui_post 投回主线程
        - runner 返回后调 _do_finish: registry.complete + pd.mark_complete + pd.close

        适配: parent 不是 QWidget (测试 / 纯 CLI) 跳弹窗; 无 _bg_task_registry 跳注册表.
        """
        from ui_qt.widgets.progress_dialog import ProgressDialog
        from PyQt5 import QtWidgets

        parent = parent or self.app
        registry = getattr(self.app, "_bg_task_registry", None)
        task_id = registry.register(task_title) if registry else None
        if isinstance(parent, QtWidgets.QWidget):
            pd = ProgressDialog(
                parent,
                title=task_title,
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
                    _label = tr("common.done") if success else tr("common.finished_with_errors")
                    pd.mark_complete(_label)
                    pd.close()
                except Exception:
                    pass

        def _finish(success, result):
            _ui_post = getattr(self.app, "ui_post", None)
            if _ui_post:
                _ui_post(lambda: _do_finish(success))
                # on_done_slot 也必须在主线程跳 (会动 _set_state / DialogHelper 等 Qt widgets)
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



    def _setup_deps(self, silent: bool = False):
        """装依赖.

        silent=True 时跳过早退分支的 DialogHelper 提示.
        """
        info = self._resolve_paths()
        py = info["python_path"]
        req = info["webui_path"] / "requirements.txt" if info["webui_path"] else None
        if not py or not py.exists():
            self._set_state(STATE_NO_DEPS)
            if not silent:
                DialogHelper.show_warning(self, tr("webui.python_unavailable"), tr("webui.invalid_python_path_s") % py)
            self._refresh_state()
            return
        if not req or not req.exists():
            self._set_state(STATE_NO_DEPS)
            if not silent:
                DialogHelper.show_warning(
                    self, tr("webui.requirements_txt_missing"),
                    tr("webui.no_requirements_txt_in_the_webui") % req,
                )
            self._refresh_state()
            return

        self._set_state(STATE_INSTALLING_DEPS)

        def runner(on_progress):
            idx_url = resolve_pypi_index_url(self.app)
            res = install_webui_requirements(
                py, req, index_url=idx_url,
                on_progress=on_progress,
                logger_=self.app.logger,
                hf_endpoint=self._resolve_hf_endpoint(),
            )
            return {"ok": res.get("ok") is True, "error": res.get("error") or ""}

        def on_done(result):
            self._after_setup(result.get("ok"), result.get("error", ""))

        # 任务标题明确说出 PyPI 镜像源 + requirements.txt 路径, 用户能立刻分辨
        # "装哪个的依赖", "走哪条 PyPI 镜像" (避免点完按钮干等时全靠掌).
        pypi_idx = (resolve_pypi_index_url(self.app) or "").rstrip("/")
        pypi_short = pypi_idx.rsplit("/", 1)[-1] if pypi_idx else tr("common.default")
        req_short_name = req.name if req else "requirements.txt"
        # 镜像不直接影响 install, 但写到 title 里和 download 一致, 让用户看到
        # "安装依赖 (镜像: gitee, PyPI: 阿里云, 文件: requirements.txt)".
        _in_mirror = info.get("download_mirror") or WEBUI_DEFAULT_MIRROR
        install_task_title = (
            tr("webui.install_dependencies_mirror_pypi_file", _in_mirror=_in_mirror, pypi_short=pypi_short, req_short_name=req_short_name)
        )
        self._run_with_progress(install_task_title, runner, on_done)

    @QtCore.pyqtSlot(bool, str)
    def _after_setup(self, ok: bool, err: str):
        # 依赖刚装过 (或尝试过), 失效探测缓存 (下次 _detect_state 重新探测)
        self._reset_deps_cache("setup")
        if not ok:
            # 失败 dialog 与 _after_update / _after_download 一致: [关闭 / 立即重试],
            # body 明确说是哪个 python / 哪个 requirements / 走哪个 PyPI 镜像,
            # 不再是" pip install 失败"这么稀里糊涂.
            # runner 里的 py / req / idx_url 在出事时在局部 scope, 不能跨 on_done 读到;
            # 采用 _resolve_paths() 重新取, 要么走 fallback.
            try:
                info2 = self._resolve_paths()
                py2 = str(info2.get("python_path") or "python")
                req_base = info2.get("webui_path")
                req2 = str((req_base / "requirements.txt")) if req_base else "requirements.txt"
            except Exception:
                py2 = "python"; req2 = "requirements.txt"
            try:
                pypi_str = (resolve_pypi_index_url(self.app) or tr("common.default")).rstrip("/")
            except Exception:
                pypi_str = tr("common.default")
            setup_dlg = CustomConfirmDialog(
                parent=self,
                title=tr("h3.dependency_installation_failed"),
                content=(
                    tr("webui.could_not_install_webui_studio_dependencies", value1=err or tr("common.unknown"), py2=py2, req2=req2, pypi_str=pypi_str)
                ),
                buttons=[
                    {"text": tr("common.close"), "role": "normal"},
                    {"text": tr("common.retry_now"), "role": "primary"},
                ],
                default_index=1,
                theme_manager=self.theme_manager,
            )
            setup_dlg.exec_()
            retry = (setup_dlg.get_result() == 1)
            self._set_state(STATE_NOT_INSTALLED)
            if retry:
                try:
                    self._setup_deps(silent=True)
                except Exception:
                    pass
        else:
            # success: 显式离开 busy 态 (re-detect). _refresh_state 在 busy 时直接 return.
            self._set_state(self._detect_state())

    # ---------------- 日志 (实时 tail, 复刻 LogViewerPage) ----------------
    def _resolve_log_path(self) -> Path:
        try:
            cwd = Path(getattr(self.app, "_cwd", ".") or ".")
        except Exception:
            cwd = Path(".")
        return cwd / "launcher" / "webui.log"

    def showEvent(self, event):
        """页面首次显示时按需加载最近历史 (之后靠 tailer 跟随)."""
        super().showEvent(event)
        if not self._history_loaded:
            self._history_loaded = True
            try:
                self._load_recent_history()
            except Exception:
                pass

    def _load_recent_history(self):
        """读日志文件最后 N 行批量填进视图 (复刻 LogViewerPage).

        read_tail_lines 已按 \\n 切行、剥掉行尾 \\r, 历史行都是已固化的完整行,
        直接进 batch buffer (剥 ANSI 后), 不走 VirtualTerminal."""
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
        """启动 tailer (从 EOF 跟新行). 复刻 LogViewerPage.start_tailing."""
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
        # 每次启动用全新 emitter (1:1 与 tailer 生命周期), 避免 disconnect 静默失败导致重复渲染
        self._emitter = _LineEmitter()
        # UniqueConnection 作双保险防重复挂同一 slot; 但它在测试/某些 PyQt5 环境下偶发抛
        # TypeError('connection is not unique') (Qt 跨实例信号槽注册冲突), 失败时回退普通连接.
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
        """停止 tailer (清 tailer + emitter 引用). 复刻 LogViewerPage.stop_tailing."""
        if self._tailer is not None:
            try:
                self._tailer.stop()
            except Exception:
                pass
            self._tailer = None
        self._emitter = None
        # 收尾: 把 VirtualTerminal 残留的 active_line flush 成完整行, 避免进度条卡末尾.
        active = self._vt.active_line
        if active:
            self._vt.reset()
            self._enqueue_batch(strip_ansi(active))

    def _on_line_from_tailer(self, line: str) -> None:
        """tailer 线程回调: 通过 signal 投到 UI 线程. stop 后丢弃尾包."""
        emitter = self._emitter
        if emitter is None:
            return
        emitter.line_received.emit(line)

    def _on_line_main(self, line: str) -> None:
        """UI 线程: 喂给 VirtualTerminal 解释 \\r/\\n, 已固化行入缓冲, 活动行单独渲染."""
        finalized = self._vt.feed(line)
        for fl in finalized:
            if fl:  # 跳过真正空字符串; 保留含空白的行 (合法日志分隔)
                self._enqueue_batch(strip_ansi(fl))
        # active_line 可能变了 (tqdm 进度帧刷新), 触发 flush 重绘活动行
        self._enqueue_batch(None)

    def _enqueue_batch(self, line) -> None:
        """行入缓冲, 启动 50ms 定时器统一 flush (复刻 LogViewerPage).
        None 表示只触发活动行刷新 (active_line 可能变了)."""
        if line is not None:
            self._batch_buffer.append(line)
        if self._batch_timer is None:
            self._batch_timer = QtCore.QTimer(self)
            self._batch_timer.setSingleShot(True)
            self._batch_timer.timeout.connect(self._flush_batch)
        if not self._batch_timer.isActive():
            self._batch_timer.start(_BATCH_INTERVAL_MS)

    def _flush_batch(self) -> None:
        """把缓冲行 + 活动行一次性写入 + 滚到底 (复刻 LogViewerPage).

        活动行 (VirtualTerminal 的 active_line, 如 tqdm 进度条) 是 QTextEdit 末尾独立块,
        下次 flush 先删再覆盖写, 模拟 \\r 覆盖当前行语义.
        """
        active = strip_ansi(self._vt.active_line)
        if not self._batch_buffer and not active and not self._has_active_line:
            return
        text = "\n".join(self._batch_buffer)
        self._batch_buffer.clear()
        cursor = self._log_view.textCursor()
        cursor.movePosition(QtGui.QTextCursor.End)
        # 清空上一轮残留的活动行块内文本 (\\r 覆盖语义: 整行重写)。
        # 关键: 用 StartOfBlock + EndOfBlock(KeepAnchor) 选中块内文本 (不含块分隔符),
        # 不能用 BlockUnderCursor —— 后者连带删块分隔符,导致后续 insertText 粘到前一行。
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
        """清空日志视图."""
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

    # ---------------- 外部 hook ----------------
    def refresh_after_env_switch(self):
        """env 切换后刷新 (QtApp.refresh_after_env_switch 调)."""
        try:
            # env 换了, py/webui_path 可能变, 失效探测缓存
            self._deps_cache_key = None
            self._deps_cache_result = None
            # 日志 tailer 重定向到新路径 (复刻 qt_app 对 LogViewerPage 的处理).
            # tailer 部分单独 try: 即使 tailer 重建失败 (如测试环境 UniqueConnection
            # 偶发冲突), 也不能拖累后面的 _refresh_state (状态机必须刷新).
            try:
                self._stop_log_tail()
                self._history_loaded = False
                self._log_view.clear()
                self._log_path = self._resolve_log_path()
                self._start_log_tail()
            except Exception as e:
                try:
                    self.app.logger.warning("refresh_after_env_switch: 日志 tailer 重建失败: %s", e)
                except Exception:
                    pass
            # 状态刷新独立于 tailer: 不带 force (env 切换 GUI 侧已限制; 本页 busy 时不打断).
            self._refresh_state()
        except Exception:
            pass
