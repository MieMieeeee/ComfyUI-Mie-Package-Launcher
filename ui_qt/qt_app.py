# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportUndefinedVariable=false, reportOptionalMemberAccess=false, reportIncompatibleMethodOverride=false
from core.i18n import tr
import os
import sys
import subprocess
from pathlib import Path
from PyQt5 import QtWidgets, QtCore, QtGui
from PyQt5.QtCore import Qt
from utils import paths as PATHS
from utils.logging import install_logging
from config.manager import ConfigManager
from config.migrations import resolve_active_paths
from services.di import ServiceContainer
from core.version_service import refresh_version_info
from core.process_manager import ProcessManager
from core import process_events
from core.orphan_killer import stop_orphan_webui, stop_orphan_companions
from core.version_workers import (
    PythonVersionWorker,
    TorchVersionWorker,
    ComfyUIVersionWorker,
    FrontendVersionWorker,
    TemplateVersionWorker,
    GitStatusWorker,
    GpuCheckWorker,
    GpuEnumerateWorker,
    BaseVersionWorker,
)
from core.app_state import AppState
from core.ui_scaling import resolve_ui_scale
from services.git_service import GitService
from utils import common as COMMON
from ui import assets_helper as ASSETS
from utils import pip as PIPUTILS
from utils.common import run_hidden
from utils.net import describe_git_proxy
from ui_qt.theme_manager import ThemeManager
from ui_qt.visual_icons import icon_accent, set_line_icon
from ui_qt.native_titlebar import set_titlebar_theme
from ui_qt.native_display import (
    align_window_screen, is_display_change, sync_backing_store,
    watch_display_power, window_display,
)
from ui_qt.nav_badge import set_nav_text
from ui_qt.widgets.dialog_helper import DialogHelper
from ui_qt.theme_styles import CHECK_MARK_SVG, ThemeStyles, ThemeColors
from ui_qt.pages.launch_page import LaunchPage
from ui_qt.pages.version_page import VersionPage
from ui_qt.pages.models_page import ModelsPage
from ui_qt.pages.about_me_page import AboutMePage
from ui_qt.pages.about_comfyui_page import AboutComfyUIPage
from ui_qt.pages.about_launcher_page import AboutLauncherPage
from ui_qt.pages.plugins_page import PluginsPage, PluginController
from ui_qt.pages.pip_page import PipPage, PipController
from ui_qt.pages.system_settings_page import SystemSettingsPage
from ui_qt.pages.webui_page import WebuiPage
from ui_qt.pages.openjutsu_page import OpenjutsuPage
from ui_qt.pages.h3_page import H3Page
from ui_qt.pages.advanced_services_page import AdvancedServicesPage
from ui_qt.widgets.tray_icon import LauncherTray
from ui_qt.log_viewer import LogViewerPage


class Var:
    def __init__(self, value=""):
        self._v = value
        self._watchers = []

    def get(self):
        return self._v

    def set(self, v):
        self._v = v
        for w in self._watchers:
            try:
                w(v)
            except Exception:
                pass

    def bind(self, fn):
        self._watchers.append(fn)


class BoolVar:
    def __init__(self, value=False):
        self._v = bool(value)

    def get(self):
        return self._v

    def set(self, v):
        self._v = bool(v)


class BigBtnProxy:
    def __init__(self):
        self._btn = None
        self._status_label = None
        self._action_label = None
        self._state = "idle"
        self._text = None
        self._display_status = None
        self._display_action = None
        self._idle_action = None

    def attach(self, qbtn, status_label=None, action_label=None, *, idle_action=None):
        self._btn = qbtn
        self._status_label = status_label
        self._action_label = action_label
        self._idle_action = idle_action
        self.set_state(self._state)
        if self._text is not None:
            self._apply_text(self._text)

    def set_state(self, s):
        self._state = s
        set_launch_state = getattr(self._btn, "set_launch_state", None)
        if set_launch_state is not None:
            set_launch_state(s)

    def set_text(self, t):
        self._text = t
        self._apply_text(t)

    def set_display(self, status, action=""):
        """设置双行显示：状态行（大字）+ 操作行（小字）"""
        if not action and self._state == "idle" and self._idle_action is not None:
            action = self._idle_action()
        if (
            self._display_status == status
            and self._display_action == action
        ):
            return
        self._display_status = status
        self._display_action = action
        self._text = f"{status}\n{action}" if action else status
        if self._status_label is not None:
            if self._status_label.text() != status:
                self._status_label.setText(status)
            self._status_label.setVisible(True)
        if self._action_label is not None:
            if self._action_label.text() != action:
                self._action_label.setText(action)
            want_visible = bool(action)
            if self._action_label.isVisible() != want_visible:
                self._action_label.setVisible(want_visible)
        if self._status_label is None and self._btn is not None:
            try:
                if self._btn.text() != self._text:
                    self._btn.setText(self._text)
            except Exception:
                pass

    def _apply_text(self, t):
        if self._status_label is not None:
            if '\n' in t:
                parts = t.split('\n', 1)
                if self._status_label.text() != parts[0]:
                    self._status_label.setText(parts[0])
                self._status_label.setVisible(True)
                if self._action_label is not None:
                    sub = parts[1]
                    if self._action_label.text() != sub:
                        self._action_label.setText(sub)
                    want_visible = bool(sub)
                    if self._action_label.isVisible() != want_visible:
                        self._action_label.setVisible(want_visible)
            else:
                if self._status_label.text() != t:
                    self._status_label.setText(t)
                self._status_label.setVisible(True)
                if self._action_label is not None:
                    if self._action_label.text():
                        self._action_label.setText("")
                    if self._action_label.isVisible():
                        self._action_label.setVisible(False)
        elif self._btn is not None:
            try:
                if self._btn.text() != t:
                    self._btn.setText(t)
            except Exception:
                pass


class QtRootAdapter:
    def after(self, ms, fn):
        single_shot = getattr(QtCore.QTimer, "singleShot")
        delay = max(0, int(ms))
        app = QtWidgets.QApplication.instance()
        if app is not None:
            try:
                single_shot(delay, app, fn)
                return
            except TypeError:
                pass
        single_shot(delay, fn)

    def after_idle(self, fn):
        self.after(0, fn)


class UiInvoker(QtCore.QObject):
    _invoke_signal = QtCore.pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._qt_invoke_signal = type(self)._invoke_signal.__get__(self, type(self))
        self._qt_invoke_signal.connect(self._on_invoke)

    @property
    def invoke_signal(self):
        return type(self)._invoke_signal

    def emit_invoke(self, fn):
        self._qt_invoke_signal.emit(fn)

    def _on_invoke(self, fn):
        try:
            fn()
        except Exception:
            pass


# 保留旧的 VersionWorker 类作为备用（向后兼容）
class VersionWorker(QtCore.QThread):
    pythonVersion = QtCore.pyqtSignal(str)
    torchVersion = QtCore.pyqtSignal(str)
    frontendVersion = QtCore.pyqtSignal(str)
    templateVersion = QtCore.pyqtSignal(str)
    coreVersion = QtCore.pyqtSignal(str)
    gitStatus = QtCore.pyqtSignal(str)
    gpuDriverStatus = QtCore.pyqtSignal(str)

    def __init__(self, app, scope="all"):
        super().__init__()
        self.app = app
        self.scope = scope

    def run(self):
        try:
            # 多环境支持：读激活环境的路径
            paths = (
                self.app.get_active_paths()
                if hasattr(self.app, "get_active_paths")
                else (self.app.config.get("paths", {})
                      if isinstance(self.app.config, dict) else {})
            )
            base = Path(paths.get("comfyui_root") or ".").resolve()
            root = (base / "ComfyUI").resolve()
        except Exception:
            base = Path(".").resolve()
            root = base / "ComfyUI"

        if not root.exists():
            if self.scope in ("all", "python_related"):
                self.pythonVersion.emit(tr("common.not_found"))
                self.torchVersion.emit(tr("common.not_found"))
                self.frontendVersion.emit(tr("common.not_found"))
                self.templateVersion.emit(tr("common.not_found"))
                self.gpuDriverStatus.emit(tr("qt_app.not_checked"))
            if self.scope in ("all", "core_only", "selected"):
                self.coreVersion.emit(tr("common.not_found"))
                self.gitStatus.emit(tr("common.not_found"))
            return

        try:
            self.app.logger.info(
                "UI: 版本线程启动 scope=%s root=%s py=%s",
                str(self.scope),
                str(root),
                str(self.app.python_exec),
            )
        except Exception:
            pass
        try:
            if self.scope in ("all", "python_related"):
                try:
                    r = run_hidden(
                        [self.app.python_exec, "--version"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    val = (
                        r.stdout.strip().replace("Python ", "")
                        if r.returncode == 0
                        else tr("common.fetch_failed")
                    )
                    self.pythonVersion.emit(val)
                    self.app.logger.info("UI: Python 版本=%s", val)
                except Exception:
                    self.pythonVersion.emit(tr("common.fetch_failed"))
                try:
                    v = PIPUTILS.get_package_version(
                        "torch", self.app.python_exec, logger=self.app.logger
                    )
                    self.torchVersion.emit(v or tr("common.not_installed"))
                    self.app.logger.info("UI: Torch 版本=%s", v or "未安装")
                except Exception:
                    self.torchVersion.emit(tr("common.fetch_failed"))
                try:
                    vf = PIPUTILS.get_package_version(
                        "comfyui-frontend-package",
                        self.app.python_exec,
                        logger=self.app.logger,
                    ) or PIPUTILS.get_package_version(
                        "comfyui_frontend_package",
                        self.app.python_exec,
                        logger=self.app.logger,
                    )
                    self.frontendVersion.emit(vf or tr("common.not_installed"))
                    self.app.logger.info("UI: 前端包版本=%s", vf or "未安装")
                except Exception:
                    self.frontendVersion.emit(tr("common.fetch_failed"))
                try:
                    vt = PIPUTILS.get_package_version(
                        "comfyui-workflow-templates",
                        self.app.python_exec,
                        logger=self.app.logger,
                    ) or PIPUTILS.get_package_version(
                        "comfyui_workflow_templates",
                        self.app.python_exec,
                        logger=self.app.logger,
                    )
                    self.templateVersion.emit(vt or tr("common.not_installed"))
                    self.app.logger.info("UI: 模板库版本=%s", vt or "未安装")
                except Exception:
                    self.templateVersion.emit(tr("common.fetch_failed"))
                # 检测显卡驱动状态
                try:
                    gpu_status = self._check_gpu_driver()
                    self.gpuDriverStatus.emit(gpu_status)
                    self.app.logger.info("UI: 显卡驱动状态=%s", gpu_status)
                except Exception as e:
                    self.gpuDriverStatus.emit(tr("common.check_failed"))
                    self.app.logger.warning("UI: 显卡驱动检测失败: %s", e)
            if self.scope in ("all", "core_only", "selected"):
                try:
                    git_cmd, git_text = self.app.resolve_git()
                    if git_cmd is None:
                        self.gitStatus.emit(tr("common.git_not_found"))
                    elif not root.exists():
                        self.gitStatus.emit(tr("common.comfyui_not_found"))
                    else:
                        self.gitStatus.emit(git_text or "")
                    if git_cmd and root.exists():
                        # 获取 commit hash
                        commit = ""
                        try:
                            r2 = run_hidden(
                                [git_cmd, "rev-parse", "--short", "HEAD"],
                                cwd=str(root),
                                capture_output=True,
                                text=True,
                                timeout=8,
                            )
                            commit = r2.stdout.strip() if r2.returncode == 0 else ""
                        except Exception:
                            pass

                        # 检测 HEAD 是否精确在 tag 上
                        exact_tag = None
                        try:
                            r3 = run_hidden(
                                [git_cmd, "describe", "--tags", "--exact-match", "HEAD"],
                                cwd=str(root),
                                capture_output=True,
                                text=True,
                                timeout=8,
                            )
                            if r3.returncode == 0:
                                exact_tag = r3.stdout.strip()
                        except Exception:
                            pass

                        # 获取日期
                        date_str = None
                        try:
                            r4 = run_hidden(
                                [git_cmd, "log", "-1", "--format=%cs", "HEAD"],
                                cwd=str(root),
                                capture_output=True,
                                text=True,
                                timeout=8,
                            )
                            if r4.returncode == 0:
                                date_str = r4.stdout.strip() or None
                        except Exception:
                            pass

                        # 格式化
                        if exact_tag:
                            display = f"{exact_tag} ({date_str})" if date_str else exact_tag
                        else:
                            display = f"{commit} ({date_str})" if commit and date_str else (commit or tr("common.not_found"))

                        try:
                            if hasattr(self.app, "comfyui_commit"):
                                self.app.comfyui_commit.set(display)
                        except Exception:
                            pass
                        self.coreVersion.emit(display)
                        try:
                            self.app.logger.info("UI: 内核版本标签已生成")
                        except Exception:
                            pass
                except Exception:
                    self.coreVersion.emit(tr("common.not_found"))
        except Exception:
            pass

    def _check_gpu_driver(self):
        """检测显卡驱动状态

        分两步检测：
        1. 显卡型号检测（nvidia-smi 或 pynvml）- 稳定，不会崩溃
        2. PyTorch 兼容性检测（torch）- 如果崩溃说明兼容性问题
        """
        import subprocess

        try:
            self.app.logger.info("UI: 开始检测显卡驱动状态...")
            self.app.logger.info("UI: python_exec=%s", self.app.python_exec)
        except Exception:
            pass

        # ========== 第一步：检测显卡型号（用 pynvml，稳定） ==========
        gpu_name = None
        driver_version = None

        # 方法1: 使用 pynvml（最稳定）
        pynvml_script = """
import sys
import os
import warnings
warnings.filterwarnings("ignore")

try:
    import pynvml
    pynvml.nvmlInit()
    count = pynvml.nvmlDeviceGetCount()
    if count > 0:
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(handle)
        if isinstance(name, bytes):
            name = name.decode("utf-8")
        driver = pynvml.nvmlSystemGetDriverVersion()
        if isinstance(driver, bytes):
            driver = driver.decode("utf-8")
        # 计算能力需要通过其他方式获取，pynvml 不直接支持
        print(f"OK:{name}|{driver}", flush=True)
    else:
        print("INFO:无GPU", flush=True)
    pynvml.nvmlShutdown()
except ImportError:
    print("INFO:pynvml未安装", flush=True)
except Exception as e:
    print(f"ERROR:{e}", flush=True)
"""

        try:
            r = run_hidden(
                [self.app.python_exec, "-c", pynvml_script],
                capture_output=True,
                text=True,
                timeout=15,
            )
            if r.returncode == 0 and r.stdout.strip().startswith("OK:"):
                parts = r.stdout.strip()[3:].split("|")
                if len(parts) >= 1:
                    gpu_name = parts[0].strip()
                if len(parts) >= 2:
                    driver_version = parts[1].strip()
                try:
                    self.app.logger.info(
                        "UI: pynvml 检测成功 - GPU=%s Driver=%s",
                        gpu_name,
                        driver_version,
                    )
                except Exception:
                    pass
        except Exception as e:
            try:
                self.app.logger.warning("UI: pynvml 检测失败 - %s", str(e))
            except Exception:
                pass

        # 方法2: 使用 nvidia-smi 作为后备
        if not gpu_name:
            try:
                import shutil

                nvidia_smi_path = shutil.which("nvidia-smi")
                if nvidia_smi_path:
                    r = run_hidden(
                        [
                            nvidia_smi_path,
                            "--query-gpu=name,driver_version",
                            "--format=csv,noheader,nounits",
                        ],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    if r.returncode == 0 and r.stdout.strip():
                        lines = r.stdout.strip().splitlines()
                        if lines:
                            parts = lines[0].split(",")
                            if len(parts) >= 1:
                                gpu_name = parts[0].strip()
                            if len(parts) >= 2:
                                driver_version = parts[1].strip()
                            try:
                                self.app.logger.info(
                                    "UI: nvidia-smi 检测成功 - GPU=%s Driver=%s",
                                    gpu_name,
                                    driver_version,
                                )
                            except Exception:
                                pass
            except Exception as e:
                try:
                    self.app.logger.warning("UI: nvidia-smi 检测失败 - %s", str(e))
                except Exception:
                    pass

        # ========== 第二步：检测 PyTorch 兼容性 ==========
        # 使用简单的检测脚本，如果崩溃说明兼容性问题
        torch_script = """
import sys
import os
import warnings
warnings.filterwarnings("ignore")

# 设置 DLL 路径
if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
    cuda_path = os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME")
    if cuda_path:
        cuda_bin = os.path.join(cuda_path, "bin")
        if os.path.isdir(cuda_bin):
            try:
                os.add_dll_directory(cuda_bin)
            except Exception:
                pass

try:
    import torch
    # 只做最基本的检测
    count = torch._C._cuda_getDeviceCount()
    if count > 0:
        # 获取计算能力
        try:
            cap = torch.cuda.get_device_capability(0)
            print(f"OK:{cap[0]}.{cap[1]}", flush=True)
        except Exception as e:
            print(f"WARN:{e}", flush=True)
    else:
        print("INFO:无CUDA设备", flush=True)
except ImportError:
    print("INFO:torch未安装", flush=True)
except RuntimeError as e:
    err = str(e)
    if "not compiled with CUDA" in err:
        print("INFO:torch无CUDA支持", flush=True)
    else:
        print(f"ERROR:{err[:60]}", flush=True)
except Exception as e:
    print(f"ERROR:{str(e)[:60]}", flush=True)
"""

        # 准备环境变量
        env = os.environ.copy()
        cuda_path = os.environ.get("CUDA_PATH") or os.environ.get("CUDA_HOME")
        if cuda_path:
            cuda_bin = os.path.join(cuda_path, "bin")
            if os.path.isdir(cuda_bin):
                env["PATH"] = cuda_bin + os.pathsep + env.get("PATH", "")

        # 只尝试一次，不重试（崩溃就是兼容性问题）
        torch_result = ""
        torch_returncode = -1
        try:
            r = run_hidden(
                [self.app.python_exec, "-c", torch_script],
                capture_output=True,
                text=True,
                timeout=15,
                env=env,
            )
            torch_result = r.stdout.strip()
            torch_returncode = r.returncode

            try:
                self.app.logger.info(
                    "UI: PyTorch 检测 returncode=%d stdout='%s'",
                    torch_returncode,
                    torch_result[:100] if torch_result else "(empty)",
                )
            except Exception:
                pass
        except subprocess.TimeoutExpired:
            torch_returncode = -1
            try:
                self.app.logger.warning("UI: PyTorch 检测超时")
            except Exception:
                pass
        except Exception as e:
            try:
                self.app.logger.error("UI: PyTorch 检测异常 - %s", str(e))
            except Exception:
                pass

        # ========== 生成结果 ==========
        display_name = gpu_name or "GPU"

        # PyTorch 崩溃（ACCESS_VIOLATION 等致命错误）
        if torch_returncode != 0 and not torch_result:
            try:
                self.app.logger.error(
                    "UI: PyTorch CUDA 运行时崩溃 (returncode=%d)，可能是显卡架构兼容性问题",
                    torch_returncode,
                )
            except Exception:
                pass
            return tr("qt_app.pytorch_cuda_mismatch_comfyui_may_crash", display_name=display_name)

        # 解析 PyTorch 结果
        if torch_result.startswith("OK:"):
            cap = torch_result[3:].strip()
            try:
                self.app.logger.info(
                    "UI: 显卡检测成功 - %s (CUDA %s)", display_name, cap
                )
            except Exception:
                pass
            return f"✓ {display_name}"

        elif torch_result.startswith("WARN:"):
            warn_msg = torch_result[5:].strip()
            try:
                self.app.logger.warning("UI: 显卡兼容性警告 - %s", warn_msg)
            except Exception:
                pass
            return f"⚠ {display_name} ({warn_msg})"

        elif torch_result.startswith("INFO:"):
            info_msg = torch_result[5:].strip()
            if "torch未安装" in info_msg or "无CUDA" in info_msg:
                return f"ℹ {display_name} ({info_msg})"
            return tr("qt_app.cpu_only", display_name=display_name)

        elif torch_result.startswith("ERROR:"):
            error_msg = torch_result[6:].strip()
            try:
                self.app.logger.error("UI: PyTorch 检测错误 - %s", error_msg)
            except Exception:
                pass
            return tr("qt_app.pytorch_error", display_name=display_name, error_msg=error_msg)

        # 无法识别的结果
        if gpu_name:
            return f"✓ {display_name}"
        return tr("common.check_failed")


from ui_qt.widgets.custom import CircleAvatar, NoWheelComboBox


def _format_update_summary(core_res, req_res):
    """Format the update result into a user-facing summary.

    实现已搬到 :mod:`core.update_summary`（纯函数模块，不依赖 Qt）。这里保留
    模块级名字是向后兼容：``ui_qt/qt_app.py`` 内部和老测试都通过这个名字引用。
    抽离原因是本模块在部分 PyQt5/sip ABI 组合下 import 时段错误，导致连这个
    纯函数都测不到；搬到 ``core`` 子包后测试可绕开段错误路径。
    """
    from core.update_summary import format_update_summary

    return format_update_summary(core_res, req_res)

def _confirm_deps_or_warn(parent, auto_update_deps_var) -> bool:
    """点击更新时检查用户是否勾选了“同时更新依赖库”。
    如果没勾，弹出提醒，让用户选择是否继续。返回 True 代表继续，False 代表取消。

    仅更新内核不更新依赖库可能造成 ComfyUI 启动后闪退或界面问题，所以这里加上一道确认。

    实现已搬到 :mod:`core.update_summary`（纯函数模块，``DialogHelper`` lazy import）。
    这里保留为向后兼容别名。抽离原因同 :func:`_format_update_summary`。
    """
    from core.update_summary import confirm_deps_or_warn

    return confirm_deps_or_warn(parent, auto_update_deps_var)


def _offer_force_update(launcher, core_res, summary, stable_only, on_done) -> bool:
    """内核更新失败且 error_code == LOCAL_MODIFICATIONS 时弹“强制更新”对话框。

    - 点击“强制更新 (stash)”：调 launcher._force_update(...) 代替本次更新流程，返回 True。
      调用方不再走普通“更新失败”提示，状态恢复也由 _force_update 负责。
    - 点击“取消”或关闭对话框：返回 False，让调用方继续走普通“更新失败”提示。
    - 对话框构造 / exec_() 抛出会被记日志后吞掉，返回 False。

    该函数为模块级函数，以保证 _finish 里的裸名查找路径与测试 ns["_offer_force_update"] 拦截一致。
    """
    logger = getattr(launcher, "logger", None)
    if logger:
        try:
            logger.info("LOCAL_MODIFICATIONS：弹强制更新对话框")
        except Exception:
            pass
    try:
        from PyQt5 import QtWidgets
        from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog
    except Exception as e:
        try:
            if logger:
                logger.error("导入对话框类失败: %s", e, exc_info=True)
        except Exception:
            pass
        return False

    error_text = ""
    branch = "master"
    try:
        if isinstance(core_res, dict):
            error_text = (core_res.get("error") or "").strip()
            branch = core_res.get("branch") or "master"
    except Exception:
        pass

    content = (
        tr("qt_app.your_comfyui_git_working_tree_has", error_text=error_text)
    )
    try:
        dlg = CustomConfirmDialog(
            parent=launcher,
            title=tr("qt_app.uncommitted_changes_detected"),
            content=content,
            buttons=[
                {"text": tr("common.cancel"), "role": "normal"},
                {"text": tr("qt_app.force_update_stash"), "role": "primary"},
            ],
            # 默认高亮“取消”，避免误操作对你的修改做删除/覆盖
            default_index=0,
            theme_manager=getattr(launcher, "theme_manager", None),
            min_width=620,
        )
        accepted = dlg.exec_()
        # 强制更新按钮 index=1
        if accepted == QtWidgets.QDialog.Accepted and dlg.get_result() == 1:
            try:
                if logger:
                    logger.info("用户选择强制更新，调用 launcher._force_update")
            except Exception:
                pass
            try:
                launcher._force_update(core_res, summary, stable_only, on_done)
            except Exception as e:
                try:
                    if logger:
                        logger.error("调用 _force_update 失败: %s", e, exc_info=True)
                except Exception:
                    pass
            return True
        return False
    except Exception as e:
        try:
            if logger:
                logger.error("强制更新对话框失败: %s", e, exc_info=True)
        except Exception:
            pass
        return False


class PyQtLauncher(QtWidgets.QMainWindow, process_events.ProcessCallback):
    def __init__(self):
        # 高分屏适配已在 comfyui_launcher_pyqt.py 中完成（必须在 QApplication 创建之前）
        # 系统托盘与关闭行为相关状态
        self._tray = None  # LauncherTray 实例，在 run() 中完成初始化
        self._tray_quit_requested = False  # 从托盘菜单退出时为 True，跳过确认对话框
        self._tray_quit_and_stop_requested = False  # 从托盘菜单选择"退出并关闭 ComfyUI"
        self._tray_warned_unavailable = False  # 避免重复警告托盘不可用
        # Win32 标题栏拖动 / 缩放期间推迟 UI 刷新，避免与 DWM 模态循环抢主线程
        self._in_size_move = False
        self._screen_refresh_pending = False
        self._pending_running_ui = None
        self.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(
            sys.argv
        )
        super().__init__()
        self._invoker = UiInvoker(self)

        def _qt_msg_handler(msg_type, context, message):
            try:
                if "libpng warning: bKGD: invalid" in (message or ""):
                    if getattr(self, "logger", None):
                        try:
                            self.logger.info("忽略 Qt 消息: %s", message)
                        except Exception:
                            pass
                    return
            except Exception:
                pass
            try:
                sys.stderr.write(str(message) + "\n")
            except Exception:
                pass

        try:
            self._prev_qt_handler = QtCore.qInstallMessageHandler(_qt_msg_handler)
        except Exception:
            self._prev_qt_handler = None
        base_root = PATHS.resolve_base_root()
        self.base_root = base_root
        os.chdir(base_root)
        # _cwd: 启动器根目录, 对齐 HeadlessApp._cwd。
        # core/cli/runner.py 的 start_service/stop_service/service_status 直接读 app._cwd
        # (7 处), GUI 缺这个属性时从 WebUI 页调 start_service (同时启 ComfyUI) 会崩。
        self._cwd = base_root
        self.logger = install_logging(log_root=base_root)
        cfg_file = (Path.cwd() / "launcher" / "config.json").resolve()
        self.config_manager = ConfigManager(cfg_file, self.logger)
        self.config = self.config_manager.load_config()
        # 多环境支持：用激活环境的路径解析 python_exec（get_active_paths 会
        # 优先读 environments[active_env_id]，未迁移时回退老 config["paths"]）。
        active_paths = self.get_active_paths()
        comfy_base = Path(
            active_paths.get("comfyui_root") or "."
        ).resolve()
        comfy_path = (comfy_base / "ComfyUI").resolve()
        py_exec = PATHS.resolve_python_exec(
            comfy_path,
            active_paths.get(
                "python_path", "python_embeded/python.exe"
            ),
        )
        self.python_exec = str(py_exec)
        # 注意：多环境下不回写 config["paths"]["python_path"]（会污染其他环境）。
        # 解析结果只存在 self.python_exec 内存里，build_launch_params 每次现解析。
        self.root = QtRootAdapter()
        # 历史上曾有 "directml" 选项，这里统一回退为 "gpu"
        self.compute_mode = Var("gpu")
        # 空字符串表示“交给 ComfyUI 自己决定显存策略”（不加任何 --*vram 启动项）
        self.vram_mode = Var("")
        self.use_fast_mode = BoolVar(False)
        self.enable_cors = BoolVar(True)
        self.listen_all = BoolVar(True)
        self.custom_port = Var("8188")
        self.disable_all_custom_nodes = BoolVar(False)
        self.disable_api_nodes = BoolVar(False)
        self.disable_dynamic_vram = BoolVar(False)
        self.fast_disk = BoolVar(False)
        self.disable_pinned_memory = BoolVar(False)
        self.use_new_manager = BoolVar(False)
        # ComfyUI 资源系统（Assets）：默认关。启动器一直带 --windows-standalone-build，
        # 那个开关会让 Assets 默认开启（ComfyUI 核心默认是关的），所以这里显式给
        # --disable-assets，勾选才改回 --enable-assets。
        self.enable_assets = BoolVar(False)
        self.extra_launch_args = Var("")
        # 启动页「环境变量」输入框原始文本（K=V, K2=V2），解析见 get_user_env_vars
        self.user_env_vars = Var("")
        self.attention_mode = Var("")
        self.browser_open_mode = Var("default")
        self.custom_browser_path = Var("")
        self.show_console = BoolVar(True)
        # -1 = 不传 --cuda-device（使用全部可见卡）；>=0 = --cuda-device N
        self.gpu_device = Var(-1)
        launch_cfg = (
            self.config.get("launch_options", {})
            if isinstance(self.config, dict)
            else {}
        )
        try:
            cm = launch_cfg.get("default_compute_mode", self.compute_mode.get())
            if cm == "directml":
                cm = "gpu"
            self.compute_mode.set(cm)
            _vram = launch_cfg.get("vram_mode", self.vram_mode.get())
            # ComfyUI #13922 (2026-05-15) 移除了 --normalvram：存量值归一化为 ""（由 ComfyUI 决定），
            # 否则老用户升级后启动会触发 argparse unrecognized argument 错误。
            if _vram == "--normalvram":
                _vram = ""
            self.vram_mode.set(_vram)
            self.custom_port.set(launch_cfg.get("default_port", self.custom_port.get()))
            self.disable_all_custom_nodes.set(
                bool(
                    launch_cfg.get(
                        "disable_all_custom_nodes", self.disable_all_custom_nodes.get()
                    )
                )
            )
            self.use_fast_mode.set(
                bool(launch_cfg.get("enable_fast_mode", self.use_fast_mode.get()))
            )
            self.disable_api_nodes.set(
                bool(launch_cfg.get("disable_api_nodes", self.disable_api_nodes.get()))
            )
            self.disable_dynamic_vram.set(
                bool(launch_cfg.get("disable_dynamic_vram", self.disable_dynamic_vram.get()))
            )
            self.fast_disk.set(
                bool(launch_cfg.get("fast_disk", self.fast_disk.get()))
            )
            self.disable_pinned_memory.set(
                bool(launch_cfg.get("disable_pinned_memory", self.disable_pinned_memory.get()))
            )
            self.use_new_manager.set(
                bool(launch_cfg.get("use_new_manager", self.use_new_manager.get()))
            )
            self.enable_assets.set(
                bool(launch_cfg.get("enable_assets", self.enable_assets.get()))
            )
            self.enable_cors.set(
                bool(launch_cfg.get("enable_cors", self.enable_cors.get()))
            )
            self.listen_all.set(
                bool(launch_cfg.get("listen_all", self.listen_all.get()))
            )
            self.extra_launch_args.set(
                launch_cfg.get("extra_args", self.extra_launch_args.get())
            )
            self.user_env_vars.set(
                launch_cfg.get("env_vars", self.user_env_vars.get())
            )
            self.attention_mode.set(
                launch_cfg.get("attention_mode", self.attention_mode.get())
            )
            self.browser_open_mode.set(
                launch_cfg.get("browser_open_mode", self.browser_open_mode.get())
            )
            self.custom_browser_path.set(
                launch_cfg.get("custom_browser_path", self.custom_browser_path.get())
            )
            _sc_val = launch_cfg.get("show_console", True)
            self.show_console.set(
                _sc_val
            )
            try:
                self.gpu_device.set(int(launch_cfg.get("gpu_device", -1)))
                try:
                    if hasattr(self, "logger"):
                        self.logger.info("gpu: 加载配置 gpu_device=%s", self.gpu_device.get())
                except Exception:
                    pass
            except Exception:
                self.gpu_device.set(-1)
                try:
                    if hasattr(self, "logger"):
                        self.logger.warning("gpu: 加载配置 gpu_device 失败, 回落 -1")
                except Exception:
                    pass
        except Exception:
            pass
        self.state = AppState(
            compute_mode=self.compute_mode.get(),
            vram_mode=self.vram_mode.get(),
            python_path=Path(self.python_exec),
            comfyui_path=comfy_path,
            enable_fast_mode=self.use_fast_mode.get(),
            disable_all_custom_nodes=self.disable_all_custom_nodes.get(),
            extra_args=self.extra_launch_args.get(),
            attention_mode=self.attention_mode.get(),
            listen_all=self.listen_all.get(),
            default_port=self.custom_port.get(),
            gpu_device=self.gpu_device.get(),
        )
        proxy_cfg = (
            self.config.get("proxy_settings", {})
            if isinstance(self.config, dict)
            else {}
        )
        self.pypi_proxy_mode = Var(proxy_cfg.get("pypi_proxy_mode", "aliyun"))
        self.pypi_proxy_url = Var(
            proxy_cfg.get("pypi_proxy_url", "https://mirrors.aliyun.com/pypi/simple/")
        )

        def _pypi_mode_ui_text(mode: str):
            if mode == "aliyun":
                return "阿里云"
            if mode == "tsinghua":
                return "清华"
            if mode == "huaweicloud":
                return "华为云"
            if mode == "custom":
                return "自定义"
            return "不使用"

        self.pypi_proxy_mode_ui = Var(_pypi_mode_ui_text(self.pypi_proxy_mode.get()))
        self.hf_mirror_url = Var(
            proxy_cfg.get("hf_mirror_url", "https://hf-mirror.com")
        )
        self.selected_hf_mirror = Var(proxy_cfg.get("hf_mirror_mode", "hf-mirror"))
        self.comfyui_version = Var(tr("common.loading"))
        self.comfyui_commit = Var(tr("common.loading"))
        self.frontend_version = Var(tr("common.loading"))
        self.template_version = Var(tr("common.loading"))
        self.python_version = Var(tr("common.loading"))
        self.torch_version = Var(tr("common.loading"))
        self.gpu_driver_status = Var(tr("common.checking"))
        self.git_status = Var(tr("common.checking"))
        self.update_core_var = BoolVar(True)
        self.update_frontend_var = BoolVar(True)
        self.update_template_var = BoolVar(True)
        self.git_path = None
        vp = (
            self.config.get("version_preferences", {})
            if isinstance(self.config, dict)
            else {}
        )
        try:
            self.stable_only_var = BoolVar(bool(vp.get("stable_only", True)))
        except Exception:
            self.stable_only_var = BoolVar(True)
        try:
            self.auto_update_deps_var = BoolVar(bool(vp.get("auto_update_deps", True)))
        except Exception:
            self.auto_update_deps_var = BoolVar(True)
        try:
            self.update_timeout_var = Var(int(vp.get("update_timeout", 120)))
        except Exception:
            self.update_timeout_var = Var(120)

        class _VMStub:
            def __init__(self, app_):
                self.app = app_
                self.proxy_mode_var = Var(
                    (proxy_cfg.get("git_proxy_mode", "none") or "none")
                )
                ui = (
                    "不使用"
                    if self.proxy_mode_var.get() == "none"
                    else (
                        "gh-proxy"
                        if self.proxy_mode_var.get() == "gh-proxy"
                        else "自定义"
                    )
                )
                self.proxy_mode_ui_var = Var(ui)
                self.proxy_url_var = Var(proxy_cfg.get("git_proxy_url", ""))

            def get_remote_url(self):
                try:
                    # 多环境支持：读激活环境的 comfyui_root
                    _ap = self.app.get_active_paths() if hasattr(self.app, "get_active_paths") \
                        else self.app.config.get("paths", {})
                    base = Path(
                        _ap.get("comfyui_root") or "."
                    ).resolve()
                    root = (base / "ComfyUI").resolve()
                except Exception:
                    root = Path.cwd()
                r = COMMON.run_hidden(
                    [self.app.git_path or "git", "remote", "get-url", "origin"],
                    capture_output=True,
                    text=True,
                    timeout=6,
                    cwd=str(root),
                )
                return r.stdout.strip() if r.returncode == 0 else ""

            def save_proxy_settings(self):
                try:
                    self.app.services.config.set(
                        "proxy_settings.git_proxy_mode", self.proxy_mode_var.get()
                    )
                    self.app.services.config.set(
                        "proxy_settings.git_proxy_url", self.proxy_url_var.get()
                    )
                    self.app.services.config.save(None)
                except Exception:
                    pass

        self.version_manager = _VMStub(self)
        self.big_btn = BigBtnProxy()
        self.process_manager = ProcessManager(self)
        process_events.register_callback(self)
        self.services = ServiceContainer.from_app(self)
        # Adopt any legacy extra_model_paths.yaml produced by older launcher builds.
        try:
            self.services.model_path.migrate_legacy_yaml()
        except Exception:
            pass
        self._setup_ui()

    def _maybe_prompt_model_path_drift(self):
        """Ask whether to re-apply extra_model_paths.yaml when it drifted.

        The yaml is the file ComfyUI actually reads, while 「模型」页 edits
        config. Anything that rewrites the yaml behind our back (整合包更新 /
        手动编辑) makes ComfyUI load fewer model paths than configured, with
        no error anywhere — so we surface it and let the user decide. Both
        answers are fingerprinted, so this stays quiet until the library set
        changes again.
        """
        try:
            mp = getattr(getattr(self, "services", None), "model_path", None)
            if not mp or not hasattr(mp, "should_prompt_for_drift"):
                return
            if not mp.should_prompt_for_drift():
                return

            report = mp.detect_drift() or {}
            lines = []
            for lib in report.get("missing", []):
                lines.append(tr("qt_app.configured_but_missing", value1=lib.get('name') or lib.get('id'), value3=lib.get('base_path')))
            for lib, old_path in report.get("mismatch", []):
                lines.append(
                    tr("qt_app.path_changed_current_expected", value1=lib.get('name') or lib.get('id'), old_path=old_path, value5=lib.get('base_path'))
                )
            for key, base_path in report.get("orphan", []):
                lines.append(tr("qt_app.libraries_still_in_yaml_after_removal", base_path=base_path))

            content = (
                tr("qt_app.comfyui_s_extra_model_paths_yaml")
                + "\n".join(lines)
                + tr("qt_app.reapply_the_settings_now_restart_comfyui")
            )
            if getattr(self, "logger", None):
                self.logger.info(
                    "外置模型库配置漂移: missing=%d mismatch=%d orphan=%d",
                    len(report.get("missing", [])),
                    len(report.get("mismatch", [])),
                    len(report.get("orphan", [])),
                )

            from ui_qt.widgets.dialog_helper import DialogHelper
            apply_now = DialogHelper.show_confirmation(
                self, tr("qt_app.external_model_paths_changed"), content,
                yes_text=tr("qt_app.apply_now"), no_text=tr("qt_app.not_now"),
            )
            if apply_now:
                if mp.apply_libraries():
                    mp.clear_drift_notice()
                    if getattr(self, "logger", None):
                        self.logger.info("已按用户选择重新应用 extra_model_paths.yaml")
                else:
                    # 写失败（只读介质 / 文件被占用）——不记指纹，下次启动继续问。
                    if getattr(self, "logger", None):
                        self.logger.warning("重新应用 extra_model_paths.yaml 失败")
                    try:
                        from ui_qt.widgets.dialog_helper import DialogHelper
                        DialogHelper.show_error(
                            self, tr("qt_app.could_not_apply_changes"),
                            tr("qt_app.could_not_write_extra_model_paths"),
                        )
                    except Exception:
                        pass
            else:
                # Declining is a deliberate choice — remember it so we don't
                # nag on every launch, until the library set changes.
                mp.mark_drift_acknowledged(applied=False)
                if getattr(self, "logger", None):
                    self.logger.info("用户选择暂不应用外置模型库配置漂移")
        except Exception:
            pass

    def ui_post(self, fn):
        """将函数投递到 UI 线程执行（线程安全）"""
        try:
            if not hasattr(self, "_invoker") or self._invoker is None:
                self._invoker = UiInvoker(self)
            self._invoker._qt_invoke_signal.emit(fn)
        except Exception:
            try:
                self.root.after(0, fn)
            except Exception:
                pass

    @QtCore.pyqtSlot(str)
    def _on_python_version(self, v):
        try:
            if getattr(self, "logger", None):
                self.logger.info("UI: 接收 Python 版本=%s", v)
        except Exception:
            pass
        self.python_version.set(v)

    @QtCore.pyqtSlot(str)
    def _on_torch_version(self, v):
        self.torch_version.set(v)

    @QtCore.pyqtSlot(str)
    def _on_gpu_driver_status(self, v):
        self.gpu_driver_status.set(v)

    @QtCore.pyqtSlot(str)
    def _on_frontend_version(self, v):
        self.frontend_version.set(v)

    @QtCore.pyqtSlot(str)
    def _on_template_version(self, v):
        self.template_version.set(v)

    @QtCore.pyqtSlot(str)
    def _on_core_version(self, v):
        self.comfyui_version.set(v)

    @QtCore.pyqtSlot(str)
    def _on_git_status(self, v):
        self.git_status.set(v)

    def on_starting(self) -> None:
        pass

    def on_started(self, data=None) -> None:
        pass

    def on_start_failed(self, error=None) -> None:
        pass

    def on_stopping(self) -> None:
        pass

    def on_stopped(self) -> None:
        pass

    def on_error(self, error=None) -> None:
        pass

    def on_port_conflict(self, port=None, pids=None) -> None:
        pass

    def _setup_ui(self):
        self.setWindowTitle(tr("app.title"))

        # DPI 缩放：在构建任何控件之前就算好 scale，并提供 _setup_ui 内可用的
        # _sp/_st helper（与稍后创建的 ThemeManager 共享同一个 self._scale）。
        # 这样 _setup_ui 里的 setFixedHeight/setMinimumHeight 等也能走 token。
        # 同时定义局部 _sp/_st 别名，供本方法体内（含内联 f-string）裸调用。
        self._scale = self._compute_current_scale()
        _scale = self._scale  # 仅供本方法体内裸 _sp/_st 调用快路径使用
        # self._sp / self._st 必须**读 self._scale（live）**，不能闭包捕获上面的
        # 局部 _scale —— 否则屏幕切换后 _apply_screen_change 更新 self._scale，
        # 这俩 helper 仍返回构造时的旧值（review 标的回归隐患）。
        self._sp = lambda base: max(1, int(round(base * self._scale)))  # scaled px
        self._st = lambda base: max(6, int(round(base * self._scale)))  # scaled pt
        _sp = self._sp  # 局部别名（_setup_ui 体内裸调用用）
        _st = self._st

        # Theme setup
        theme_value = (
            self.config.get("ui_settings", {}).get("theme") or "dark"
        ).lower()
        if theme_value not in ("dark", "light"):
            theme_value = "dark"

        # Sidebar collapse setup
        self._sidebar_collapsed = self.config.get("ui_settings", {}).get(
            "sidebar_collapsed", False
        )
        self._sidebar_expanded_width = 240
        self._sidebar_collapsed_width = 60

        def _apply_theme(theme: str):
            dark = theme == "dark"
            # Use ThemeManager to update theme and notify listeners BEFORE manual style updates
            c = None
            if hasattr(self, "theme_manager") and self.theme_manager:
                try:
                    self.theme_manager.set_theme(dark)
                except Exception:
                    pass
                c = self.theme_manager.colors
            # DPI 缩放感知的字号/像素 helper（theme_manager 未就绪时退化为 1.0 缩放）。
            _styles = getattr(self, "theme_manager", None)
            _styles = _styles.styles if _styles else None
            _pt = _styles._pt if _styles else (lambda base: base)
            _px = _styles._px if _styles else (lambda base: base)
            if c is not None:
                palette = {
                    "root_bg": c.get("root_bg"),
                    "sidebar_grad_top": c.get("sidebar_grad_top"),
                    "sidebar_grad_bottom": c.get("sidebar_grad_bottom"),
                    "sidebar_border": c.get("sidebar_border"),
                    "content_bg": c.get("content_bg"),
                    "content_border": c.get("content_border"),
                    "label": c.get("label"),
                    "group_bg": c.get("group_bg"),
                    "group_border": c.get("group_border"),
                    "input_bg": c.get("input_bg"),
                    "input_border": c.get("input_border"),
                    "button_bg": c.get("btn_secondary_bg"),
                    "button_hover": c.get("btn_ghost_bg"),
                    "text": c.get("text"),
                }
            else:
                palette = {
                    "root_bg": "#111827" if dark else "#F8FAFC",
                    "sidebar_grad_top": "#1F2937" if dark else "#F1F5F9",
                    "sidebar_grad_bottom": "#111827" if dark else "#E2E8F0",
                    "sidebar_border": "rgba(255, 255, 255, 0.05)"
                    if dark
                    else "#E5E7EB",
                    "content_bg": "#1F2937" if dark else "#FFFFFF",
                    "content_border": "rgba(255, 255, 255, 0.1)" if dark else "#E5E7EB",
                    "label": "#E5E7EB" if dark else "#0F172A",
                    "group_bg": "rgba(0, 0, 0, 0.2)" if dark else "#F1F5F9",
                    "group_border": "#374151" if dark else "#E5E7EB",
                    "input_bg": "rgba(0, 0, 0, 0.3)" if dark else "#FFFFFF",
                    "input_border": "#4B5563" if dark else "#94A3B8",
                    "button_bg": "#374151" if dark else "#E2E8F0",
                    "button_hover": "#4B5563" if dark else "#CBD5E1",
                    "text": "#E5E7EB" if dark else "#0F172A",
                }

            scrollbar_qss = (_styles or ThemeStyles(ThemeColors(dark=dark))).scrollbar_style()
            # Global style
            self.setStyleSheet(f"""
                QWidget#TabPage, QFrame#ContentWrapper {{
                    background-color: transparent;
                }}
                QScrollArea, QScrollArea > QWidget, QScrollArea > QWidget {{
                    background-color: transparent;
                    border: none;
                }}
                QTabWidget::pane {{ border: 0; background: transparent; }}
                QStackedWidget {{ background: transparent; }}
                QWidget#MainContent {{
                    background-color: {palette["content_bg"]};
                    border: 1px solid {palette["content_border"]};
                    border-radius: 20px;
                }}
                {scrollbar_qss}
            """)

            if hasattr(self, "_root_widget"):
                self._root_widget.setStyleSheet(
                    f"QWidget {{ background: {palette['root_bg']}; }}"
                )
            if hasattr(self, "_sidebar_widget"):
                try:
                    if hasattr(self, "theme_manager") and self.theme_manager:
                        self._sidebar_widget.setStyleSheet(
                            self.theme_manager.styles.sidebar_style()
                        )
                    else:
                        self._sidebar_widget.setStyleSheet(f"""
                            QWidget#SideBar {{
                                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {palette["sidebar_grad_top"]}, stop:1 {palette["sidebar_grad_bottom"]});
                                border: 1px solid {palette["sidebar_border"]};
                                border-radius: 20px;
                            }}
                        """)
                except Exception:
                    pass
            if hasattr(self, "_content_widget"):
                if dark:
                    self._content_widget.setStyleSheet(f"""
                        QWidget#MainContent {{
                            background-color: {palette["content_bg"]};
                            border-radius: 20px;
                        }}
                        QLabel {{
                            color: {palette["label"]};
                            background: transparent;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QGroupBox {{
                            background-color: {palette["group_bg"]};
                            border: 1px solid {palette["group_border"]};
                            border-radius: 10px;
                            margin-top: 10px;
                            padding: 10px;
                            font: bold {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QGroupBox::title {{
                            subcontrol-origin: margin;
                            subcontrol-position: top left;
                            padding: 0 4px;
                            color: {palette["label"]};
                            background: transparent;
                            font: bold {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QPushButton {{
                            background: {palette["button_bg"]};
                            color: {palette["text"]};
                            border: 1px solid {palette["input_border"]};
                            border-radius: 8px;
                            padding: 5px 10px;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QPushButton:hover {{
                            background: {palette["button_hover"]};
                            color: {palette["text"]};
                        }}
                        QLineEdit {{
                            background-color: {palette["input_bg"]};
                            color: {palette["text"]};
                            border: 1px solid {palette["input_border"]};
                            border-radius: 6px;
                            padding: 5px 10px;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                            selection-background-color: {c.get("accent", "#6366F1") if c else "#6366F1"};
                        }}
                        QLineEdit:hover, QComboBox:hover {{
                            background-color: rgba(255, 255, 255, 0.05);
                            border: 1px solid #6B7280;
                        }}
                        QLineEdit:focus, QComboBox:focus {{
                            background-color: {palette["input_bg"]};
                            border: 2px solid {c.get("accent", "#6366F1") if c else "#6366F1"};
                            padding: 4px 9px;
                        }}
                        QComboBox {{
                            background-color: {palette["input_bg"]};
                            color: {palette["text"]};
                            border: 1px solid {palette["input_border"]};
                            border-radius: 6px;
                            padding: 5px 10px;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QComboBox QAbstractItemView {{
                            background-color: {palette["content_bg"]};
                            selection-background-color: {c.get("accent", "#6366F1") if c else "#6366F1"};
                            selection-color: #FFFFFF;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                            border: 1px solid {palette["group_border"]};
                            outline: none;
                        }}
                        QRadioButton, QCheckBox {{
                            color: {palette["label"]};
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                            spacing: 6px;
                        }}
                        QCheckBox::indicator, QRadioButton::indicator {{
                            width: 20px;
                            height: 20px;
                            border: 2px solid #6B7280;
                            border-radius: 4px;
                            background: transparent;
                        }}
                        QRadioButton::indicator {{ border-radius: 9px; }}
                        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
                            background-color: {c.get("accent", "#6366F1") if c else "#6366F1"};
                            border-color: {c.get("accent", "#6366F1") if c else "#6366F1"};
                        }}
                        QCheckBox::indicator:checked {{
                            image: url("{CHECK_MARK_SVG}");
                        }}
                    """)
                else:
                    self._content_widget.setStyleSheet(f"""
                        QWidget#MainContent {{
                            background-color: {palette["content_bg"]};
                            border-radius: 20px;
                        }}
                        QLabel {{
                            color: {palette["label"]};
                            background: transparent;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QGroupBox {{
                            background-color: {palette["group_bg"]};
                            border: 1px solid {palette["group_border"]};
                            border-radius: 10px;
                            margin-top: 10px;
                            padding: 10px;
                            font: bold {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QGroupBox::title {{
                            subcontrol-origin: margin;
                            subcontrol-position: top left;
                            padding: 0 4px;
                            color: {palette["label"]};
                            background: transparent;
                            font: bold {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QPushButton {{
                            background: {palette["button_bg"]};
                            color: {palette["text"]};
                            border: 1px solid {palette["input_border"]};
                            border-radius: 8px;
                            padding: 5px 10px;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QPushButton:hover {{
                            background: {palette["button_hover"]};
                            color: {palette["text"]};
                        }}
                        QLineEdit {{
                            background-color: {palette["input_bg"]};
                            color: {palette["text"]};
                            border: 1px solid {palette["input_border"]};
                            border-radius: 6px;
                            padding: 5px 10px;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QComboBox {{
                            background-color: {palette["input_bg"]};
                            color: {palette["text"]};
                            border: 1px solid {palette["input_border"]};
                            border-radius: 6px;
                            padding: 5px 10px;
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                        }}
                        QRadioButton, QCheckBox {{
                            color: {palette["text"]};
                            font: {_pt(10)}pt "Microsoft YaHei UI";
                            spacing: 6px;
                        }}
                        QCheckBox::indicator, QRadioButton::indicator {{
                            width: 20px;
                            height: 20px;
                            border: 2px solid {palette["input_border"]};
                            border-radius: 4px;
                            background: transparent;
                        }}
                        QRadioButton::indicator {{ border-radius: 9px; }}
                        QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
                            background-color: {c.get("accent", "#6366F1") if c else "#6366F1"};
                            border-color: {c.get("accent", "#6366F1") if c else "#6366F1"};
                        }}
                        QCheckBox::indicator:checked {{
                            image: url("{CHECK_MARK_SVG}");
                        }}
                    """)

            # Update nav button style
            if hasattr(self, "_nav_buttons"):
                # nav_style 是 .format() 模板（非 f-string），缩放字号需预算后作为 kwarg 传入。
                nav_font_pt = _pt(11)
                # 选中态：半透明紫底 + 紫字 + 左侧 4px 紫色指示条（替代原白底黑字，呼应品牌紫）。
                # border-left 在 1px border 之后再设，覆盖左边为 4px 粗指示条。
                nav_style = """QPushButton {{
                        color: {text_muted};
                        background-color: transparent;
                        border: 1px solid transparent;
                        border-radius: 12px;
                        padding: 0px 15px;
                        text-align: left;
                        font: {nav_font_pt}pt "Microsoft YaHei UI";
                        margin: 0px 0px;
                    }}
                    QPushButton:hover {{
                        background-color: {hover_bg};
                        color: {hover_text};
                    }}
                    QPushButton:checked {{
                        background-color: {checked_bg};
                        color: {checked_text};
                        border: 1px solid {checked_border};
                        border-left: 4px solid {checked_accent};
                        padding-left: 12px;
                        font-weight: bold;
                    }}
                    QPushButton[navCollapsed="true"] {{
                        padding: 0px;
                        text-align: center;
                    }}"""
                if c is not None:
                    if dark:
                        qss = nav_style.format(
                            text_muted=c.get("sidebar_text_muted"),
                            hover_bg=c.get("btn_ghost_bg"),
                            hover_text=c.get("text"),
                            checked_bg="rgba(127, 86, 217, 0.15)",
                            checked_text=c.get("btn_primary_hover"),
                            checked_border="rgba(127, 86, 217, 0.3)",
                            checked_accent=c.get("btn_primary_bg"),
                            nav_font_pt=nav_font_pt,
                        )
                    else:
                        qss = nav_style.format(
                            text_muted=c.get("sidebar_text"),
                            hover_bg="rgba(127, 86, 217, 0.10)",
                            hover_text=c.get("text"),
                            checked_bg="rgba(127, 86, 217, 0.12)",
                            checked_text=c.get("btn_primary_pressed"),
                            checked_border="rgba(127, 86, 217, 0.3)",
                            checked_accent=c.get("btn_primary_bg"),
                            nav_font_pt=nav_font_pt,
                        )
                else:
                    if dark:
                        qss = nav_style.format(
                            text_muted="#999999",
                            hover_bg="rgba(255, 255, 255, 0.1)",
                            hover_text="#FFFFFF",
                            checked_bg="rgba(127, 86, 217, 0.15)",
                            checked_text="#9E77ED",
                            checked_border="rgba(127, 86, 217, 0.3)",
                            checked_accent="#7F56D9",
                            nav_font_pt=nav_font_pt,
                        )
                    else:
                        qss = nav_style.format(
                            text_muted="#1F2937",
                            hover_bg="rgba(127, 86, 217, 0.10)",
                            hover_text="#0F172A",
                            checked_bg="rgba(127, 86, 217, 0.12)",
                            checked_text="#53389E",
                            checked_border="rgba(127, 86, 217, 0.3)",
                            checked_accent="#7F56D9",
                            nav_font_pt=nav_font_pt,
                        )
                for b in self._nav_buttons:
                    b.setStyleSheet(qss)
                    b.setMinimumHeight(_px(38))
                    accent = b.property("nav_accent")
                    set_line_icon(b, b.property('nav_icon'), self.theme_manager.styles, size=18,
                                  color=icon_accent(accent, dark), selected=icon_accent(accent, dark, selected=True))
                divider_color = "rgba(255, 255, 255, 0.06)" if dark else "rgba(15, 23, 42, 0.10)"
                for divider in self._nav_dividers:
                    divider.parentWidget().layout().setContentsMargins(_px(12), _px(6), _px(12), _px(6))
                    divider.setStyleSheet(f"background: {divider_color}; border: none;")
                for button in [*self._theme_buttons, self._language_button]:
                    icon = button.property('nav_icon')
                    accent = "violet" if icon == "moon" else "amber"
                    set_line_icon(button, icon, self.theme_manager.styles, size=15, color=icon_accent(accent, dark))

            if hasattr(self, "_about_tabs"):
                self._style_about_tabs()

            # Update collapse button style based on theme
            if hasattr(self, "_collapse_btn"):
                if hasattr(self, "theme_manager") and self.theme_manager:
                    collapse_style = self.theme_manager.styles.collapse_button_style()
                    self._collapse_btn.setStyleSheet(collapse_style)
                else:
                    if dark:
                        self._collapse_btn.setStyleSheet("""
                            QPushButton#CollapseButton {
                                background: rgba(255, 255, 255, 0.1);
                                border: 1px solid rgba(255, 255, 255, 0.2);
                                color: #E5E7EB;
                                border-radius: 8px;
                                font: {_pt(10)}pt "Microsoft YaHei UI";
                            }
                            QPushButton#CollapseButton:hover {
                                background: rgba(255, 255, 255, 0.2);
                                color: #FFFFFF;
                            }
                        """)
                    else:
                        self._collapse_btn.setStyleSheet("""
                            QPushButton#CollapseButton {
                                background: rgba(0, 0, 0, 0.05);
                                border: 1px solid rgba(0, 0, 0, 0.1);
                                color: #1F2937;
                                border-radius: 8px;
                                font-size: {_pt(12)}pt;
                            }
                            QPushButton#CollapseButton:hover {
                                background: rgba(0, 0, 0, 0.1);
                                color: #0F172A;
                            }
                        """)

            # Update expand button style based on theme
            if hasattr(self, "_expand_btn"):
                if hasattr(self, "theme_manager") and self.theme_manager:
                    expand_style = self.theme_manager.styles.expand_button_style()
                    self._expand_btn.setStyleSheet(expand_style)
                else:
                    if dark:
                        self._expand_btn.setStyleSheet("""
                            QPushButton#ExpandButton {
                                background: rgba(255, 255, 255, 0.1);
                                border: 1px solid rgba(255, 255, 255, 0.2);
                                color: #E5E7EB;
                                border-radius: 8px;
                                font-size: {_pt(12)}pt;
                            }
                            QPushButton#ExpandButton:hover {
                                background: rgba(255, 255, 255, 0.2);
                                color: #FFFFFF;
                            }
                        """)
                    else:
                        self._expand_btn.setStyleSheet("""
                            QPushButton#ExpandButton {
                                background: rgba(0, 0, 0, 0.05);
                                border: 1px solid rgba(0, 0, 0, 0.1);
                                color: #1F2937;
                                border-radius: 8px;
                                font-size: {_pt(12)}pt;
                            }
                            QPushButton#ExpandButton:hover {
                                background: rgba(0, 0, 0, 0.1);
                                color: #0F172A;
                            }
                        """)

            # Update theme buttons style based on ThemeStyles
            if hasattr(self, "_theme_buttons"):
                try:
                    if hasattr(self, "theme_manager") and self.theme_manager:
                        qss = self.theme_manager.styles.theme_button_style()
                    else:
                        qss = ThemeStyles(ThemeColors(dark=dark)).theme_button_style()
                    for btn in [*self._theme_buttons, self._language_button]:
                        btn.setStyleSheet(qss)
                except Exception:
                    pass

            # Update header labels colors (title and author)
            if hasattr(self, "_header_labels"):
                # First label is title, second is author
                if len(self._header_labels) >= 2:
                    if c is not None:
                        # Use theme colors
                        title_color = c.get("text")
                        author_color = c.get("label_muted")
                        self._header_labels[0].setStyleSheet(
                            f'font: bold {_pt(18)}pt "Microsoft YaHei"; color: {title_color}; background: transparent;'
                        )
                        self._header_labels[1].setStyleSheet(
                            f'color: {author_color}; font: {_pt(9)}pt "Microsoft YaHei"; background: transparent;'
                        )
                    else:
                        if dark:
                            # Dark theme: white title and gray author
                            self._header_labels[0].setStyleSheet(
                                f'font: bold {_pt(18)}pt "Microsoft YaHei"; color: #FFFFFF; background: transparent;'
                            )
                            self._header_labels[1].setStyleSheet(
                                f'color: #9CA3AF; font: {_pt(9)}pt "Microsoft YaHei"; background: transparent;'
                            )
                        else:
                            # Light theme: dark title and author
                            self._header_labels[0].setStyleSheet(
                                f'font: bold {_pt(18)}pt "Microsoft YaHei"; color: #1F2937; background: transparent;'
                            )
                            self._header_labels[1].setStyleSheet(
                                f'color: #4B5563; font: {_pt(9)}pt "Microsoft YaHei"; background: transparent;'
                            )

            # Update version label colors (value labels are even indices, title labels are odd indices)
            if hasattr(self, "_version_label_refs"):
                if c is not None:
                    title_color = c.get("label_dim")
                    value_color = c.get("text")
                else:
                    title_color = "#9CA3AF" if dark else "#475569"
                    value_color = "#E5E7EB" if dark else "#0F172A"
                for i, label in enumerate(self._version_label_refs):
                    # Even indices (0, 2, 4, ...) are value labels
                    # Odd indices (1, 3, 5, ...) are title labels
                    if i % 2 == 0:
                        label.setStyleSheet(
                            f'font: bold {_pt(10)}pt "Segoe UI", "Microsoft YaHei UI"; color: {value_color}; background: transparent;'
                        )
                    else:
                        label.setStyleSheet(
                            f'color: {title_color}; font: bold {_pt(9)}pt "Microsoft YaHei UI"; background: transparent;'
                        )

            # Update version management page labels (当前分支, 当前提交)
            if hasattr(self, "lbl_ver_branch") and hasattr(self, "lbl_ver_commit"):
                val_color_pv = (
                    c.get("text")
                    if c is not None
                    else ("#E5E7EB" if dark else "#0F172A")
                )
                self.lbl_ver_branch.setStyleSheet(
                    f"color: {val_color_pv}; font: bold {_pt(10)}pt 'Microsoft YaHei UI';"
                )
                self.lbl_ver_commit.setStyleSheet(
                    f"color: {val_color_pv}; font: bold {_pt(10)}pt 'Microsoft YaHei UI';"
                )

            # Update version settings panel labels (当前分支, 当前提交, GitHub代理, 升级策略)
            if hasattr(self, "_version_settings_labels"):
                # 使用更醒目的颜色，不是 muted
                if c is not None:
                    label_color_pv = c.get("label")
                else:
                    label_color_pv = "#D1D5DB" if dark else "#374151"
                for label in self._version_settings_labels:
                    label.setStyleSheet(
                        f"color: {label_color_pv}; font: {_pt(10)}pt 'Microsoft YaHei UI';"
                    )

            # Update page title colors
            if hasattr(self, "_page_title_refs"):
                title_color = (
                    self.theme_manager.colors.get("text")
                    if hasattr(self, "theme_manager") and self.theme_manager
                    else "#1F2937"
                )
                for label in self._page_title_refs:
                    # 只替换 color 属性，保留其他样式
                    import re

                    current_sheet = label.styleSheet()
                    new_sheet = re.sub(
                        r"color:\s*#[0-9A-Fa-f]{6}\s*;",
                        f"color: {title_color};",
                        current_sheet,
                    )
                    label.setStyleSheet(new_sheet)
                    new_sheet = new_sheet.replace(
                        "color: #1F2937;", f"color: {title_color};"
                    )
                    label.setStyleSheet(new_sheet)

            # Update label colors (t1, t2 labels in About Me page)
            if hasattr(self, "_styled_widgets"):
                if c is not None:
                    name_color = c.get("text")
                    quote_color = c.get("label_muted")
                    badge_bg = c.get("badge_bg")
                    badge_color = c.get("badge_text")
                else:
                    name_color = "#FFFFFF" if dark else "#1F2937"
                    quote_color = "#9CA3AF" if dark else "#475569"
                    badge_bg = "rgba(255,255,255,0.1)" if dark else "rgba(0,0,0,0.05)"
                    badge_color = "#A5B4FC" if dark else "#0284C7"
                for widget in self._styled_widgets:
                    style_sheet = widget.styleSheet()
                    if style_sheet:
                        if "color: #FFFFFF;" in style_sheet:
                            widget.setStyleSheet(
                                style_sheet.replace(
                                    "color: #FFFFFF;", f"color: {name_color};"
                                )
                            )
                        elif "color: #9CA3AF;" in style_sheet:
                            widget.setStyleSheet(
                                style_sheet.replace(
                                    "color: #9CA3AF;", f"color: {quote_color};"
                                )
                            )
                    # Handle HTML content labels (lh_desc in About Launcher page)
                    if isinstance(widget, QtWidgets.QLabel) and widget.text():
                        html_content = widget.text()
                        if "color: #FFFFFF" in html_content:
                            widget.setText(
                                html_content.replace(
                                    "color: #FFFFFF", f"color: {name_color}"
                                )
                            )
                        if "color: #9CA3AF" in html_content:
                            widget.setText(
                                html_content.replace(
                                    "color: #9CA3AF", f"color: {quote_color}"
                                )
                            )
                        if "background-color: rgba(255,255,255,0.1)" in html_content:
                            widget.setText(
                                html_content.replace(
                                    "background-color: rgba(255,255,255,0.1)",
                                    f"background-color: {badge_bg}",
                                )
                            )
                        if "color: #A5B4FC" in html_content:
                            widget.setText(
                                html_content.replace(
                                    "color: #A5B4FC", f"color: {badge_color}"
                                )
                            )

            # Update table styles (history_table, model_mappings_table, etc.)
            if hasattr(self, "_styled_widgets"):
                # Table colors
                if c is not None:
                    bg_color = c.get("table_bg")
                    alt_bg_color = c.get("table_alt_bg")
                    text_color = c.get("table_text")
                    grid_color = c.get("table_border")
                    header_bg = c.get("table_header_bg")
                    header_border = c.get("table_header_border")
                    scroll_bg = c.get("scroll_handle")

                    # Card colors (ProfileCard, HeroCard, etc.)
                    card_bg = c.get("card_bg")
                    card_border = c.get("card_border")

                    # Link button colors
                    link_bg = c.get("link_bg")
                    link_border = c.get("link_border")
                    link_text = c.get("link_text")
                    link_hover_text = "#FFFFFF"
                    link_hover_border = c.get("link_hover_border")
                else:
                    bg_color = "#1F2937" if dark else "#FFFFFF"
                    alt_bg_color = "#27303f" if dark else "#F1F5F9"
                    text_color = "#E5E7EB" if dark else "#0F172A"
                    grid_color = "#374151" if dark else "#E5E7EB"
                    header_bg = "rgba(0,0,0,0.3)" if dark else "rgba(0,0,0,0.05)"
                    header_border = "#6B7280" if dark else "#94A3B8"
                    scroll_bg = "#4B5563" if dark else "#D1D5DB"

                    # Card colors (ProfileCard, HeroCard, etc.)
                    card_bg = "#1F2937" if dark else "#FFFFFF"
                    card_border = "#374151" if dark else "#E5E7EB"

                    # Link button colors
                    link_bg = (
                        "rgba(255, 255, 255, 0.05)" if dark else "rgba(0, 0, 0, 0.03)"
                    )
                    link_border = (
                        "rgba(255, 255, 255, 0.1)" if dark else "rgba(0, 0, 0, 0.1)"
                    )
                    link_text = "#A5B4FC" if dark else "#0284C7"
                    link_hover_text = "#FFFFFF"
                    link_hover_border = "#6366F1"

                for widget in self._styled_widgets:
                    style_sheet = widget.styleSheet()
                    # Handle table widget styles
                    if "background-color: #1F2937;" in style_sheet:
                        widget.setStyleSheet(
                            style_sheet.replace(
                                "background-color: #1F2937;",
                                f"background-color: {bg_color};",
                            )
                            .replace(
                                "alternate-background-color: #27303f;",
                                f"alternate-background-color: {alt_bg_color};",
                            )
                            .replace("color: #E5E7EB;", f"color: {text_color};")
                            .replace(
                                "gridline-color: #374151;",
                                f"gridline-color: {grid_color};",
                            )
                            .replace(
                                "background-color: rgba(0,0,0,0.3);",
                                f"background-color: {header_bg};",
                            )
                            .replace(
                                "background-color: rgba(0,0,0,0.05);",
                                f"background-color: {header_bg};",
                            )
                            .replace(
                                "border-bottom: 2px solid #6B7280;",
                                f"border-bottom: 2px solid {header_border};",
                            )
                            .replace(
                                "background: #4B5563;", f"background: {scroll_bg};"
                            )
                            .replace(
                                "background: #6B7280;", f"background: {header_border};"
                            )
                        )
                    # Handle card styles (ProfileCard, HeroCard)
                    elif "background-color: #1F2937;" in style_sheet:
                        widget.setStyleSheet(
                            style_sheet.replace(
                                "background-color: #1F2937;",
                                f"background-color: {card_bg};",
                            ).replace(
                                "border: 1px solid #374151;",
                                f"border: 1px solid {card_border};",
                            )
                        )
                    # Handle link button styles
                    elif "background-color: rgba(255, 255, 255, 0.05);" in style_sheet:
                        widget.setStyleSheet(
                            style_sheet.replace(
                                "background-color: rgba(255, 255, 255, 0.05);",
                                f"background-color: {link_bg};",
                            )
                            .replace(
                                "border: 1px solid rgba(255, 255, 255, 0.1);",
                                f"border: 1px solid {link_border};",
                            )
                            .replace("color: #A5B4FC;", f"color: {link_text};")
                            .replace(
                                "background-color: rgba(255, 255, 255, 0.1);",
                                f"background-color: {link_bg};",
                            )
                            .replace(
                                "border: 1px solid #6366F1;",
                                f"border: 1px solid {link_hover_border};",
                            )
                        )

            # （历史遗留清理）此处原有 _input_style_groups / _secondary_buttons 两个
            # 分支，调用的 _get_common_input_qss / _get_secondary_btn_style 两个函数
            # 在仓库里从不存在、两个属性也从未被赋值——纯死代码且是潜伏 NameError，
            # 2026-10 检查更新卡「检查中」事故复盘时顺带删除。

            # Update new refactored pages
            if hasattr(self, "_new_pages"):
                # Call update_theme on each new page using current ThemeManager styles
                theme_styles = (
                    self.theme_manager.styles
                    if hasattr(self, "theme_manager")
                    else ThemeStyles(ThemeColors(dark=dark))
                )
                for page in self._new_pages.values():
                    if hasattr(page, "update_theme"):
                        page.update_theme(theme_styles)

        self._apply_theme = _apply_theme
        self._theme_value = theme_value

        # 使用主题颜色而不是硬编码颜色
        is_dark = self._theme_value != "light"
        primary_bg = (
            self.theme_manager.colors.get("btn_primary_bg")
            if hasattr(self, "theme_manager") and self.theme_manager
            else "#7F56D9"
        )
        primary_hover = (
            self.theme_manager.colors.get("btn_primary_hover")
            if hasattr(self, "theme_manager") and self.theme_manager
            else "#9E77ED"
        )
        primary_pressed = (
            self.theme_manager.colors.get("btn_primary_pressed")
            if hasattr(self, "theme_manager") and self.theme_manager
            else "#53389E"
        )

        common_btn_style = f"""
        QPushButton {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {primary_bg}, stop:1 {primary_hover});
            color: #FFFFFF;
            border: none;
            border-radius: {self._sp(12)}px;
            font: bold {self._st(10)}pt "Microsoft YaHei UI";
            padding: {self._sp(8)}px {self._sp(16)}px;
        }}
        QPushButton:hover {{
            background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #6941C6, stop:1 {primary_bg});
        }}
        QPushButton:pressed {{
            background: {primary_pressed};
            padding-top: 2px;
            padding-left: 2px;
        }}
        """
        self._common_btn_style = common_btn_style

        try:
            from PyQt5.QtGui import QIcon

            # 优先用高分辨率 rabbit.png（任务栏/Alt-Tab 在 HiDPI 下更清晰），
            # 退回 rabbit.ico；逐个检查存在性，避免 resolve_asset 返回不存在路径被误用
            icon_path = None
            for _icon_name in ("rabbit.png", "rabbit.ico"):
                _candidate = ASSETS.resolve_asset(_icon_name)
                if _candidate and _candidate.exists():
                    icon_path = _candidate
                    break
            if icon_path and icon_path.exists():
                ic = QIcon(str(icon_path))
                # 同时设置窗口与应用图标，以确保任务栏/Alt-Tab 使用头像
                try:
                    self.qt_app.setWindowIcon(ic)
                except Exception:
                    pass
                try:
                    self.setWindowIcon(ic)
                except Exception:
                    pass
        except Exception:
            pass
        root = QtWidgets.QWidget()
        self.setCentralWidget(root)
        main = QtWidgets.QHBoxLayout(root)
        self._root_widget = root

        # Color constants definition (Moved out of sidebar block)
        c = {
            "SIDEBAR_BG": "#1a1c1e",
            "TEXT": "#1F2937",
            "TEXT_MUTED": "#4B5563",
            "ACCENT": "#6366F1",
            "ACCENT_HOVER": "#5258CF",
            "ACCENT_ACTIVE": "#3F46B8",
            "BG": "#F8FAFC",
            "BORDER": "#E5E7EB",
            "BTN_BG": "#F1F5F9",
            "BTN_HOVER_BG": "#E2E8F0",
            "SIDEBAR_ACTIVE": "#22262C",
            "SIDEBAR_DIVIDER_COLOR": "#E5E7EB",
        }
        try:
            from ui.constants import COLORS as _C

            c.update(_C)
        except Exception:
            pass

        # Main Layout Spacing (for rounded corners visibility)
        try:
            main.setSpacing(0)
            main.setContentsMargins(12, 12, 12, 12)
        except Exception:
            pass

        # Sidebar 内层：实际的侧边内容
        sidebar_inner = QtWidgets.QWidget()
        sidebar_inner.setObjectName("SideBar")
        # Enable styled background for sidebar to support radius and bg color
        sidebar_inner.setAttribute(Qt.WA_StyledBackground, True)

        side_layout = QtWidgets.QVBoxLayout(sidebar_inner)
        side_layout.setContentsMargins(8, 8, 8, 8)
        side_layout.setSpacing(10)

        # Sidebar Header Container
        header_frame = QtWidgets.QFrame()
        header_frame.setObjectName("SidebarHeader")
        header_frame.setStyleSheet("""
            #SidebarHeader {
                background-color: transparent;
                border: none;
            }
        """)

        header_layout = QtWidgets.QVBoxLayout(header_frame)
        header_layout.setContentsMargins(0, 10, 0, 10)
        header_layout.setSpacing(8)

        title = QtWidgets.QLabel(tr("qt_app.comfyui_launcher"))
        title.setAlignment(Qt.AlignCenter)
        title.setStyleSheet(
            f'font: bold {_st(18)}pt "Microsoft YaHei"; color: #FFFFFF; background: transparent;'
        )

        # Add glow effect to title
        try:
            from core.render_guard import is_safe_ui as _is_safe_ui
            if _is_safe_ui():
                raise Exception("safe-UI")
            glow = QtWidgets.QGraphicsDropShadowEffect(self)
            glow.setBlurRadius(15)
            glow.setColor(QtGui.QColor(158, 119, 237, 150))  # Purple glow
            glow.setOffset(0, 0)
            title.setGraphicsEffect(glow)
        except Exception:
            pass

        try:
            from PyQt5.QtGui import QFont

            tf = title.font()
            tf.setLetterSpacing(QFont.PercentageSpacing, 102)
            title.setFont(tf)
        except Exception:
            pass
        header_layout.addWidget(title)

        author = QtWidgets.QLabel("by 黎黎原上咩")
        author.setAlignment(Qt.AlignCenter)
        author.setStyleSheet(
            f'color: #6B7280; font: {_st(9)}pt "Microsoft YaHei"; background: transparent;'
        )
        header_layout.addWidget(author)

        # Store header labels reference for collapse/expand
        self._header_labels = [title, author]

        side_layout.addWidget(header_frame)

        side_layout.addSpacing(8)
        nav = QtWidgets.QVBoxLayout()
        nav.setSpacing(_sp(3))
        side_layout.addLayout(nav)

        groups = (
            (
                ("launch", tr("navigation.launch"), "launch", "violet", tr("qt_app.start_or_stop_comfyui_and_check")),
                ("advanced", tr("navigation.services"), "layers", "violet", tr("qt_app.manage_and_start_additional_services")),
                ("logs", tr("navigation.logs"), "logs", "blue", tr("qt_app.view_the_comfyui_log")),
                ("tasks", tr("navigation.tasks"), "tasks", "blue", tr("qt_app.view_running_and_completed_tasks")),
            ),
            (
                ("plugins", tr("navigation.nodes"), "puzzle", "mint", tr("qt_app.manage_custom_nodes")),
                ("pip", tr("navigation.packages"), "terminal", "mint", tr("qt_app.manage_python_packages_for_the_active")),
                ("version", tr("navigation.versions"), "commit", "mint", tr("qt_app.update_comfyui_or_switch_commits")),
                ("models", tr("navigation.models"), "folder", "amber", tr("qt_app.manage_external_model_folders")),
            ),
            (
                ("settings", tr("navigation.settings"), "settings", "blue", tr("qt_app.configure_the_window_system_tray_and")),
                ("about", tr("navigation.about"), "info", "violet", tr("qt_app.about_the_launcher_comfyui_and_the")),
            ),
        )
        btns = {}
        self._nav_dividers = []
        for index, entries in enumerate(groups):
            if index:
                spacing = QtWidgets.QWidget()
                spacing.setObjectName("NavDividerRow")
                spacing.setStyleSheet("QWidget#NavDividerRow { background: transparent; border: none; }")
                divider_layout = QtWidgets.QVBoxLayout(spacing)
                divider = QtWidgets.QFrame()
                divider.setFixedHeight(1)
                divider_layout.addWidget(divider)
                self._nav_dividers.append(divider)
                nav.addWidget(spacing)
            for key, text, icon, accent, tool_tip in entries:
                button = QtWidgets.QPushButton(text)
                button.setProperty("full_text", text)
                button.setProperty("nav_icon", icon)
                button.setProperty("nav_accent", accent)
                button.setAccessibleName(text.replace("&&", "&"))
                button.setCursor(Qt.PointingHandCursor)
                button.setCheckable(True)
                button.setToolTip(tool_tip)
                btns[key] = button
                nav.addWidget(button)
        self._nav_buttons = list(btns.values())
        self._nav_btn_map = btns

        bottom_container = QtWidgets.QWidget()
        bottom_container.setStyleSheet("background: transparent; border: none;")
        bottom_layout = QtWidgets.QVBoxLayout(bottom_container)
        bottom_layout.setContentsMargins(0, 8, 0, 0)
        bottom_layout.setSpacing(6)

        theme_row = QtWidgets.QWidget()
        theme_row.setStyleSheet("background: transparent; border: none;")
        theme_row_layout = QtWidgets.QHBoxLayout(theme_row)
        theme_row_layout.setContentsMargins(0, 0, 0, 0)
        theme_row_layout.setSpacing(6)

        def _make_theme_btn(icon: str, label: str, value: str):
            btn = QtWidgets.QPushButton(label)
            btn.setProperty("nav_icon", icon)
            btn.setObjectName("ThemeBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(_sp(36))
            btn.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed
            )
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty("theme_value", value)
            btn.setToolTip(tr("qt_app.switch_to_theme", label=label))
            return btn

        btn_dark = _make_theme_btn("moon", tr("qt_app.dark"), "dark")
        btn_light = _make_theme_btn("sun", tr("qt_app.light"), "light")

        self._theme_buttons = [btn_dark, btn_light]

        initial_theme = self._theme_value or "dark"
        if initial_theme == "light":
            btn_light.setChecked(True)
        else:
            btn_dark.setChecked(True)

        def _on_theme_change(btn):
            theme = btn.property("theme_value")
            prev = getattr(self, "_theme_value", "dark")
            if theme == prev:
                return

            logger = getattr(self, "logger", None)
            if logger:
                logger.info("主题切换请求: %s -> %s", prev, theme)

            proceed = self._confirm_restart_on_theme_change(theme, prev)
            if logger:
                logger.info("用户确认重启: %s", proceed)

            if not proceed:
                # 恢复按钮选中状态
                for b in self._theme_buttons:
                    b.setChecked(
                        b is btn and False or (b.property("theme_value") == prev)
                    )
                return
            self._theme_value = theme
            try:
                self.services.config.set("ui_settings.theme", theme)
                self.services.config.save(None)
                self.config = self.services.config.get_config()
            except Exception:
                pass
            try:
                if logger:
                    logger.info("准备调用 _restart_app (通过 QTimer)")
                from PyQt5.QtCore import QTimer

                QTimer.singleShot(200, self._restart_app)
            except Exception as e:
                if logger:
                    logger.info("QTimer 失败，直接调用 _restart_app: %s", str(e))
                self._restart_app()

        btn_dark.clicked.connect(lambda: _on_theme_change(btn_dark))
        btn_light.clicked.connect(lambda: _on_theme_change(btn_light))

        theme_row_layout.addWidget(btn_dark, 1)
        theme_row_layout.addWidget(btn_light, 1)

        from core.i18n import language
        switch_to = "zh-CN" if language() == "en" else "en"
        self._language_button = _make_theme_btn("globe", "", "")
        self._language_button.setCheckable(False)
        self._language_button.setAccessibleName("语言 / Language")
        self._language_button.setToolTip("简体中文 / English")
        self._language_button.clicked.connect(
            lambda: self._new_pages["settings"].choose_language(switch_to)
        )
        bottom_layout.addWidget(self._language_button)
        bottom_layout.addWidget(theme_row)

        # 后台任务注册表（「后台任务」现在是左侧导航的一个标签页，见 page_tasks）。
        # 信号连 _refresh_bg_tasks_nav，用 nav 按钮的文字反映任务计数（badge 效果）。
        from ui_qt.background_task_registry import BackgroundTaskRegistry
        self._bg_task_registry = BackgroundTaskRegistry(self)
        self._bg_tasks_page = None  # page 创建后赋值
        self._bg_task_registry.task_added.connect(lambda _tid: self._refresh_bg_tasks_nav())
        self._bg_task_registry.task_updated.connect(lambda _tid: self._refresh_bg_tasks_nav())
        self._bg_task_registry.task_removed.connect(lambda _tid: self._refresh_bg_tasks_nav())

        side_layout.addWidget(bottom_container)
        nav.addStretch(1)

        sidebar_container = QtWidgets.QWidget()
        sidebar_container_layout = QtWidgets.QHBoxLayout(sidebar_container)
        sidebar_container_layout.setContentsMargins(0, 0, 0, 0)
        sidebar_container_layout.setSpacing(0)

        sidebar = QtWidgets.QScrollArea()
        sidebar.setWidget(sidebar_inner)
        sidebar.setWidgetResizable(True)
        sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sidebar.setFrameShape(QtWidgets.QFrame.NoFrame)
        sidebar.setFixedWidth(
            _sp(self._sidebar_collapsed_width)
            if self._sidebar_collapsed
            else _sp(self._sidebar_expanded_width)
        )
        # 滚动区域用于控制宽度，内部的 sidebar_inner 负责实际的深色卡片样式
        self._sidebar_scroll = sidebar
        self._sidebar_widget = sidebar_inner

        sidebar_container_layout.addWidget(sidebar)

        collapse_panel = QtWidgets.QWidget()
        collapse_panel_layout = QtWidgets.QVBoxLayout(collapse_panel)
        collapse_panel_layout.setContentsMargins(0, 0, 0, 0)
        collapse_panel_layout.setSpacing(0)
        collapse_panel.setFixedWidth(_sp(12))

        collapse_btn = QtWidgets.QPushButton("◀")
        collapse_btn.setObjectName("CollapseButton")
        collapse_btn.setFixedSize(_sp(12), _sp(60))
        collapse_btn.setCursor(Qt.PointingHandCursor)
        collapse_btn.setStyleSheet(
            self.theme_manager.styles.collapse_button_style()
            if hasattr(self, "theme_manager") and self.theme_manager
            else ThemeStyles(
                ThemeColors(dark=(getattr(self, "_theme_value", "dark") != "light"))
            ).collapse_button_style()
        )
        collapse_btn.clicked.connect(self._toggle_sidebar)
        collapse_btn.setToolTip(tr("qt_app.collapse_sidebar"))
        self._collapse_btn = collapse_btn

        expand_btn = QtWidgets.QPushButton("▶")
        expand_btn.setObjectName("ExpandButton")
        expand_btn.setFixedSize(_sp(12), _sp(60))
        expand_btn.setCursor(Qt.PointingHandCursor)
        expand_btn.setStyleSheet(
            self.theme_manager.styles.expand_button_style()
            if hasattr(self, "theme_manager") and self.theme_manager
            else ThemeStyles(
                ThemeColors(dark=(getattr(self, "_theme_value", "dark") != "light"))
            ).expand_button_style()
        )
        expand_btn.clicked.connect(self._toggle_sidebar)
        expand_btn.setToolTip(tr("qt_app.expand_sidebar"))
        expand_btn.setVisible(False)
        self._expand_btn = expand_btn

        collapse_panel_layout.addStretch(1)
        collapse_panel_layout.addWidget(collapse_btn, 0, Qt.AlignVCenter)
        collapse_panel_layout.addWidget(expand_btn, 0, Qt.AlignVCenter)
        collapse_panel_layout.addStretch(1)

        sidebar_container_layout.addWidget(collapse_panel)

        self._theme_widgets = [theme_row]

        # Style updates for main window background to support the transparency
        # style is applied via theme

        # Content area
        content = QtWidgets.QStackedWidget()
        content.setObjectName("MainContent")
        # Enable styled background for MainContent to fix background bleed on rounded corners
        content.setAttribute(Qt.WA_StyledBackground, True)
        self._content_widget = content

        content.setSizePolicy(
            QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding
        )
        # style is applied via theme
        main.addWidget(sidebar_container)
        # Divider removed for floating style
        main.addWidget(content, 1)

        # Initialize ThemeManager for new pages
        is_dark = self._theme_value != "light"
        # DPI 缩放：self._scale 已在 _setup_ui 开头算好（构建控件时就用它）。
        # 这里把同一个 scale 喂给 ThemeManager，ThemeStyles 的 _pt/_px token 据此缩放。
        self.theme_manager = ThemeManager(dark=is_dark, scale=self._scale)

        # Re-apply theme now that theme_manager is available
        # This ensures theme buttons and other widgets get proper theme colors
        self._apply_theme(self._theme_value)

        # Create page instances using new refactored pages
        page_launch = LaunchPage(app=self, theme_manager=self.theme_manager)
        self._launch_page = page_launch
        page_webui = WebuiPage(app=self, theme_manager=self.theme_manager)
        self._webui_page = page_webui
        # openjutsu 伴生服务页 (availability 探测是纯文件系统调用, 恒构造)
        page_openjutsu = OpenjutsuPage(app=self, theme_manager=self.theme_manager)
        self._openjutsu_page = page_openjutsu
        # H3 短剧工作台页 (ComfyUI-Mie-H3-Engine 的 Flask 工作台, 8200)
        page_h3 = H3Page(app=self, theme_manager=self.theme_manager)
        self._h3_page = page_h3
        # 进阶服务合并页: 一个侧边栏入口, 内部 QTabWidget (WebUI 工作台 + openjutsu + H3).
        # openjutsu / H3 的 tab 按环境显隐由容器自己管 (构造时即刷新一次).
        page_advanced = AdvancedServicesPage(
            app=self, theme_manager=self.theme_manager,
            webui_page=page_webui, openjutsu_page=page_openjutsu,
            h3_page=page_h3)
        self._advanced_page = page_advanced
        # 日志页:实时 tail ComfyUI 日志
        page_logs = LogViewerPage(theme_manager=self.theme_manager)
        self._log_viewer_page = page_logs  # 保存引用，用于后续更新显示
        # 新日志 → nav 按钮加 "*" 前缀提示;切到日志页自动清零
        try:
            page_logs.new_logs_received.connect(self._refresh_logs_nav)
        except Exception:
            pass
        try:
            if hasattr(self, "big_btn"):
                self.big_btn.attach(
                    page_launch.btn_toggle,
                    getattr(page_launch, "_btn_status_label", None),
                    getattr(page_launch, "_btn_action_label", None),
                    idle_action=page_launch.companion_start_hint,
                )
        except Exception:
            pass

        # 定时检测 ComfyUI 运行状态并同步按钮（每 5 秒）。
        # 托盘状态由 refresh_status 异步回调 _apply_comfyui_running_ui 更新；
        # 切勿在此处同步 HTTP 探测——会在 UI 线程阻塞 ~1s，拖动标题栏时体感卡顿。
        try:
            def _refresh_and_push_to_tray():
                try:
                    if hasattr(self, "services") and hasattr(self.services, "process"):
                        self.services.process.refresh_status()
                except Exception:
                    pass

            self._status_timer = QtCore.QTimer(self)
            self._status_timer.timeout.connect(_refresh_and_push_to_tray)
            self._status_timer.start(5000)
            # 首次立即检测一次
            QtCore.QTimer.singleShot(500, _refresh_and_push_to_tray)
        except Exception:
            pass
        page_version = VersionPage(app=self, theme_manager=self.theme_manager)
        page_models = ModelsPage(app=self, theme_manager=self.theme_manager)
        page_about_me = AboutMePage(theme_manager=self.theme_manager)
        page_about_comfyui = AboutComfyUIPage(theme_manager=self.theme_manager)
        page_about_launcher = AboutLauncherPage(
            app=self, theme_manager=self.theme_manager
        )
        page_plugins = PluginsPage(app=self, theme_manager=self.theme_manager)
        self._plugins_page = page_plugins  # 供 _do_plugin_check_updates 等回推结果用
        page_pip = PipPage(app=self, theme_manager=self.theme_manager)
        self._pip_page = page_pip
        # 后台任务页：注册表已在 _setup_ui 侧边栏构造时建好（self._bg_task_registry）
        from ui_qt.widgets.background_task_panel import BackgroundTasksPage
        page_tasks = BackgroundTasksPage(
            self._bg_task_registry, theme_manager=self.theme_manager, parent=self)
        self._bg_tasks_page = page_tasks  # 供 badge 刷新等用
        page_settings = SystemSettingsPage(
            app=self, theme_manager=self.theme_manager
        )

        # Store references for theme updates
        self._new_pages = {
            "launch": page_launch,
            "advanced": page_advanced,
            "logs": page_logs,
            "version": page_version,
            "models": page_models,
            "settings": page_settings,
            "about": page_about_me,
            "comfyui": page_about_comfyui,
            "about_launcher": page_about_launcher,
            "plugins": page_plugins,
            "pip": page_pip,
            "tasks": page_tasks,
        }

        # 多环境：设置页改了环境列表 → 同步刷新启动页的环境下拉框 + 路径摘要。
        # 两个组件在不同页面，通过信号跨页通信。
        try:
            env_mgr = getattr(page_settings, "env_manager_section", None)
            env_selector = getattr(page_launch, "environment_selector", None)
            if env_mgr is not None and env_selector is not None:
                # 列表增删改 → 刷新下拉框选项
                env_mgr.environments_changed.connect(env_selector.reload)
                # 激活环境切换 → 集中刷新所有依赖环境路径的页面
                env_mgr.active_env_changed.connect(self.refresh_after_env_switch)
        except Exception:
            pass

        def wrap_in_scroll(widget):
            # Ensure the widget inside scroll area is transparent
            widget.setAttribute(Qt.WA_StyledBackground, True)
            widget.setStyleSheet("background-color: transparent;")

            scroll = QtWidgets.QScrollArea()
            scroll.setWidget(widget)
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
            return scroll

        pages = {
            "launch": wrap_in_scroll(page_launch),
            "advanced": page_advanced,  # Each service already has its own scroll area.
            "logs": wrap_in_scroll(page_logs),
            "plugins": wrap_in_scroll(page_plugins),
            "pip": wrap_in_scroll(page_pip),
            "version": wrap_in_scroll(page_version),
            "models": wrap_in_scroll(page_models),
            "tasks": wrap_in_scroll(page_tasks),
            "settings": wrap_in_scroll(page_settings),
        }
        about_tabs = QtWidgets.QTabWidget()
        about_tabs.setDocumentMode(True)
        about_tabs.tabBar().setDrawBase(False)
        about_pages = {
            "about": wrap_in_scroll(page_about_me),
            "comfyui": wrap_in_scroll(page_about_comfyui),
            "about_launcher": wrap_in_scroll(page_about_launcher),
        }
        for key, title in (("about", tr("version.author")), ("comfyui", "ComfyUI"), ("about_launcher", tr("qt_app.launcher"))):
            about_tabs.addTab(about_pages[key], title)
        self._about_tabs = about_tabs
        self._style_about_tabs()
        pages["about"] = about_tabs
        for widget in pages.values():
            content.addWidget(widget)

        def _select_tab(name):
            nav_key = "about" if name in about_pages else name
            # 临时关闭 update：setCurrentIndex 会触发一连串的 show / hide / layout
            # / paint 事件，复杂页（特别是 launch page 上 3 个 QGraphicsDropShadowEffect
            # 的 section panel）首次 paint 时的 offscreen 渲染 + blur 非常慢，体感就是
            # "点了标签过了好一会才跳过去". 关掉 update 后，所有中间 paint 都被合并
            # 到 finally 之后的下一帧, 大幅降低感知卡顿.
            content.setUpdatesEnabled(False)
            try:
                if name in about_pages:
                    about_tabs.setCurrentWidget(about_pages[name])
                content.setCurrentWidget(pages[nav_key])
            finally:
                content.setUpdatesEnabled(True)
            self._current_page_key = name
            for k, b in btns.items():
                b.setChecked(k == nav_key)

        for key, b in btns.items():
            b.clicked.connect(lambda _, k=key: _select_tab(k))
        _select_tab("launch")

        def _manage_home_service(service_id):
            _select_tab("advanced")
            page_advanced.select_service(service_id)

        page_launch.bind_companion_services(
            {"openjutsu": page_openjutsu, "h3-engine": page_h3, "webui": page_webui},
            _manage_home_service,
        )

        # 日志页:启动 tailer。comfy_root_from_config 返回 <comfyui_root>/ComfyUI
        # (V8 包装目录里 ComfyUI 在子目录;真正的 main.py/user 在那),
        # log 文件尚未生成时 tailer 阻塞等待,不影响启动。
        try:
            from utils.paths import comfy_root_from_config, logs_file as _logs_file
            _root = comfy_root_from_config(self.config)
            _log_path = _logs_file(_root)
            if _log_path.parent.exists() or _log_path.parent.parent.exists():
                # log 文件或父目录存在才启动;否则连 user/ 都不存在
                page_logs.set_log_path(_log_path)
                # 启动时只从文件末尾跟随新行(start_from_beginning=False),不读历史——
                # 避免把数万行历史一次性灌进主线程冻死 UI。历史在用户首次切到日志页时
                # 由 showEvent → _load_recent_history 按需读最近 N 行回填。
                page_logs.start_tailing(start_from_beginning=False)
            else:
                page_logs._path_label.setText(tr("qt_app.log_folder_not_created_yet"))
                page_logs._path_label.setToolTip(str(_log_path))
        except Exception as _e:
            print(f"[LogViewer] failed to start tailing: {_e}", flush=True)

        # 插件页控制器：页面信号 → PluginService（后台线程 + UiInvoker 派回 UI 线程）。
        # 控制器必须被持有，否则 GC 后信号连接失效；存在 self._plugin_controller 上。
        # 包 try/except：services/_invoker 时序或 threading 异常不应拖垮整个 UI 构建。
        try:
            import threading

            def _bg_logged(fn):
                """后台线程包装：未捕获异常落 launcher.log（2026-10-04）。

                此前 threading.Thread 直接吞异常（打包 exe 的 stderr 无处可去），
                插件任务的后台 worker 一炸就无声无息——检查更新弹窗冻在最后一格
                进度的事故里，正是 work() 异常 raise 出线程后无人知晓。"""
                def _run():
                    try:
                        fn()
                    except Exception:
                        try:
                            self.logger.exception("后台任务未捕获异常: %s", getattr(fn, "__name__", fn))
                        except Exception:
                            pass
                return _run

            self._plugin_controller = PluginController(
                page_plugins,
                self.services.plugins,
                run_in_background=lambda fn: threading.Thread(
                    target=_bg_logged(fn), daemon=True).start(),
                post_to_ui=lambda fn: self._invoker.emit_invoke(fn),
                sync_deps=self._sync_plugin_deps,
                get_root=self.services.plugins.configured_root,
            )
            # 正常更新失败的插件 → 二次确认是否强制更新
            page_plugins.force_update_suggested.connect(self._prompt_plugin_force_update)
            # 卸载是破坏性操作 → 二次确认（destructive 按钮）
            page_plugins.uninstall_selected_requested.connect(self._prompt_plugin_uninstall)
            # 安装按钮 → 弹输入框拿 git URL / CNR id
            page_plugins.install_btn.clicked.connect(self._prompt_plugin_install)
            # 搜索安装按钮 → 打开搜索弹窗（page 按钮发 search_install_requested 信号）
            page_plugins.search_install_requested.connect(self._open_plugin_search)
            # 检查更新结果回推 → 页面标记 🔄（page 自身消费，但信号是 page 拥有，故在此显式连）
            page_plugins.outdated_reported.connect(page_plugins.mark_outdated)
            # 检查更新 / 更新全部 / 更新选中: 断开 page / controller 默认的 signal 连接, 改走带进度弹窗的版本.
            # 更新选中: 断开 controller._on_update_selected (裸跑无状态弹窗也不注册后台任务), 改连 _do_plugin_update_selected.
            try:
                page_plugins.check_updates_btn.clicked.disconnect()
                page_plugins.update_all_btn.clicked.disconnect()
                page_plugins.check_updates_btn.clicked.connect(self._do_plugin_check_updates)
                page_plugins.update_all_btn.clicked.connect(self._do_plugin_update_all)
                try:
                    page_plugins.update_selected_requested.disconnect()
                except Exception:
                    pass
                page_plugins.update_selected_requested.connect(self._do_plugin_update_selected)
                # disable/enable: 同样断开 controller 默认连接（_on_disable/_on_enable_selected
                # 裸跑无反馈），改走带进度弹窗的版本。
                try:
                    page_plugins.disable_selected_requested.disconnect()
                except Exception:
                    pass
                page_plugins.disable_selected_requested.connect(self._do_plugin_disable_selected)
                try:
                    page_plugins.enable_selected_requested.disconnect()
                except Exception:
                    pass
                page_plugins.enable_selected_requested.connect(self._do_plugin_enable_selected)
            except Exception:
                pass
            # 启动后兜底扫描已装列表：延迟 15s，让窗口出现 + 版本检测 + 用户点启动等
            # 高优先级先跑。若用户这期间已切到插件页（showEvent 触发过），loader 会跳过。
            # 「切到插件页才扫 + 一直没进去就兜底扫」—— 启动主流程不碰 custom_nodes 的 git。
            def _plugin_fallback_scan():
                try:
                    if self._plugin_controller is not None:
                        self._plugin_controller.load_plugins()
                except Exception:
                    pass
            QtCore.QTimer.singleShot(15000, _plugin_fallback_scan)
        except Exception:
            self._plugin_controller = None

        # Python 库管理页控制器（独立接线，失败不影响插件页；结构与上方插件控制器同款）
        try:
            import threading as _threading

            def _bg_logged_pip(fn):
                """同 _bg_logged：后台 worker 未捕获异常落 launcher.log。"""
                def _run():
                    try:
                        fn()
                    except Exception:
                        try:
                            self.logger.exception("pip 后台任务未捕获异常: %s", getattr(fn, "__name__", fn))
                        except Exception:
                            pass
                return _run

            from utils.net import resolve_pypi_index_url
            self._pip_controller = PipController(
                page_pip,
                self.services.pip,
                run_in_background=lambda fn: _threading.Thread(
                    target=_bg_logged_pip(fn), daemon=True).start(),
                post_to_ui=lambda fn: self._invoker.emit_invoke(fn),
                registry=self._bg_task_registry,
                is_comfyui_running=lambda: self._is_comfyui_running(),
                resolve_index_url=lambda: resolve_pypi_index_url(self),
            )
            # 启动后兜底扫描（同插件页：15s 后若用户一直没进过本页则兜底加载一次）
            def _pip_fallback_scan():
                try:
                    loader = getattr(self._pip_controller, "_loader", None)
                    if loader and self.services.pip.is_available():
                        loader.load_if_not_loaded()
                except Exception:
                    pass
            QtCore.QTimer.singleShot(15000, _pip_fallback_scan)
        except Exception:
            self._pip_controller = None

        # 验证路径（在获取版本信息之前）
        # 标记验证状态，用于后续决定是否提示用户配置
        self._root_validation_failed = False
        self._python_validation_failed = False
        try:
            from pathlib import Path as P

            # 多环境支持：读激活环境的 comfyui_root
            _ap = self.get_active_paths()
            comfy_root = Path(
                _ap.get("comfyui_root") or "."
            ).resolve()
            comfy_dir = comfy_root / "ComfyUI"
            python_path = (
                Path(self.python_exec) if hasattr(self, "python_exec") else None
            )

            # 验证ComfyUI目录
            if not (comfy_dir.exists() and (comfy_dir / "main.py").exists()):
                self._root_validation_failed = True
            else:
                # 验证Python路径（仅当根目录验证通过时才检查）
                if python_path and not python_path.exists():
                    self._python_validation_failed = True
        except Exception:
            self._root_validation_failed = True

        # Initialize sidebar visibility based on config
        self._update_sidebar_visibility()

        # 调试日志：确认 _update_sidebar_visibility 之后
        if getattr(self, "logger", None):
            self.logger.info("_update_sidebar_visibility 之后，准备设置窗口大小...")

        # 在所有内容和滚动区域构建完成后，再根据右侧内容区域设置窗口初始大小
        try:
            # 调试日志：进入窗口大小设置
            if getattr(self, "logger", None):
                self.logger.info("开始设置窗口大小...")

            primary_screen = QtWidgets.QApplication.primaryScreen()
            avail_geo = primary_screen.availableGeometry()
            s_w, s_h = avail_geo.width(), avail_geo.height()

            # 最小窗口尺寸：跟随 scale，防止缩到侧边栏 + 内容下限以下布局错乱。
            try:
                self.setMinimumSize(_sp(960), _sp(640))
            except Exception:
                pass

            # 尝试走 MVP A 尺寸记忆：优先走 resolve_window_geometry_for_startup，
            # 任何阶段失败（import / 纯函数抛错）都 fallback 到硬编码 1350×960 逻辑。
            final_w, final_h, final_state, final_pos = None, None, "normal", "center"
            try:
                from config.migrations import resolve_window_geometry_for_startup
                cur_scale = self._compute_current_scale()
                geo_res = resolve_window_geometry_for_startup(
                    self.config,
                    cur_scale,
                    (avail_geo.x(), avail_geo.y(), avail_geo.width(), avail_geo.height()),
                )
                final_w = int(geo_res["w"])
                final_h = int(geo_res["h"])
                final_state = geo_res.get("state") or "normal"
                final_pos = geo_res.get("position") or "center"
                if final_state not in ("normal", "maximized"):
                    final_state = "normal"
            except Exception as e_geo:
                try:
                    if getattr(self, "logger", None):
                        self.logger.info(
                            "窗口几何记忆读取失败（fallback 硬编码）: %s",
                            str(e_geo),
                        )
                except Exception:
                    pass
                # 窗口初始尺寸：跟随 ui_scale 同比缩放（1350×960 为 100% 基准）。
                # 历史「只放大不缩小」决策已反转：scale<1 时窗口也缩小，让内容和
                # 容器同步缩，避免小 scale 下右侧大块留白（环境配置区「黑条比文本框长」）。
                base_w = _sp(1350)
                base_h = _sp(960)
                final_w = min(base_w, s_w - 40)
                final_h = min(base_h, s_h - 80)
                final_state = "normal"
                final_pos = "center"

            # 调试日志
            try:
                if getattr(self, "logger", None):
                    self.logger.info(
                        "窗口初始化: 屏幕=%dx%d, final=%dx%d, state=%s, pos=%s",
                        s_w,
                        s_h,
                        final_w,
                        final_h,
                        final_state,
                        final_pos,
                    )
                    self.logger.info(
                        "页面大小: sizeHint=%dx%d",
                        self.sizeHint().width(),
                        self.sizeHint().height(),
                    )
            except Exception as e:
                if getattr(self, "logger", None):
                    self.logger.info("日志输出异常: %s", str(e))

            self.resize(final_w, final_h)

            # 调试日志：检查 resize 后的窗口大小
            if getattr(self, "logger", None):
                self.logger.info(
                    "resize() 后窗口大小: %dx%d", self.width(), self.height()
                )

            if final_pos == "center":
                self.move(
                    avail_geo.x() + (s_w - final_w) // 2,
                    avail_geo.y() + (s_h - final_h) // 2,
                )

            # 最大化：resize + move 之后 showMaximized()（normalGeometry 仍保留 final_w/h 基准）
            if final_state == "maximized":
                try:
                    self.showMaximized()
                except Exception:
                    pass
        except Exception as e:
            if getattr(self, "logger", None):
                self.logger.info("窗口大小设置异常: %s", str(e))

    def _style_about_tabs(self):
        tabs = self._about_tabs
        styles = self.theme_manager.styles
        colors = styles.c
        tabs.tabBar().setFont(QtGui.QFont("Microsoft YaHei UI", styles._pt(10)))
        tabs.setStyleSheet(
            f"QTabWidget::pane {{ border: none; }}"
            f"QTabBar::tab {{ color: {colors.get('label_muted')}; background: transparent;"
            f" padding: {styles._px(8)}px {styles._px(15)}px; border-bottom: 2px solid transparent; }}"
            f"QTabBar::tab:hover {{ color: {colors.get('label')}; }}"
            f"QTabBar::tab:selected {{ color: {colors.get('label')};"
            f" border-bottom: 2px solid {colors.get('btn_primary_bg')}; }}"
        )

    def _confirm_restart_on_theme_change(self, new_theme: str, old_theme: str) -> bool:
        """弹窗确认：切换主题将重启启动器，不影响已启动的 ComfyUI"""
        try:
            from ui_qt.widgets.dialog_helper import DialogHelper

            msg = (
                tr("qt_app.switch_to_the_new_theme_restart")
            ).format(new=tr("qt_app.light") if new_theme == "light" else tr("qt_app.dark"))
            return DialogHelper.show_confirmation(
                self, tr("qt_app.switch_theme_and_restart"), msg, yes_text=tr("qt_app.restart_now"), no_text=tr("h3.later")
            )
        except Exception:
            return True

    def _restart_app(self):
        """重启应用以确保主题完整生效"""
        try:
            if getattr(self, "_restart_in_progress", False):
                return
            self._restart_in_progress = True
        except Exception:
            pass

        logger = getattr(self, "logger", None)

        try:
            if logger:
                logger.info("主题切换：准备重启应用以完整应用样式")
        except Exception:
            pass

        try:
            # 清理定时器
            try:
                if hasattr(self, "_sync_timer"):
                    self._sync_timer.stop()
            except Exception:
                pass

            import sys
            import subprocess
            from pathlib import Path

            cwd = Path.cwd()

            env = dict(os.environ)
            # 移除可能导致问题的环境变量
            for k in list(env.keys()):
                kl = k.upper()
                if kl.startswith("_MEI") or kl.startswith("PYI_"):
                    env.pop(k, None)
            env.pop("PYTHONHOME", None)
            env.pop("PYTHONPATH", None)

            # 检测运行环境
            # Nuitka: __compiled__ 存在（是版本对象，不是 True）
            # PyInstaller: 设置 sys._MEIPASS，且 sys.frozen = True
            try:
                is_nuitka = __compiled__ is not None
            except NameError:
                is_nuitka = False
            is_pyinstaller = hasattr(sys, "_MEIPASS")

            # 获取正确的可执行文件路径
            if is_nuitka:
                # Nuitka: sys.executable 是 python.exe，sys.argv[0] 才是主 exe
                exe = str(Path(sys.argv[0]).resolve())
            elif is_pyinstaller:
                # PyInstaller: sys.executable 是打包的 exe
                exe = str(Path(sys.executable).resolve())
            else:
                # 开发环境: sys.executable 是 python.exe
                exe = str(Path(sys.executable).resolve())

            # 区分开发环境与打包环境的参数构造
            if is_nuitka or is_pyinstaller:
                # 打包环境：sys.executable 是 exe 本身，sys.argv[0] 也是 exe 路径
                # 我们只需要 [exe, arg1, arg2...]
                args = [exe] + sys.argv[1:]
            else:
                # 开发环境：sys.executable 是 python.exe，sys.argv[0] 是脚本路径
                # 我们需要 [python.exe, script.py, arg1, arg2...]
                args = [exe] + sys.argv

            # 在关闭日志之前记录关键信息
            if logger:
                logger.info(
                    "重启检测: is_nuitka=%s, is_pyinstaller=%s, sys.executable=%s",
                    is_nuitka,
                    is_pyinstaller,
                    sys.executable,
                )
                logger.info("重启参数: exe=%s, args=%s, cwd=%s", exe, args, cwd)

            # 现在关闭日志
            try:
                import logging as _L

                _L.shutdown()
            except Exception:
                pass

            kwargs = {}
            if os.name == "nt":
                try:
                    creationflags = 0
                    creationflags |= subprocess.CREATE_NEW_PROCESS_GROUP
                    creationflags |= subprocess.DETACHED_PROCESS
                    kwargs["creationflags"] = creationflags
                except Exception:
                    pass
            else:
                kwargs["start_new_session"] = True

            proc = subprocess.Popen(
                args,
                cwd=str(cwd),
                env=env,
                close_fds=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                **kwargs,
            )

            # 用 print 作为最后的日志（因为 logging 已关闭）
            print(f"[重启] 进程已启动: pid={proc.pid}, exe={exe}")

        except Exception as e:
            try:
                from utils.logging import get_logger

                logger = get_logger("comfyui_launcher")
                if logger:
                    logger.error("重启失败: %s", str(e))
            except Exception:
                pass

        try:
            QtWidgets.QApplication.quit()
        except Exception:
            pass

    def resolve_git(self):
        return GitService(self).resolve_git()

    def _toggle_sidebar(self):
        """Toggle sidebar collapse/expand state"""
        self._sidebar_collapsed = not self._sidebar_collapsed
        _sp = getattr(self, "_sp", lambda b: b)  # DPI 缩放 helper（_setup_ui 后可用）
        width = _sp(
            self._sidebar_collapsed_width
            if self._sidebar_collapsed
            else self._sidebar_expanded_width
        )
        target = getattr(self, "_sidebar_scroll", None) or getattr(
            self, "_sidebar_widget", None
        )
        if target is not None:
            target.setFixedWidth(width)
        self._update_sidebar_visibility()

        # Save configuration
        try:
            self.services.config.set(
                "ui_settings.sidebar_collapsed", self._sidebar_collapsed
            )
            self.services.config.save(None)
        except Exception:
            pass

    def _update_sidebar_visibility(self):
        """Update sidebar visibility based on collapse state"""
        # 调试日志
        try:
            if getattr(self, "logger", None):
                self.logger.info("_update_sidebar_visibility 开始执行...")
        except Exception:
            pass

        is_collapsed = self._sidebar_collapsed

        # Update collapse/expand button visibility
        if hasattr(self, "_collapse_btn"):
            self._collapse_btn.setVisible(not is_collapsed)
        if hasattr(self, "_expand_btn"):
            self._expand_btn.setVisible(is_collapsed)

        # Update header title and author visibility
        if hasattr(self, "_header_labels"):
            for label in self._header_labels:
                label.setVisible(not is_collapsed)

        # Update theme selector visibility (hide when collapsed)
        if hasattr(self, "_theme_widgets"):
            for widget in self._theme_widgets:
                widget.setVisible(not is_collapsed)

        from core.i18n import language
        if hasattr(self, "_language_button"):
            target = "简体中文" if language() == "en" else "English"
            self._language_button.setText("" if is_collapsed else target)
        for btn in self._nav_buttons:
            btn.setProperty("navCollapsed", is_collapsed)
            self._update_nav_label(btn)
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _update_nav_label(self, button, badge=None):
        if badge is not None:
            if (button.property("nav_badge") or "") == badge:
                return
            button.setProperty("nav_badge", badge)
        badge = button.property("nav_badge") or ""
        text = button.property("full_text") or ""
        if button.accessibleName() != text + badge:
            button.setAccessibleName(text + badge)
        set_nav_text(button, ("•" if badge else "") if self._sidebar_collapsed else text + badge)

    def _stop_workers(self, worker_dict_key):
        """停止指定类型的所有 worker"""
        try:
            workers = getattr(self, worker_dict_key, None)
            if workers:
                for w in list(workers.values()):
                    try:
                        if w and w.isRunning():
                            w.requestInterruption()
                            w.quit()
                            w.wait(500)
                    except Exception:
                        pass
                workers.clear()
        except Exception:
            pass

    def _cleanup_worker(self, worker_type, worker_id):
        """清理已完成的 worker"""
        try:
            workers = getattr(self, "_version_workers", {})
            key = f"{worker_type}_{worker_id}"
            if key in workers:
                del workers[key]
        except Exception:
            pass

    def _start_version_worker(self, worker_class, worker_type, callback, attempt=1):
        """启动版本检测 worker（通用方法）"""
        try:
            if not hasattr(self, "_version_workers"):
                self._version_workers = {}
            if not hasattr(self, "_env_token"):
                self._env_token = 0

            worker_id = f"{worker_type}_{attempt}"
            worker = worker_class(self, attempt)
            # 环境切换 token 校验：worker 启动时捕获当前 token，回调时若 token 已变
            # （环境切换过），丢弃结果——避免旧环境的 worker 迟到结果覆盖新环境。
            launch_token = self._env_token

            def _guarded_callback(*args, **kwargs):
                if self._env_token != launch_token:
                    return  # 环境已切换，丢弃旧结果
                callback(*args, **kwargs)

            worker.versionReady.connect(_guarded_callback)

            # 连接重试信号
            def on_retry(attempt_num):
                QtCore.QTimer.singleShot(
                    BaseVersionWorker.RETRY_DELAY_MS,
                    lambda: self._start_version_worker(
                        worker_class, worker_type, callback, attempt_num + 1
                    ),
                )

            worker.retryNeeded.connect(on_retry)

            # 清理
            worker.finished.connect(lambda: self._cleanup_worker(worker_type, attempt))
            worker.finished.connect(worker.deleteLater)

            self._version_workers[worker_id] = worker
            worker.start()
        except Exception as e:
            try:
                if hasattr(self, "logger"):
                    self.logger.warning("启动 %s worker 失败: %s", worker_type, e)
            except Exception:
                pass

    def _start_version_detection(self):
        try:
            if getattr(self, "logger", None):
                if self._root_validation_failed:
                    self.logger.info("根目录验证失败，等待用户配置...")
                elif self._python_validation_failed:
                    self.logger.info("Python路径验证失败，等待用户配置...")
                else:
                    self.logger.info("验证通过，准备获取版本信息...")
                    self.get_version_info("all")
        except Exception:
            pass

    def _start_gpu_check(self, attempt=1):
        """启动 GPU 检测 worker"""
        try:
            if not hasattr(self, "_gpu_workers"):
                self._gpu_workers = {}

            worker_id = f"gpu_{attempt}"
            worker = GpuCheckWorker(self, attempt)
            worker.gpuStatusReady.connect(self._on_gpu_driver_status)

            # 连接重试信号
            def on_retry(attempt_num):
                QtCore.QTimer.singleShot(
                    BaseVersionWorker.RETRY_DELAY_MS,
                    lambda: self._start_gpu_check(attempt_num + 1),
                )

            worker.retryNeeded.connect(on_retry)

            # 清理
            worker.finished.connect(lambda: self._cleanup_worker("gpu", attempt))
            worker.finished.connect(worker.deleteLater)

            self._gpu_workers[worker_id] = worker
            worker.start()
        except Exception as e:
            try:
                if hasattr(self, "logger"):
                    self.logger.warning("启动 GPU worker 失败: %s", e)
            except Exception:
                pass

    def _start_gpu_enumerate(self, attempt=1):
        """启动 GPU 枚举 worker（用于启动控制区的显卡下拉）"""
        try:
            if not hasattr(self, "_gpu_enum_workers"):
                self._gpu_enum_workers = {}

            worker_id = f"gpu_enum_{attempt}"
            worker = GpuEnumerateWorker(self, attempt)
            worker.inventoryReady.connect(self._on_gpu_inventory_ready)

            def on_retry(attempt_num):
                QtCore.QTimer.singleShot(
                    BaseVersionWorker.RETRY_DELAY_MS,
                    lambda: self._start_gpu_enumerate(attempt_num + 1),
                )

            worker.retryNeeded.connect(on_retry)
            worker.finished.connect(lambda: self._cleanup_worker("gpu_enum", attempt))
            worker.finished.connect(worker.deleteLater)

            self._gpu_enum_workers[worker_id] = worker
            worker.start()
        except Exception as e:
            try:
                if hasattr(self, "logger"):
                    self.logger.warning("启动 GPU 枚举 worker 失败: %s", e)
            except Exception:
                pass

    def _on_gpu_inventory_ready(self, inventory):
        """保存枚举结果，并通知已注册的监听者（启动控制区下拉）刷新。"""
        try:
            self._gpu_inventory = list(inventory or [])
            if hasattr(self, "logger"):
                self.logger.info("GPU 库存更新: %d 张", len(self._gpu_inventory))
        except Exception:
            self._gpu_inventory = []
        # 通知所有监听者（QList 是 Qt 安全的；使用 invokeMethod 风格）
        try:
            listeners = list(getattr(self, "_gpu_inventory_listeners", []) or [])
            for fn in listeners:
                try:
                    fn(list(self._gpu_inventory))
                except Exception as e:
                    try:
                        if hasattr(self, "logger"):
                            self.logger.warning("GPU 库存监听回调失败: %s", e)
                    except Exception:
                        pass
        except Exception:
            pass

    def get_gpu_inventory(self):
        """供 UI 同步读取的当前 GPU 库存（无数据时返回空列表）。"""
        try:
            return list(getattr(self, "_gpu_inventory", []) or [])
        except Exception:
            return []

    def register_gpu_inventory_listener(self, fn):
        """注册 GPU 库存更新监听器；返回反注册函数。"""
        try:
            listeners = getattr(self, "_gpu_inventory_listeners", None)
            if listeners is None:
                listeners = []
                self._gpu_inventory_listeners = listeners
            if fn not in listeners:
                listeners.append(fn)
        except Exception:
            pass
        def _unregister():
            try:
                if fn in self._gpu_inventory_listeners:
                    self._gpu_inventory_listeners.remove(fn)
            except Exception:
                pass
        return _unregister

    def get_version_info(self, scope="all"):
        """获取版本信息 - 全异步实现，各检测项独立运行"""
        try:
            if getattr(self, "logger", None):
                self.logger.info("get_version_info 方法开始执行 scope=%s", scope)
        except Exception:
            pass

        # 停止旧的 workers
        self._stop_workers("_version_workers")
        self._stop_workers("_gpu_workers")

        # 立即显示占位符
        try:
            if scope in ("all", "python_related"):
                self.python_version.set(tr("common.loading"))
                self.torch_version.set(tr("common.loading"))
                self.frontend_version.set(tr("common.loading"))
                self.template_version.set(tr("common.loading"))
                self.gpu_driver_status.set(tr("common.checking"))
            if scope in ("all", "core_only", "selected"):
                self.comfyui_version.set(tr("common.loading"))
                self.git_status.set(tr("common.checking"))
        except Exception:
            pass

        # 并行启动所有检测
        try:
            if scope in ("all", "python_related"):
                # Python 版本
                self._start_version_worker(
                    PythonVersionWorker, "python", self._on_python_version
                )
                # Torch 版本
                self._start_version_worker(
                    TorchVersionWorker, "torch", self._on_torch_version
                )
                # 前端包版本
                self._start_version_worker(
                    FrontendVersionWorker, "frontend", self._on_frontend_version
                )
                # 模板库版本
                self._start_version_worker(
                    TemplateVersionWorker, "template", self._on_template_version
                )
                # GPU 检测
                self._start_gpu_check()
                # GPU 枚举（供启动控制区显卡下拉）
                try:
                    self._start_gpu_enumerate()
                except Exception:
                    pass

            if scope in ("all", "core_only", "selected"):
                # 内核版本
                self._start_version_worker(
                    ComfyUIVersionWorker, "core", self._on_core_version
                )
                # Git 状态
                self._start_version_worker(GitStatusWorker, "git", self._on_git_status)

        except Exception as e:
            try:
                if hasattr(self, "logger"):
                    self.logger.warning("版本检测启动失败: %s", e)
            except Exception:
                pass
            # 回退到旧方法
            try:
                refresh_version_info(self, scope)
            except Exception:
                pass

    def get_active_paths(self):
        """Return the active environment's paths sub-dict.

        多环境支持：解析 ``config["environments"]`` 里激活的那个环境，
        返回形如 ``{"comfyui_root": ..., "python_path": ...}`` 的子 dict。
        调用方（build_launch_params 等）应优先用这个，而不是直接读
        ``config["paths"]``。未迁移时回退到老 paths 段。与 HeadlessAppContext
        同名方法行为一致（鸭子类型约定）。
        """
        return resolve_active_paths(self.config)

    def get_user_env_vars(self):
        """Return validated [(key, value), ...] from ``self.user_env_vars``.

        与 HeadlessAppContext.get_user_env_vars 行为一致（鸭子类型约定，
        core/launcher_cmd.build_launch_params 两个 app 都调它）。解析走
        utils.user_env.parse_user_env_string（唯一实现）。
        """
        from utils.user_env import parse_user_env_string
        try:
            text = self.user_env_vars.get() or ""
        except Exception:
            return []
        return parse_user_env_string(text)

    def refresh_after_env_switch(self):
        """切换激活环境后，集中刷新所有依赖环境路径的 UI。

        多环境支持：环境切换会改变 comfyui_root / python_path，进而影响
        版本信息、插件列表、模型库、日志文件路径等。这些页面各自缓存了
        旧环境的数据，必须显式刷新。本方法是唯一的统一刷新入口，两个
        切换入口（启动页下拉、设置页管理）都应调用它。

        每项刷新都包在 try/except 里，单个页面刷新失败不影响其他页面。
        """
        # 自增环境 token：让正在跑的旧 version worker 回调时丢弃结果（P1 竞态防护）
        try:
            self._env_token = getattr(self, "_env_token", 0) + 1
        except Exception:
            pass

        # 1. 启动页版本信息（Python/Torch/前端/内核/GPU 等）
        try:
            self.get_version_info("all")
        except Exception:
            pass

        pages = getattr(self, "_new_pages", {}) or {}

        # 2. 版本管理页：内核版本标签 + git 提交历史
        try:
            version_page = pages.get("version")
            if version_page is not None and hasattr(version_page, "_refresh_kernel_section"):
                version_page._refresh_kernel_section()
        except Exception:
            pass

        # 3. 模型页：外置模型库列表（依赖 comfyui_root/extra_model_paths.yaml）
        try:
            models_page = pages.get("models")
            if models_page is not None and hasattr(models_page, "refresh_from_config"):
                models_page.refresh_from_config()
        except Exception:
            pass

        # 4. 插件页：按新环境的根目录重新判断是否需要扫描。
        try:
            ctrl = getattr(self, "_plugin_controller", None)
            if ctrl is not None:
                ctrl.load_plugins(force=True)
        except Exception:
            pass

        # 4b. Python 库管理页：换环境后 python 不同，已装 pip 包列表要重扫
        try:
            ctrl = getattr(self, "_pip_controller", None)
            if ctrl is not None:
                loader = getattr(ctrl, "_loader", None)
                if loader is not None and self.services.pip.is_available():
                    loader.load()
        except Exception:
            pass

        # 5. 日志页：重定向 tailer 到新环境的 comfyui.log
        try:
            page_logs = pages.get("logs")
            if page_logs is not None:
                from utils.paths import comfy_root_from_config, logs_file as _logs_file
                _root = comfy_root_from_config(self.config)
                _log_path = _logs_file(_root)
                if hasattr(page_logs, "stop_tailing"):
                    page_logs.stop_tailing()
                page_logs.set_log_path(_log_path)
                if hasattr(page_logs, "start_tailing"):
                    page_logs.start_tailing(start_from_beginning=False)
        except Exception:
            pass

        # 6. 进阶服务页 (容器): 转发给 WebUI 工作台 + openjutsu 子页, 并重算
        #    openjutsu tab 显隐 (服务是环境资产, 换 env 可能出现/消失)
        try:
            advanced_page = pages.get("advanced")
            if advanced_page is not None and hasattr(advanced_page, "refresh_after_env_switch"):
                advanced_page.refresh_after_env_switch()
            launch_page = pages.get("launch")
            if launch_page is not None:
                launch_page.refresh_companion_launch()
        except Exception:
            pass

    def has_active_background_tasks(self) -> bool:
        """是否有进行中的后台任务（环境切换前检查用）。

        后台任务基于当前环境路径操作（更新内核/插件、检查更新等），切换环境
        会让正在跑的任务读到新路径，可能操作错误环境甚至写坏文件。所以切换前
        若有活跃后台任务，应阻止切换（不像 ComfyUI 进程那样可以强行停——后台
        任务涉及 git/cm-cli 子进程，强杀风险大）。

        覆盖范围：
        - BackgroundTaskRegistry 里显式注册的任务（检查更新/更新全部）
        - _update_running 标志（核心更新流程）
        """
        try:
            registry = getattr(self, "_bg_task_registry", None)
            if registry is not None and registry.count_active() > 0:
                return True
        except Exception:
            pass
        try:
            if getattr(self, "_update_running", False):
                return True
        except Exception:
            pass
        return False

    def save_config(self):
        try:
            self.services.config.update_launch_options(
                default_compute_mode=self.compute_mode.get() or "gpu",
                # 为空时表示不加任何显存参数，由 ComfyUI 自行决定
                vram_mode=self.vram_mode.get() or "",
                default_port=self.custom_port.get() or "8188",
                disable_all_custom_nodes=self.disable_all_custom_nodes.get(),
                enable_fast_mode=self.use_fast_mode.get(),
                disable_api_nodes=self.disable_api_nodes.get(),
                # 以下三个复选框曾漏传，勾选后重启启动器会丢（加载侧一直有读）
                disable_dynamic_vram=self.disable_dynamic_vram.get(),
                fast_disk=self.fast_disk.get(),
                disable_pinned_memory=self.disable_pinned_memory.get(),
                enable_cors=self.enable_cors.get(),
                listen_all=self.listen_all.get(),
                use_new_manager=self.use_new_manager.get(),
                enable_assets=self.enable_assets.get(),
                extra_args=self.extra_launch_args.get() or "",
                env_vars=self.user_env_vars.get() or "",
                attention_mode=self.attention_mode.get() or "",
                browser_open_mode=self.browser_open_mode.get() or "default",
                custom_browser_path=self.custom_browser_path.get() or "",
                show_console=self.show_console.get(),
                gpu_device=int(self.gpu_device.get() if self.gpu_device.get() is not None else -1),
            )
            self.services.config.update_proxy_settings(
                pypi_proxy_mode=self.pypi_proxy_mode.get(),
                pypi_proxy_url=self.pypi_proxy_url.get(),
                hf_mirror_url=self.hf_mirror_url.get(),
                hf_mirror_mode=self.selected_hf_mirror.get(),
            )
            self.services.config.set(
                "version_preferences.stable_only", bool(self.stable_only_var.get())
            )
            self.services.config.set(
                "version_preferences.auto_update_deps",
                bool(self.auto_update_deps_var.get()),
            )
            self.services.config.set(
                "version_preferences.update_timeout", int(self.update_timeout_var.get())
            )
            self.services.config.save(None)
            self.config = self.services.config.get_config()
        except Exception:
            pass

    def apply_pip_proxy_settings(self):
        try:
            if getattr(self, "services", None):
                self.services.network.apply_pip_proxy_settings()
        except Exception:
            pass

    def reset_settings(self):
        try:
            self.compute_mode.set("gpu")
            self.vram_mode.set("")
            self.use_fast_mode.set(False)
            self.disable_api_nodes.set(False)
            self.disable_dynamic_vram.set(False)
            self.fast_disk.set(False)
            self.disable_pinned_memory.set(False)
            self.user_env_vars.set("")
            self.enable_cors.set(True)
            self.listen_all.set(True)
            self.custom_port.set("8188")
            self.extra_launch_args.set("")
            self.attention_mode.set("")
            self.browser_open_mode.set("default")
            self.custom_browser_path.set("")
            self.selected_hf_mirror.set("hf-mirror")
            self.hf_mirror_url.set("https://hf-mirror.com")
            self.pypi_proxy_mode.set("aliyun")
            self.pypi_proxy_mode_ui.set("阿里云")
            self.pypi_proxy_url.set("https://mirrors.aliyun.com/pypi/simple/")
            self.version_manager.proxy_mode_var.set("none")
            self.version_manager.proxy_mode_ui_var.set("不使用")
            self.version_manager.proxy_url_var.set("")
            self.save_config()
            self.apply_pip_proxy_settings()
        except Exception:
            pass

    def _upgrade_latest(self, stable_only: bool):
        try:
            self.start_update(stable_only)
        except Exception:
            pass

    def start_update(self, stable_only: bool, on_done=None):
        try:
            if getattr(self, "_update_running", False):
                return
            self._update_running = True
        except Exception:
            pass

        # 如果用户没有勾选“同时更新依赖库”，提醒他一下并让他决定是否继续。
        # 他选择取消时要恢复按钮状态并返回，不走下面的流程。
        try:
            deps_var = getattr(self, "auto_update_deps_var", None)
            if deps_var is not None and not _confirm_deps_or_warn(self, deps_var):
                try:
                    self._update_running = False
                except Exception:
                    pass
                if on_done:
                    try:
                        on_done()
                    except Exception:
                        pass
                return
        except Exception:
            # 检查本身出问题不能拦住用户
            pass

        try:
            import threading
        except Exception:
            threading = None

        # 创建并显示进度弹窗
        try:
            from ui_qt.widgets.progress_dialog import ProgressDialog

            # 注册后台任务(让“后台运行”按钮可用,任务面板能看到进度)
            registry = getattr(self, "_bg_task_registry", None)
            # 任务标题明确说出在更新哪个仓库 (默认 Comfy-Org/ComfyUI) + 走哪条代理. 代理描述
            # 复用 _after_update 调调后, 现在跨设备 + 代理模式 (将来调 switch retry 按钮
            # 进一步会复用同一个工具). 同时调用 ensure_proxy_url(
            # setup_git_proxy_env 让后续 git fetch 能用代理.
            _upd_proxy_desc = describe_git_proxy(getattr(self, "config", None))
            try:
                _upd_origin_url = self.services.version._origin_repo()[0] if hasattr(self.services, "version") else None  # type: ignore
            except Exception:
                _upd_origin_url = None
            _upd_origin_short = "Comfy-Org/ComfyUI"
            if _upd_origin_url and "github.com" in _upd_origin_url:
                parts = _upd_origin_url.rstrip("/").rstrip(".git").split("github.com/")
                if len(parts) > 1:
                    _upd_origin_short = parts[-1]
            _upd_task_title = tr("qt_app.update_comfyui_core", _upd_origin_short=_upd_origin_short, _upd_proxy_desc=_upd_proxy_desc)
            task_id = registry.register(_upd_task_title) if registry else None

            pd = ProgressDialog(
                self,
                title=_upd_task_title,
                theme_manager=getattr(self, "theme_manager", None),
                show_cancel=True,
                show_background=True,
            )
            if registry and task_id:
                registry.set_dialog(task_id, pd)
                registry.update(task_id, status=tr("qt_app.checking_for_updates"))

            def _on_background():
                # 同步注册表:面板上能看到状态变化
                if registry and task_id:
                    try:
                        registry.update(task_id, status=tr("qt_app.running_in_the_background"))
                    except Exception:
                        pass
                # 弹窗本身保持显示(_apply_progress 会跳过 UI 更新),
                # 用户点“取消”能直接终止

            pd.set_background_callback(_on_background)

            pd.set_status(tr("qt_app.checking_for_updates"))

            # 设置取消回调：恢复按钮状态并终止后台 git 进程
            def _on_cancel():
                try:
                    self._update_running = False
                except Exception:
                    pass
                # 请求 version service 取消当前 git 操作
                try:
                    self.services.version.request_cancel()
                except Exception:
                    pass
                # worker 的取消路径（pd.is_cancelled() 检查处）会提前 return，
                # 走不到 _finish 的注册表收尾；不在这里摘掉的话，任务面板
                # 「进行中」会永久残留这个已取消的任务（取消后再次更新，
                # 旧任务还挂在列表里）。
                if registry and task_id:
                    try:
                        registry.update(task_id, status=tr("common.canceled"))
                    except Exception:
                        pass
                    try:
                        registry.remove(task_id)
                    except Exception:
                        pass
                # 调用 on_done 回调恢复按钮
                if on_done:
                    try:
                        on_done()
                    except Exception:
                        pass

            pd.set_cancel_callback(_on_cancel)

            pd.show()
            # 强制刷新以显示弹窗
            QtWidgets.QApplication.processEvents()
        except Exception:
            pd = None

        # 获取超时时间
        timeout_seconds = 120
        try:
            timeout_seconds = int(self.update_timeout_var.get())
        except Exception:
            pass

        def _worker():
            core_res = None
            req_res = None
            # 内核更新失败（任何原因）时置 True，跳过 2-4 步。
            skip_rest = False

            # 重置取消状态
            try:
                self.services.version.reset_cancel()
            except Exception:
                pass

            # 进度回调函数：接受 (text, percent) 两个参数
            # percent 为 None 表示息式 (脉冲)，0-100 切换到确定进度条
            def on_progress(status, percent=None):
                if pd and not pd.is_cancelled():
                    self.ui_post(lambda s=status, p=percent: _apply_progress(s, p))

            def _apply_progress(text, percent):
                if pd is None or pd.is_cancelled():
                    return
                # 后台模式:只更新注册表(面板看得到),不动弹窗 UI
                if pd.is_backgrounded():
                    if registry and task_id:
                        try:
                            registry.update(
                                task_id,
                                status=text,
                                progress=(percent, 100) if percent is not None else None,
                            )
                        except Exception:
                            pass
                    return
                try:
                    pd.set_status(text)
                    pd.set_progress(percent if percent is not None else None)
                except Exception:
                    pass
                # 弹窗可见时也同步注册表,这样点“后台运行”时面板已经有最新状态
                if registry and task_id:
                    try:
                        registry.update(
                            task_id,
                            status=text,
                            progress=(percent, 100) if percent is not None else None,
                        )
                    except Exception:
                        pass

            try:
                # 检查是否已取消
                if pd and pd.is_cancelled():
                    core_res = {"component": "core", "error": tr("common.canceled_by_user")}
                    return

                # 1. 更新内核（带超时）
                on_progress(tr("qt_app.updating_comfyui_core_via", _upd_origin_short=_upd_origin_short, _upd_proxy_desc=_upd_proxy_desc))

                logger = getattr(self, "logger", None)
                if logger:
                    logger.info("开始更新内核，超时设置: %s秒", timeout_seconds)

                try:
                    import concurrent.futures

                    with concurrent.futures.ThreadPoolExecutor(
                        max_workers=1
                    ) as executor:
                        future = executor.submit(
                            self.services.version.upgrade_latest,
                            stable_only,
                            on_progress,  # 传递进度回调
                        )
                        try:
                            core_res = future.result(timeout=timeout_seconds)
                            if logger:
                                logger.info("内核更新完成: %s", str(core_res))
                        except concurrent.futures.TimeoutError:
                            if logger:
                                logger.warning("内核更新超时（%s秒）", timeout_seconds)
                            core_res = {
                                "component": "core",
                                "error": tr("qt_app.update_timed_out_s", timeout_seconds=timeout_seconds),
                            }
                            # future.cancel() 对已经在跑的任务无效，worker 会继续跑完内层 git
                            # （30+60+120s），而 with 退出时 shutdown(wait=True) 会让本线程
                            # 一直等下去，最终成功的结果也拿不到。必须走 request_cancel()
                            # 杀掉它记下的那个 git Popen，让 worker 尽快返回。
                            try:
                                self.services.version.request_cancel()
                            except Exception:
                                pass
                            # 兜底：万一 cancel 失败，至少别再排队
                            try:
                                future.cancel()
                            except Exception:
                                pass
                except Exception as e:
                    if logger:
                        logger.error("内核更新异常: %s", str(e))
                    core_res = {"component": "core", "error": str(e)}

                # 检查是否已取消
                if pd and pd.is_cancelled():
                    if core_res is None:
                        core_res = {"component": "core", "error": tr("common.canceled_by_user")}
                    return


                # 内核更新失败（任何原因）：跳过依赖 / 前端 / 模板更新。
                # 这些步骤要么共用同一棵 git 工作树，要么依赖同一个上游，
                # core 失败时几乎一定跟着失败，继续跑只会浪费时间、
                # 污染日志和摘要。只有 LOCAL_MODIFICATIONS 会在 _finish 里
                # 额外弹一个带“强制更新”按钮的对话框。
                if isinstance(core_res, dict) and core_res.get("error"):
                    skip_rest = True

                if not skip_rest:
                    # 2. 更新依赖
                    on_progress(tr("qt_app.syncing_dependencies_requirements"))
                    try:
                        if hasattr(self, "auto_update_deps_var") and bool(
                            self.auto_update_deps_var.get()
                        ):
                            req_res = self.services.update.sync_requirements_files(on_progress=on_progress)
                    except Exception as e:
                        req_res = {"component": "requirements", "error": str(e)}

                    # 检查是否已取消
                    if pd and pd.is_cancelled():
                        return

                    # 3. 更新前端和模板库（仅当没有同步依赖库时才需要单独更新）
                    # 如果同步了依赖库（upgrade=True），前端包和模板库已经随依赖一起更新了
                    deps_synced = hasattr(self, "auto_update_deps_var") and bool(
                        self.auto_update_deps_var.get()
                    )
                    if not deps_synced:
                        if self.update_frontend_var.get():
                            on_progress(tr("qt_app.updating_frontend_comfyui_frontend"))
                            try:
                                self.services.update.update_frontend(False)
                            except Exception:
                                pass

                        if self.update_template_var.get():
                            on_progress(tr("qt_app.updating_templates_comfyui_workflow_templates"))
                            try:
                                self.services.update.update_templates(False)
                            except Exception:
                                pass

                    on_progress(tr("common.update_complete"))

                try:
                    if getattr(self, "logger", None):
                        self.logger.info(
                            "更新结果 core=%s requirements=%s",
                            str(core_res),
                            str(req_res),
                        )
                        if isinstance(core_res, dict) and core_res.get("error"):
                            self.logger.warning(
                                "内核更新失败: %s", str(core_res.get("error"))
                            )
                except Exception:
                    pass
            except Exception as e:
                # 确保异常时也有结果
                if core_res is None:
                    core_res = {"component": "core", "error": str(e)}
                try:
                    if getattr(self, "logger", None):
                        self.logger.error("更新过程异常: %s", str(e))
                except Exception:
                    pass

            def _finish():
                # 强制更新接管后续流程时设为 True，跳过 finally 里的
                # _update_running / on_done 恢复（由 _force_update 自己负责），
                # 否则按钮会被提前恢复、用户可再次点“更新”导致并发。
                offered_force_update = False
                # 后台任务收尾:先根据 core_res 状态打标签,
                # 再 mark_complete 弹完成态(后台模式下由面板呈现)。
                try:
                    _ok = bool(core_res) and not (isinstance(core_res, dict) and core_res.get("error"))
                    if registry and task_id:
                        try:
                            registry.complete(task_id, error=not _ok)
                        except Exception:
                            pass
                    if pd:
                        try:
                            _label = tr("qt_app.update_complete") if _ok else tr("qt_app.update_finished_with_errors")
                            pd.mark_complete(_label)
                        except Exception:
                            pass
                except Exception:
                    pass
                try:
                    # 关闭进度弹窗
                    try:
                        if pd:
                            pd.close()
                    except Exception as e:
                        try:
                            if getattr(self, "logger", None):
                                self.logger.warning("关闭进度弹窗失败: %s", e)
                        except Exception:
                            pass

                    summary = _format_update_summary(core_res, req_res)
                    try:
                        if getattr(self, "logger", None):
                            self.logger.info("更新摘要:\n%s", summary)
                    except Exception:
                        pass

                    # 把每个弹窗的 try/except 拆开，弹窗故障不能掩盖其他弹窗。
                    if isinstance(core_res, dict) and core_res.get("error"):
                        # 本地有未提交修改导致更新失败：先尝试弹带“强制更新”的对话框。
                        if core_res.get("error_code") == "LOCAL_MODIFICATIONS":
                            try:
                                offered_force_update = bool(
                                    _offer_force_update(
                                        self, core_res, summary, stable_only, on_done
                                    )
                                )
                            except Exception as e:
                                try:
                                    if getattr(self, "logger", None):
                                        self.logger.error(
                                            "强制更新对话框失败: %s", e, exc_info=True,
                                        )
                                except Exception:
                                    pass
                                offered_force_update = False
                        # 不论强制更新弹窗结果如何（除非用户主动选），
                        # 都额外弹一个普通“更新失败”提示，让用户看到具体原因。
                        if not offered_force_update:
                            try:
                                from ui_qt.widgets.dialog_helper import DialogHelper
                                # 更新摘要可能包含黑名单 / 失败 / 提示，
                                # 需要足够宽度让“自动跳过”单行能容下多个包名。
                                DialogHelper.show_warning(
                                    self, tr("common.update_failed"), summary, min_width=600,
                                )
                            except Exception as e:
                                try:
                                    if getattr(self, "logger", None):
                                        self.logger.error(
                                            "更新失败弹窗失败: %s", e, exc_info=True,
                                        )
                                except Exception:
                                    pass
                    else:
                        try:
                            from ui_qt.widgets.dialog_helper import DialogHelper
                            DialogHelper.show_info(
                                self, tr("common.update_complete"), summary, min_width=600,
                            )
                        except Exception as e:
                            try:
                                if getattr(self, "logger", None):
                                    self.logger.error(
                                        "更新完成弹窗失败: %s", e, exc_info=True,
                                    )
                            except Exception:
                                pass

                    # 强制更新走自己的 get_version_info 流程，本处跳过避免重复刷新。
                    if not offered_force_update:
                        try:
                            self.get_version_info("all")
                        except Exception as e:
                            try:
                                if getattr(self, "logger", None):
                                    self.logger.warning(
                                        "get_version_info 失败: %s", e,
                                    )
                            except Exception:
                                pass
                finally:
                    if not offered_force_update:
                        try:
                            self._update_running = False
                        except Exception:
                            pass
                        if on_done:
                            try:
                                on_done()
                            except Exception:
                                pass

            self.ui_post(_finish)

        try:
            if threading:
                threading.Thread(target=_worker, daemon=True).start()
            else:
                _worker()
        except Exception:
            try:
                self._update_running = False
            except Exception:
                pass

    def _force_update(self, core_res, summary, stable_only, on_done):
        """强制更新：在用户于 _offer_force_update 弹窗选“强制更新 (stash)”后接管本次更新。

        流程：弹进度 -> 工作线程跑 services.version.force_upgrade_latest(
            abort rebase -> stash -> upgrade_latest -> pop stash
        ) -> 关闭进度 -> 弹结果 -> 刷版本信息 -> 恢复按钮。

        任何异常都记日志后吞掉，绝不让强制更新流程把按钮卡在“更新中...”。
        """
        logger = getattr(self, "logger", None)
        pd = None
        try:
            from ui_qt.widgets.progress_dialog import ProgressDialog

            pd = ProgressDialog(
                self,
                title=tr("qt_app.force_updating"),
                theme_manager=getattr(self, "theme_manager", None),
                # 强制更新一旦开始不应被打断，否则 stash 可能处于中间态
                show_cancel=False,
            )
            pd.set_status(tr("qt_app.preparing_force_update"))

            def _apply_progress(text, percent):
                if pd is None:
                    return
                try:
                    pd.set_status(text)
                    pd.set_progress(percent if percent is not None else None)
                except Exception:
                    pass

            def on_progress(status, percent=None):
                try:
                    self.ui_post(
                        lambda s=status, p=percent: _apply_progress(s, p)
                    )
                except Exception:
                    _apply_progress(status, percent)

            pd.show()
            try:
                QtWidgets.QApplication.processEvents()
            except Exception:
                pass
        except Exception as e:
            try:
                if logger:
                    logger.warning("创建强制更新进度弹窗失败: %s", e)
            except Exception:
                pass
            pd = None
            # 进度弹窗建不出来也允许后续逻辑跑（on_progress 退化为 no-op）
            def on_progress(status, percent=None):
                return

        def _show_result_on_ui(force_res):
            """回到主线程关进度、弹结果、刷版本、恢复按钮。"""
            try:
                if pd:
                    pd.close()
            except Exception:
                pass
            try:
                from ui_qt.widgets.dialog_helper import DialogHelper

                if isinstance(force_res, dict) and force_res.get("error"):
                    content_lines = [tr("qt_app.error", value1=force_res.get('error'))]
                    if force_res.get("error_code"):
                        content_lines.append(
                            tr("qt_app.error_code", value1=force_res.get('error_code'))
                        )
                    if force_res.get("stash_remaining"):
                        stash_ref = force_res.get("stash_ref") or "stash@{0}"
                        content_lines.append(
                            tr("qt_app.local_changes_saved_in_run_git", stash_ref=stash_ref)
                        )
                    try:
                        DialogHelper.show_warning(
                            self,
                            tr("qt_app.force_update_failed"),
                            "\n".join(content_lines),
                            min_width=600,
                        )
                    except Exception as e:
                        try:
                            if logger:
                                logger.error(
                                    "强制更新失败弹窗失败: %s", e, exc_info=True,
                                )
                        except Exception:
                            pass
                else:
                    content_lines = [tr("qt_app.force_update_complete")]
                    if isinstance(force_res, dict) and force_res.get("stash_remaining"):
                        stash_ref = force_res.get("stash_ref") or "stash@{0}"
                        content_lines.append(
                            tr("qt_app.local_changes_saved_in_run_git_2", stash_ref=stash_ref)
                        )
                    try:
                        DialogHelper.show_info(
                            self,
                            tr("qt_app.force_update_complete_2"),
                            "\n".join(content_lines),
                            min_width=600,
                        )
                    except Exception as e:
                        try:
                            if logger:
                                logger.error(
                                    "强制更新完成弹窗失败: %s", e, exc_info=True,
                                )
                        except Exception:
                            pass
            except Exception as e:
                try:
                    if logger:
                        logger.error("强制更新结果处理失败: %s", e, exc_info=True)
                except Exception:
                    pass
            try:
                self.get_version_info("all")
            except Exception:
                pass
            try:
                self._update_running = False
            except Exception:
                pass
            if on_done:
                try:
                    on_done()
                except Exception:
                    pass

        def _worker():
            force_res = None
            try:
                force_res = self.services.version.force_upgrade_latest(
                    stable_only=stable_only, on_progress=on_progress,
                )
            except Exception as e:
                try:
                    if logger:
                        logger.error(
                            "force_upgrade_latest 异常: %s", e, exc_info=True,
                        )
                except Exception:
                    pass
                force_res = {"component": "core", "error": str(e)}
            try:
                self.ui_post(lambda: _show_result_on_ui(force_res))
            except Exception:
                # ui_post 失败时退化为同步调用，避免按钮永远卡住
                _show_result_on_ui(force_res)

        try:
            import threading
            threading.Thread(target=_worker, daemon=True).start()
        except Exception as e:
            try:
                if logger:
                    logger.error(
                        "启动强制更新线程失败，回退到同步执行: %s", e, exc_info=True,
                    )
            except Exception:
                pass
            _worker()

    def open_root_dir(self):
        from utils.ui_actions import open_root_dir as _a

        _a(self)

    def open_logs_dir(self):
        from utils.ui_actions import open_logs_file as _a

        _a(self)

    def open_launcher_log(self):
        from utils.ui_actions import open_launcher_log as _a

        _a(self)

    def open_input_dir(self):
        from utils.ui_actions import open_input_dir as _a

        _a(self)

    def open_output_dir(self):
        from utils.ui_actions import open_output_dir as _a

        _a(self)

    def open_plugins_dir(self):
        from utils.ui_actions import open_plugins_dir as _a

        _a(self)

    def open_workflows_dir(self):
        from utils.ui_actions import open_workflows_dir as _a

        _a(self)

    def open_comfyui_web(self):
        from utils.ui_actions import open_web

        open_web(self)

    def _apply_comfyui_running_ui(self, running: bool) -> None:
        """把 ComfyUI 运行状态同步到大按钮与托盘；拖动窗口期间推迟到释放后。"""
        if getattr(self, "_in_size_move", False):
            self._pending_running_ui = running
            return
        self._do_apply_comfyui_running_ui(running)

    def _do_apply_comfyui_running_ui(self, running: bool) -> None:
        state = "running" if running else "idle"
        btn = self.big_btn
        if btn._state != state:
            btn.set_state(state)
        if running:
            btn.set_display(tr("common.running_2"), tr("common.click_to_stop"))
        else:
            btn.set_display(tr("launch.start"))
        tray = getattr(self, "_tray", None)
        if tray is not None and tray.available:
            tray.update_comfyui_status(running)

    def _flush_pending_ui_after_move(self) -> None:
        pending = getattr(self, "_pending_running_ui", None)
        if pending is None:
            return
        self._pending_running_ui = None
        self._do_apply_comfyui_running_ui(pending)

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0231:  # WM_ENTERSIZEMOVE
                    self._in_size_move = True
                elif msg.message == 0x0232:  # WM_EXITSIZEMOVE
                    self._in_size_move = False
                    self._flush_pending_ui_after_move()
                    if self._screen_refresh_pending:
                        self._on_screen_changed()
                elif is_display_change(msg.message, msg.wParam):
                    self._on_screen_changed()
                elif msg.message == 0x0006 and (msg.wParam & 0xFFFF):  # WM_ACTIVATE
                    # 有些显示器断电后仍保持连接，Windows 不一定报告屏幕变化。
                    # 等 Qt 处理完激活消息后再同步画布，不重设主题或窗口尺寸。
                    timer = getattr(self, "_surface_timer", None)
                    if timer is not None and not timer.isActive():
                        timer.start(250)
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def _is_comfyui_running(self) -> bool:
        pm = getattr(self, "process_manager", None)
        try:
            if (
                pm
                and getattr(pm, "comfyui_process", None)
                and pm.comfyui_process.poll() is None
            ):
                return True
        except Exception:
            pass
        try:
            if pm and hasattr(pm, "_is_http_reachable"):
                return pm._is_http_reachable()
        except Exception:
            pass
        try:
            from core.probe import is_http_reachable

            return is_http_reachable(self)
        except Exception:
            return False

    def _stop_webui_sync(self) -> bool:
        """同步停止 WebUI 工作台 (阻塞到进程退出). 幂等: 未跑返 True.

        关闭启动器 ("停止 ComfyUI 并退出") 时调用: 工作台依赖 ComfyUI 后台,
        ComfyUI 停了工作台没意义, 必须一起停. 用 WebuiProcessManager.stop_webui
        (靠 pidfile + taskkill, 不依赖页面 _pm 是否持有 Popen 句柄).
        """
        try:
            from core.webui_process_manager import WebuiProcessManager

            pm = WebuiProcessManager(self)
            res = pm.stop_webui(timeout=8) or {}
            ok = bool(res.get("ok"))
            try:
                if self.logger:
                    self.logger.info("退出时停止 WebUI 工作台: ok=%s", ok)
            except Exception:
                pass
            return ok
        except Exception as e:
            try:
                if self.logger:
                    self.logger.warning("退出时停止 WebUI 工作台失败: %s", e)
            except Exception:
                pass
            return False

    def _stop_companion_services_sync(self) -> bool:
        """同步停止伴生服务 (openjutsu 等, 新框架侧). 幂等: 没在跑返 True.

        退出停服链的第一环: openjutsu → webui → ComfyUI (依赖方先走).
        对老用户 (无 openjutsu 的环境) 是纯 no-op —— CompanionServiceManager
        构造 + is_running 读 pidstore (文件不存在即返), 无端口扫描无进程探测.
        """
        try:
            from core.companion.spec import BUILTIN_SERVICES
            from core.companion.manager import CompanionServiceManager
            for spec in BUILTIN_SERVICES.values():
                if spec.runtime == "webui-legacy":
                    continue
                try:
                    m = CompanionServiceManager(self, spec.id)
                    if m.is_running():
                        m.stop()
                except Exception as e:
                    try:
                        if self.logger:
                            self.logger.warning("退出时停止伴生服务 %s 失败: %s", spec.id, e)
                    except Exception:
                        pass
            return True
        except Exception as e:
            try:
                if self.logger:
                    self.logger.warning("退出时停止伴生服务失败: %s", e)
            except Exception:
                pass
            return False

    def _stop_comfyui_and_webui_on_exit(self) -> None:
        """关闭启动器时同步停止 ComfyUI + 伴生服务 + WebUI 工作台.

        "停止 ComfyUI 并退出" 语义 (托盘菜单 / 主窗口 X 选"停止并退出") 的统一入口:
        先停依赖方 (openjutsu → webui), 再停 ComfyUI (被依赖方), 顺序避免
        依赖方在 ComfyUI 已死后还尝试通信. 全部幂等, 任一失败不阻断退出.
        """
        # 0. 先停伴生服务 (openjutsu, 依赖 ComfyUI + webui 平级)
        self._stop_companion_services_sync()
        # 1. 先停工作台 (它依赖 ComfyUI, 先停依赖方)
        self._stop_webui_sync()
        # （2026-10 优化：不再刷新工作台页状态——两个调用方都是退出路径，
        # 应用马上就没了，页面刷新是纯浪费且白建一个 WebuiProcessManager。）
        # 2. 再停 ComfyUI
        try:
            pm = getattr(self, "process_manager", None)
            if pm and hasattr(pm, "stop_comfyui_sync"):
                pm.stop_comfyui_sync()
        except Exception as e:
            try:
                if self.logger:
                    self.logger.warning("退出时停止 ComfyUI 失败: %s", e)
            except Exception:
                pass

    # ==================== DPI 缩放 ====================
    # 设计要点（避免历史上的卡顿）：
    # - scale 只随屏幕 DPI / 用户 ui_settings.ui_scale 变化，绝不监听 resizeEvent。
    # - 多显示器切换（screenChanged）用 250ms 单次 QTimer 防抖，避免拖过边界时连续重算。
    # - 实际重排用 setUpdatesEnabled(False/True) 包裹，且 set_scale 无变化时早退。

    def _compute_current_scale(self) -> float:
        """根据当前所在屏幕 + config 的 ui_scale 解析缩放系数。"""
        try:
            screen = (
                self.windowHandle().screen()
                if self.windowHandle()
                else QtWidgets.QApplication.primaryScreen()
            )
        except Exception:
            screen = QtWidgets.QApplication.primaryScreen()
        try:
            dpi = screen.logicalDotsPerInch() if screen else 96.0
        except Exception:
            dpi = 96.0
        try:
            return resolve_ui_scale(self.config, dpi)
        except Exception:
            return 1.0

    def showEvent(self, event):
        """窗口首次显示时连接 screenChanged（QWindow 信号，窗口 realize 后才有）。"""
        super().showEvent(event)
        self._update_native_titlebar()
        try:
            wh = self.windowHandle()
            if wh and not getattr(self, "_screen_changed_connected", False):
                # 单次触发型防抖定时器：拖动跨显示器时会连续触发 screenChanged，
                # 停下后只重算一次。
                self._screen_changed_timer = QtCore.QTimer(self)
                self._screen_changed_timer.setSingleShot(True)
                self._screen_changed_timer.setInterval(250)
                self._screen_changed_timer.timeout.connect(self._apply_screen_change)
                wh.screenChanged.connect(self._on_screen_changed)
                app = QtWidgets.QApplication.instance()
                app.screenAdded.connect(self._on_screen_changed)
                app.screenRemoved.connect(self._on_screen_changed)
                app.primaryScreenChanged.connect(self._on_screen_changed)
                self._screen_changed_connected = True
                if app.platformName() == "windows":
                    self._surface_timer = QtCore.QTimer(self)
                    self._surface_timer.setSingleShot(True)
                    self._surface_timer.timeout.connect(self._refresh_display_surface)
                    # 重新接入的显示器可能在最后一条电源通知很久后才可用。
                    # 只核对窗口归属和比例，正常情况下不重绘、不改布局。
                    self._display_watchdog = QtCore.QTimer(self)
                    self._display_watchdog.timeout.connect(self._check_display)
                    self._display_watchdog.start(3000)
                    watch_display_power(wh)
            if self._screen_refresh_pending:
                self._on_screen_changed()
        except Exception:
            if getattr(self, "logger", None):
                self.logger.info("注册屏幕变化通知失败", exc_info=True)

    def _update_native_titlebar(self):
        if QtWidgets.QApplication.platformName() == 'windows':
            set_titlebar_theme(int(self.winId()), getattr(self, '_theme_value', 'dark') != 'light')

    def _on_screen_changed(self):
        """合并切屏、显示器重连、唤醒时连续到达的通知。"""
        timer = getattr(self, "_screen_changed_timer", None)
        if timer is not None:
            timer.start()
        else:
            self._screen_refresh_pending = True

    def _apply_screen_change(self):
        """缩放变化时重排，显示器重新连接时即使缩放不变也要整窗重绘。"""
        if not getattr(self, "theme_manager", None) or getattr(self, "_shutting_down", False):
            return
        if not self.isVisible() or self.isMinimized() or self._in_size_move:
            self._screen_refresh_pending = True
            return
        self._screen_refresh_pending = False
        try:
            new_scale = self._compute_current_scale()
        except Exception:
            # scale 算不出来仍要刷 backing store（screenChanged 已发生）。
            new_scale = getattr(self, "_scale", 1.0)

        old_scale = getattr(self, "_scale", 1.0)
        need_repolish = abs(new_scale - old_scale) >= 1e-3
        if need_repolish:
            if getattr(self, "logger", None):
                self.logger.info(
                    "检测到屏幕 DPI 变化，重算 UI 缩放: %.3f → %.3f",
                    old_scale,
                    new_scale,
                )
            self._scale = new_scale
            self.setUpdatesEnabled(False)
            try:
                # set_scale 内部会重建 ThemeStyles 并通知所有 BasePage 监听器
                # （一次受控全量 repolish，开销与切主题等价）。
                self.theme_manager.set_scale(new_scale)
                self._apply_theme(self._theme_value)
                self._apply_scaled_fixed_sizes()
                # 窗口跟随 scale 同比缩放（见 _resize_for_scale docstring）。
                self._resize_for_scale(new_scale, old_scale)
            except Exception:
                if getattr(self, "logger", None):
                    self.logger.info("应用屏幕变化失败", exc_info=True)
            finally:
                self.setUpdatesEnabled(True)

        self._refresh_display_surface()
        # Windows 可能先通知唤醒，稍后才完成显示器识别和 DPI 切换。
        if hasattr(self, "_surface_timer"):
            self._surface_timer.start(1500)
        self._update_native_titlebar()
        self.logger.info(
            "显示变化后请求整窗重绘: size=%dx%d DPR=%.2f scale=%.3f",
            self.width(), self.height(), self.devicePixelRatioF(), new_scale,
        )

    def _check_display(self):
        if (not self.isVisible() or self.isMinimized() or self._in_size_move
                or self._screen_changed_timer.isActive() or self._surface_timer.isActive()):
            return
        self._refresh_display_surface(check_only=True)

    def _refresh_display_surface(self, *, check_only=False):
        if getattr(self, "_shutting_down", False):
            return
        if not self.isVisible() or self.isMinimized() or self._in_size_move:
            self._screen_refresh_pending = True
            return
        if QtWidgets.QApplication.platformName() == "windows":
            try:
                wh = self.windowHandle()
                native = window_display(int(wh.winId())) if wh else None
                if native and wh.screen():
                    old_name = wh.screen().name()
                    old_dpr = wh.devicePixelRatio()
                    rebound = align_window_screen(wh, self.size(), native)
                    new_dpr = wh.devicePixelRatio()
                    fits = native.fits(self.size(), new_dpr)
                    state = (native.device, native.dpi, wh.screen().name(), new_dpr, fits)
                    changed = state != getattr(self, "_display_state", None)
                    if check_only and not changed and not rebound:
                        return
                    self._display_state = state
                    if changed or rebound or not fits:
                        self._display_paint_check = native
                        self.logger.info(
                            "显示器核对: Windows=%s DPI=%d client=%dx%d Qt=%s@%.2f → %s@%.2f "
                            "logical=%dx%d rebound=%s match=%s",
                            native.device, native.dpi, native.width, native.height,
                            old_name, old_dpr, wh.screen().name(), new_dpr,
                            self.width(), self.height(), rebound, fits,
                        )
                elif check_only:
                    return
                if not sync_backing_store(self) and not getattr(self, "_surface_warned", False):
                    self._surface_warned = True
                    self.logger.info("无法同步 Qt 画布尺寸，回退到普通重绘")
            except Exception:
                if not getattr(self, "_surface_error_logged", False):
                    self._surface_error_logged = True
                    self.logger.info("同步 Qt 画布尺寸失败", exc_info=True)
                if check_only:
                    return
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        native = getattr(self, "_display_paint_check", None)
        if native is None:
            return
        self._display_paint_check = None
        # 逻辑 Paint 区域铺满不代表物理画布足够大。只在屏幕状态变化后
        # 读取一次实际绘图设备，不持有它的指针，也不在绘制期间改尺寸。
        painter = QtGui.QPainter(self)
        if painter.isActive():
            try:
                device = painter.paintEngine().paintDevice()
                self.logger.info(
                    "显示画布实测: pixels=%dx%d client=%dx%d DPR=%.2f",
                    device.width(), device.height(), native.width, native.height,
                    device.devicePixelRatioF(),
                )
            except Exception:
                self.logger.debug("读取显示画布尺寸失败", exc_info=True)
            finally:
                painter.end()

    def _apply_scaled_fixed_sizes(self):
        """重算主窗口内联的 setFixedWidth 类尺寸（侧边栏宽度等）。

        与 _apply_theme 分开：theme 变更只重设样式表，固定像素尺寸需要单独再算。
        幂等：基于当前 self._scale 重新 setFixed*，多次调用结果一致。
        """
        try:
            styles = self.theme_manager.styles
        except Exception:
            return
        # 侧边栏宽度（_sidebar_expanded_width/_collapsed_width 在 _setup_ui 里是字面量，
        # 这里运行时按 scale 重算并重新 setFixedWidth）。
        # 注意：setFixedWidth 作用在 QScrollArea（_sidebar_scroll）上，不是内部 sidebar_inner。
        collapsed = getattr(self, "_sidebar_collapsed", False)
        expanded_w = styles._px(240)
        collapsed_w = styles._px(60)
        sidebar = getattr(self, "_sidebar_scroll", None)
        if sidebar is not None:
            try:
                sidebar.setFixedWidth(collapsed_w if collapsed else expanded_w)
            except Exception:
                pass
        # 折叠/展开按钮 12×60
        for attr in ("_collapse_btn", "_expand_btn"):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    btn.setFixedSize(styles._px(12), styles._px(60))
                except Exception:
                    pass
        # 主窗口最小尺寸跟随 scale（切 scale 时重设，配合 _resize_for_scale
        # 让窗口能同比缩小，不再「只放大不缩小」）。
        try:
            self.setMinimumSize(styles._px(960), styles._px(640))
        except Exception:
            pass

    def _resize_for_scale(self, new_scale, old_scale):
        """ui_scale / 系统 DPI 变化时，主窗口按 new/old 比例缩放。

        反转历史上「窗口只放大不缩小」的决策：scale<1 时窗口也同比缩小，
        这样内容（控件/字号随 _px/_pt 缩）和容器（窗口/GroupBox）同步缩，
        避免小 scale 下内容缩了但窗口没缩、缩出来的空间全变成右侧留白
        （用户反馈环境配置区「黑条比文本框长」）。

        用 new/old 比例而非固定基准：保留用户手动调过的窗口大小偏好
        （1500 宽 @100% → 1125 @75%），无需额外持久化基准尺寸。
        """
        try:
            if not old_scale or old_scale <= 0 or new_scale <= 0:
                return
            ratio = new_scale / old_scale
            if abs(ratio - 1.0) < 1e-3:
                return
            min_w = max(1, self.minimumSize().width())
            min_h = max(1, self.minimumSize().height())
            new_w = max(min_w, round(self.width() * ratio))
            new_h = max(min_h, round(self.height() * ratio))
            screen = QtWidgets.QApplication.primaryScreen()
            if screen is not None:
                avail = screen.availableGeometry()
                new_w = min(new_w, avail.width() - 40)
                new_h = min(new_h, avail.height() - 80)
            self.resize(new_w, new_h)
        except Exception:
            if getattr(self, "logger", None):
                self.logger.info("_resize_for_scale 失败", exc_info=True)

    def closeEvent(self, event):
        """主窗口关闭事件。

        分三种进入场景：
        1. 从托盘菜单退出 -> 直接走完整退出流程（不弹对话框）
        2. 从主窗口点 X -> 根据 ui_settings 中的选项：
           a. 如果 ask_every_time=True，弹出“最小化到托盘 / 退出 / 取消”对话框（可记住）
           b. 如果 ask_every_time=False，直接按 minimize_to_tray_on_close 执行
        3. 选择“退出”且 ComfyUI 运行中 -> 弹出原有的 3 选项对话框
        """
        logger = getattr(self, "logger", None)
        try:
            if logger:
                logger.info("closeEvent 触发")
        except Exception:
            pass

        # ---- 场景 1a: 从托盘菜单退出（保留 ComfyUI）----
        if getattr(self, "_tray_quit_requested", False):
            self._begin_visual_exit()
            # ComfyUI 如果未跑, WebUI 工作台留着是孤儿进程, 自动关掉.
            # 保留 ComfyUI 不等于保留 WebUI, 后者依赖前者后台.
            try:
                stop_orphan_webui(self)
            except Exception:
                pass
            # requires_comfyui 的伴生服务 (openjutsu) 同理: ComfyUI 没跑就是孤儿.
            try:
                stop_orphan_companions(self)
            except Exception:
                pass
            self._perform_shutdown(event)
            return

        # ---- 场景 1b: 从托盘菜单退出并关闭 ComfyUI ----
        if getattr(self, "_tray_quit_and_stop_requested", False):
            self._begin_visual_exit()
            # 停 ComfyUI + WebUI 工作台 (工作台依赖 ComfyUI, 一起停).
            self._stop_comfyui_and_webui_on_exit()
            self._perform_shutdown(event)
            return

        # ---- 场景 2: 从主窗口点 X ----
        action = self._resolve_close_action()
        if action == "minimize":
            # 不退出，隐藏主窗口。进程保持运行，托盘接管。
            try:
                event.ignore()
            except Exception:
                pass
            try:
                self.hide()
            except Exception:
                pass
            try:
                if getattr(self, "_tray", None) and self._tray.available:
                    self._tray.show_first_time_hint()
            except Exception:
                pass
            try:
                if logger:
                    logger.info("主窗口已最小化到系统托盘")
            except Exception:
                pass
            return
        if action == "cancel":
            try:
                event.ignore()
            except Exception:
                pass
            return

        # ---- 场景 3: 退出，但 ComfyUI 运行中，需问你怎么退 ----
        try:
            if self._is_comfyui_running():
                idx = self._prompt_comfyui_exit_mode()
                if idx == 0:  # 取消
                    try:
                        event.ignore()
                    except Exception:
                        pass
                    return
                # 用户已确认退出：先撤可见面再跑停服链（见 _begin_visual_exit）
                self._begin_visual_exit()
                if idx == 2:  # 停止并退出
                    # 停 ComfyUI + WebUI 工作台 (工作台依赖 ComfyUI, 一起停).
                    self._stop_comfyui_and_webui_on_exit()
                if idx == 1:  # 仅退出启动器
                    # 仅退出不动 ComfyUI; 但如果 ComfyUI 未跑, WebUI 工作台是孤儿,
                    # 需要自动关掉避免僵尸. 如果 ComfyUI 在跑, 保留 WebUI (用户明确选了保留).
                    try:
                        stop_orphan_webui(self)
                    except Exception:
                        pass
                    # 伴生服务 (openjutsu) 同语义: ComfyUI 未跑 → 孤儿, 自动关.
                    try:
                        stop_orphan_companions(self)
                    except Exception:
                        pass
        except Exception:
            pass

        self._perform_shutdown(event)

    def _resolve_close_action(self):
        """根据配置 + 交互得出“最小化 / 退出 / 取消”中的一个。"""
        logger = getattr(self, "logger", None)
        try:
            ui = self.config.get("ui_settings", {}) if isinstance(self.config, dict) else {}
        except Exception:
            ui = {}
        ask = bool(ui.get("minimize_to_tray_ask_every_time", True))
        minimize_default = bool(ui.get("minimize_to_tray_on_close", False))
        tray_available = bool(getattr(self, "_tray", None) and self._tray.available)

        if not ask:
            # 不弹对话框，直接按上次选择执行
            if minimize_default and tray_available:
                return "minimize"
            return "quit"

        # 交互式对话框
        try:
            from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog
        except Exception:
            return "quit"

        if not tray_available:
            # 托盘不可用，只给退出选项
            dlg = CustomConfirmDialog(
                parent=self,
                title=tr("qt_app.close_main_window"),
                content=tr("qt_app.no_system_tray_is_available_closing"),
                buttons=[
                    {"text": tr("common.cancel"), "role": "normal"},
                    {"text": tr("common.exit_launcher"), "role": "destructive"},
                ],
                default_index=1,
                theme_manager=getattr(self, "theme_manager", None),
            )
            if dlg.exec_() == QtWidgets.QDialog.Accepted and dlg.get_result() == 1:
                return "quit"
            return "cancel"

        # 托盘可用：三选项 + 记住勾选
        dlg = CustomConfirmDialog(
            parent=self,
            title=tr("qt_app.close_main_window"),
            content=(
                tr("qt_app.how_should_the_window_close_minimize")
            ),
            buttons=[
                {"text": tr("common.cancel"), "role": "normal"},
                {"text": tr("qt_app.minimize_to_tray"), "role": "primary"},
                {"text": tr("common.exit_launcher"), "role": "destructive"},
            ],
            # 弹窗 = 强制用户做一次明确选择：默认焦点放在「取消」上。
            # 之前默认到 1/2 会让 Enter 直接最小化或退出启动器，违反「每次都提醒」的语义。
            default_index=0,
            theme_manager=getattr(self, "theme_manager", None),
            remember_checkbox_text=tr("qt_app.remember_my_choice"),
            remember_checked=minimize_default,
        )
        if dlg.exec_() != QtWidgets.QDialog.Accepted:
            return "cancel"
        idx = dlg.get_result()
        if idx is None:
            return "cancel"

        remember = dlg.is_remember_checked()
        try:
            if logger:
                logger.info(
                    "关闭确认选项: idx=%s remember=%s", idx, remember
                )
        except Exception:
            pass

        if remember:
            try:
                if isinstance(self.config, dict):
                    ui2 = self.config.setdefault("ui_settings", {})
                else:
                    self.config = {}
                    ui2 = self.config.setdefault("ui_settings", {})
                ui2["minimize_to_tray_ask_every_time"] = False
                ui2["minimize_to_tray_on_close"] = (idx == 1)
                if hasattr(self, "services") and getattr(self.services, "config", None):
                    try:
                        self.services.config.save(self.config)
                    except Exception:
                        pass
            except Exception:
                pass

        if idx == 1:
            return "minimize"
        if idx == 2:
            return "quit"
        return "cancel"

    def _prompt_comfyui_exit_mode(self):
        """当选择退出但 ComfyUI 仍在运行时，弹原有的 3 选项对话框。返回 idx。"""
        try:
            from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

            dlg = CustomConfirmDialog(
                self,
                title=tr("qt_app.confirm_exit"),
                content=(
                    tr("qt_app.comfyui_is_running_stop_it_before")
                ),
                buttons=[
                    {"text": tr("common.cancel"), "role": "normal"},
                    {"text": tr("qt_app.exit_launcher_only"), "role": "normal"},
                    {"text": tr("qt_app.stop_and_exit"), "role": "destructive"},
                ],
                default_index=2,
                theme_manager=getattr(self, "theme_manager", None),
            )
            if dlg.exec_() == QtWidgets.QDialog.Accepted:
                return dlg.get_result() or 0
        except Exception:
            pass
        return 0

    def _prompt_plugin_force_update(self, names):
        """正常更新后仍有插件落后 → 直接强制更新（git 强拉 / CNR 重装），不弹确认。

        过去弹「是否强制更新？」的确认框，但用户反馈：这些插件本来就是「正常更新没
        搞定才被提出来」的，再让他点一次确认只是徒增困惑（issue #107）。而且 CNR 插件
        强制更新会替换整个插件目录，如果用户手动改过，弹窗文案解释不清反而更让人
        莫名其妙（以为自己的改动还在/丢了）。所以改为：静默执行强制更新，结果在
        进度弹窗/结果提示里说清楚——CNR 插件目录已用 registry 官方版替换，本地手动
        改动不再保留。

        两种强制更新语义（都保留在结果文案里，用户看得到）：
        - git 插件：git stash 本地改动 → git pull --ff-only（改动保留，冲突有告警）
        - CNR 插件：从 registry 重装最新版（目录被替换，手动改动丢失）
        """
        try:
            if not names:
                return
            # 漏 1 meta-review：调 _do_plugin_force_update 走共用编排器（有进度弹窗 +
            # 后台任务 + 成功失败提示），不再调 apply_force_update（静默无反馈）。
            self._do_plugin_force_update(list(names))
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件强制更新触发失败", exc_info=True)
            except Exception:
                pass

    def _sync_plugin_deps(self):
        """强制更新插件后，复用普通内核更新的「同步依赖库」流程。

        直接调 update_service.sync_requirements_files()——它自身按 auto_update_deps_var
        网关（_needs_consistency），与内核更新按钮完全同一套。注意：该流程只同步
        ComfyUI 内核 requirements*.txt，不含各插件自己的 requirements.txt（按既定设计）。
        """
        try:
            if hasattr(self, "services") and hasattr(self.services, "update"):
                self.services.update.sync_requirements_files()
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件强制更新后同步依赖库失败", exc_info=True)
            except Exception:
                pass

    def _prompt_plugin_uninstall(self, dir_names):
        """卸载选中插件 → 二次确认（破坏性，不可撤销）。默认「取消」。

        与 _prompt_plugin_force_update 同构：page 发 uninstall_selected_requested，
        这里弹框；同意后调 controller.apply_uninstall（它循环 svc.uninstall）。
        """
        try:
            if not dir_names:
                return
            from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

            listing = "\n".join(str(n) for n in dir_names)
            dlg = CustomConfirmDialog(
                self,
                title=tr("qt_app.confirm_uninstall"),
                content=(
                    tr("qt_app.uninstall_custom_nodes_this_permanently_deletes", value1=len(dir_names), listing=listing)
                ),
                buttons=[
                    {"text": tr("common.cancel"), "role": "normal"},
                    {"text": tr("common.uninstall"), "role": "destructive"},
                ],
                default_index=0,
                theme_manager=getattr(self, "theme_manager", None),
            )
            if dlg.exec_() == QtWidgets.QDialog.Accepted and (dlg.get_result() or 0) == 1:
                self._do_plugin_uninstall(list(dir_names))
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件卸载确认弹窗失败", exc_info=True)
            except Exception:
                pass

    def _prompt_plugin_install(self):
        """安装插件 → 弹输入框拿 git URL / CNR id，调 controller.request_install。

        用 CustomConfirmDialog 的 show_input 模式（复用主题化样式 + StyledLineEdit）。
        空输入不触发安装。
        """
        try:
            from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

            dlg = CustomConfirmDialog(
                self,
                title=tr("qt_app.install_custom_node"),
                content=tr("qt_app.enter_a_git_repository_url_or"),
                buttons=[
                    {"text": tr("common.cancel"), "role": "normal"},
                    {"text": tr("common.install"), "role": "primary"},
                ],
                default_index=1,
                theme_manager=getattr(self, "theme_manager", None),
                show_input=True,
                input_placeholder=tr("qt_app.https_github_com_or_cnr_id"),
            )
            if dlg.exec_() == QtWidgets.QDialog.Accepted and (dlg.get_result() or 0) == 1:
                spec = dlg.get_input_value()
                if spec:
                    self._do_plugin_install(spec)
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件安装输入弹窗失败", exc_info=True)
            except Exception:
                pass

    def _open_plugin_search(self):
        """打开插件搜索弹窗：从 CNR 缓存搜索，选中后走标准安装链（_do_plugin_install）。"""
        try:
            from ui_qt.widgets.plugin_search_dialog import PluginSearchDialog
            ctrl = getattr(self, "_plugin_controller", None)
            run_in_background = getattr(ctrl, "_run_in_background", None) if ctrl else None
            post_to_ui = getattr(ctrl, "_post_to_ui", None) if ctrl else None
            dlg = PluginSearchDialog(
                self,
                theme_manager=getattr(self, "theme_manager", None),
                svc=self.services.plugins,
                run_in_background=run_in_background,
                post_to_ui=post_to_ui,
            )
            if dlg.exec_() == QtWidgets.QDialog.Accepted:
                spec = dlg.get_selected_spec()
                if spec:
                    self._do_plugin_install(spec)   # 复用标准安装链（进度/取消/完成提示）
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件搜索弹窗失败", exc_info=True)
            except Exception:
                pass

    def _do_plugin_check_updates(self):
        """检查更新：带逐插件进度 + 取消 + 后台运行（注册到后台任务注册表，可找回）。"""
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or getattr(self, "_plugin_check_cancel_event", None) is not None:
            return
        from threading import Event

        cancel_event = Event()
        self._plugin_check_cancel_event = cancel_event
        registry = getattr(self, "_bg_task_registry", None)
        task_id = None
        pd = None
        try:
            from ui_qt.widgets.progress_dialog import ProgressDialog
            _chk_proxy_desc = describe_git_proxy(getattr(self, "config", None))
            _chk_task_title = tr("qt_app.check_node_updates", _chk_proxy_desc=_chk_proxy_desc)
            task_id = registry.register(_chk_task_title) if registry else None
            pd = ProgressDialog(self, title=_chk_task_title, theme_manager=getattr(self, "theme_manager", None),
                                show_cancel=True, show_background=True)
            if registry and task_id:
                registry.set_dialog(task_id, pd)  # 持有弹窗引用，供面板找回

            def cancel():
                if self._plugin_check_cancel_event is not cancel_event:
                    return
                cancel_event.set()
                if registry and task_id:
                    registry.update(task_id, status=tr("qt_app.canceling_check"))

            pd.set_cancel_callback(cancel)
            pd.set_status(tr("qt_app.loading_installed_nodes", _chk_proxy_desc=_chk_proxy_desc))
            pd.set_progress(0, maximum=0)  # 初始脉冲
            pd.show()
            QtWidgets.QApplication.processEvents()

            def on_progress(cur, total, name):
                if cancel_event.is_set():
                    return
                # 同步注册表（面板列表的进度条/状态文字靠它）
                if registry and task_id:
                    label = tr("qt_app.checking_node", cur=cur, total=total) + (f"  {name}" if name else "") if total > 0 else ""
                    registry.update(task_id, status=label, progress=(cur, total) if total > 0 else (0, 0))
                if pd.is_backgrounded():
                    return
                if total > 0:
                    pd.set_progress(cur, maximum=total)
                    plabel = tr("qt_app.checking_node", cur=cur, total=total) + (f"  {name}" if name else "")
                    pd.set_status(plabel)

            def on_done(outdated, remote_dates, error=None):
                try:
                    if cancel_event.is_set():
                        if registry and task_id:
                            registry.remove(task_id)
                        pd.close()
                        return
                    page = getattr(self, "_plugins_page", None)
                    if page is not None and not error:
                        # 只有完整检查结果才覆盖已有标记。
                        page.mark_outdated(outdated, remote_dates)
                    if error:
                        # 2026-10-04：后台线程异常也要落到完成态（此前异常 raise 出线程
                        # 被静默吞掉，弹窗永久冻在最后一格进度）
                        done_msg = tr("qt_app.check_failed_see_launcher_log", error=error)
                    else:
                        n = len(outdated)
                        n_un = int(getattr(page, "_last_unreachable", 0) or 0)
                        done_msg = (tr("qt_app.updates_available_for_nodes", n=n) if n
                                    else tr("qt_app.all_nodes_are_up_to_date"))
                        if n_un:
                            done_msg += tr("qt_app.could_not_be_checked_check_your", n_un=n_un)
                    # 关键：先把弹窗更新到完成态（progress=满 + 状态文字 + 隐藏取消按钮）。
                    # 后台模式下 on_progress 跳过了弹窗 UI，不更新到这里，restore 找回时会看到
                    # 进度停在中途、与面板「已完成」不一致。mark_complete 还会隐藏取消按钮
                    # （已完成的任务不该再有取消选项）。这里统一同步。
                    try:
                        pd.mark_complete(done_msg + " ✓")
                    except Exception:
                        pass
                    # 注册表标记完成（驱动按钮变绿）
                    if registry and task_id:
                        registry.complete(task_id)
                        registry.update(task_id, status=done_msg)
                    if pd.is_backgrounded():
                        # 后台运行完成：弹窗已隐藏，用结果弹窗告知（原状态栏方案已弃用
                        # ——QMainWindow 状态栏惰性创建，首次提示会把窗口底部撑出一条
                        # 永久空栏，2026-10 设计调整）。注册表保留完成历史，可手动清。
                        self._notify_plugins_result(tr("qt_app.check_node_updates_2"), done_msg)
                        return
                    # 前台：结果已显示在完成态弹窗上（mark_complete），停在完成态等用户自己关
                    # （原先 1.5 秒自动关，提示来不及看），不再另发通知。
                except Exception:
                    try:
                        pd.close()
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.remove(task_id)
                finally:
                    self._plugin_check_cancel_event = None
                    # 兜底：任何提前 return / 异常路径都要收掉「检查中」药丸，
                    # 否则列表会永远停在「检查中…」（mark_outdated 已清，这里再保一道）
                    try:
                        page = getattr(self, "_plugins_page", None)
                        if page is not None:
                            page.set_checking(False)
                    except Exception:
                        pass

            ctrl.run_check_updates(on_progress=on_progress, on_done=on_done, cancel_event=cancel_event)
        except Exception:
            self._plugin_check_cancel_event = None
            if registry and task_id:
                registry.remove(task_id)
            if pd is not None:
                pd.close()
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件检查更新弹窗失败", exc_info=True)
            except Exception:
                pass

    def _show_plugin_error(self, title, message, detail=""):
        """插件操作失败弹窗：带 cm-cli 原始输出详情（issue #111）。

        之前只有一句「cm-cli update 退出码 1」，用户/开发者都看不到真正原因
        （traceback 在 cm-cli 输出尾部）。现在把 service 返回的 error_detail
        （cm-cli 输出尾部）摊在弹窗里，并提供「复制详情」。

        detail 为空时退化成普通 show_error。
        """
        detail = detail or ""
        try:
            if detail:
                DialogHelper.show_error_with_detail(self, title, message, detail)
            else:
                DialogHelper.show_error(self, title, message)
        except Exception:
            try:
                DialogHelper.show_error(self, title, message)
            except Exception:
                pass

    @staticmethod
    def _controller_error_detail(ctrl) -> str:
        """从 controller 取最近一次失败的 cm-cli 原始输出尾部（空串 = 无）。"""
        try:
            if ctrl is not None and hasattr(ctrl, "last_error_detail"):
                return ctrl.last_error_detail() or ""
        except Exception:
            pass
        return ""

    def _do_plugin_update_all(self):
        """更新全部：带脉冲进度 + 取消 + 后台运行（注册到后台任务注册表，可找回）。
        cm-cli update all 无中间进度，用脉冲。"""
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None:
            return
        was_running = self._is_comfyui_running()
        try:
            from ui_qt.widgets.progress_dialog import ProgressDialog
            registry = getattr(self, "_bg_task_registry", None)
            task_id = registry.register(tr("common.update_all")) if registry else None
            status_init = tr("qt_app.updating_all_nodes_and_repairing_pip")
            pd = ProgressDialog(self, title=tr("common.update_all"), theme_manager=getattr(self, "theme_manager", None),
                                show_cancel=True, show_background=True)
            if registry and task_id:
                registry.set_dialog(task_id, pd)
                registry.update(task_id, status=status_init)
            pd.set_status(status_init)
            pd.set_progress(0, maximum=0)  # 脉冲；拿到 cm-cli 逐插件进度行后切 k/N
            pd.show()
            QtWidgets.QApplication.processEvents()

            def on_status(text):
                if registry and task_id:
                    registry.update(task_id, status=text)
                if pd.is_cancelled() or pd.is_backgrounded():
                    return
                try:
                    pd.set_status(text)
                except Exception:
                    pass

            def on_progress(cur, total, name):
                # cm-cli 逐插件进度行（plugin_service._cmcli_update_progress 流式解析）
                label = tr("qt_app.updating_node", cur=cur, total=total) + (f"：{name}" if name else "...")
                if registry and task_id and total > 0:
                    registry.update(task_id, status=label, progress=(cur, total))
                if pd.is_cancelled() or pd.is_backgrounded():
                    return
                try:
                    if total > 0:
                        pd.set_progress(cur, maximum=total)
                    pd.set_status(label)
                except Exception:
                    pass

            def on_done(success, message):
                # success/message 对齐 _plugin_op_with_progress 契约：
                # success = True 走完成 ✓ 文案，False 额外弹 show_error（非取消）
                try:
                    done_msg = message or tr("qt_app.node_update_finished")
                    if was_running and not self._is_comfyui_running():
                        done_msg += self._PLUGIN_COMFYUI_DIED_HINT
                    # 同步弹窗到完成态（后台模式下 on_progress 跳过了弹窗 UI，这里统一更新；
                    # mark_complete 还会隐藏取消按钮——已完成的任务不该再有取消选项）
                    # B1 CR：success=False 分支原代码 done_msg + done_msg 会重复两次错误文案，
                    # 修：成功才拼 "✓（列表已刷新）"，失败直接 done_msg。
                    try:
                        pd.mark_complete(done_msg)
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.complete(task_id, error=not success)
                        registry.update(task_id, status=done_msg)
                    # 失败且非取消 → 额外弹错误对话框（取消是用户主动行为，不弹）
                    if not success and not pd.is_cancelled():
                        self._show_plugin_error(
                            tr("common.update_all"), done_msg, self._controller_error_detail(ctrl))
                        if pd.is_backgrounded():
                            return
                    if pd.is_cancelled():
                        try:
                            pd.close()
                        except Exception:
                            pass
                        return
                    if pd.is_backgrounded():
                        # 后台运行完成：结果弹窗告知（状态栏方案已弃用，2026-10）。
                        # 不自动 remove：保留完成历史，用户可手动清。
                        self._notify_plugins_result(tr("common.update_all"), done_msg)
                        return
                    # 前台：结果已显示在完成态弹窗上，等用户自己关，不再另发通知。
                except Exception:
                    try:
                        pd.close()
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.remove(task_id)

            ctrl.run_update_all(
                on_status=on_status, on_done=on_done, on_progress=on_progress,
                on_retry=lambda names, other_count: self._handoff_plugin_force_update(
                    pd, registry, task_id, names, other_count),
            )
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件更新全部弹窗失败", exc_info=True)
            except Exception:
                pass

    def _do_plugin_update_selected(self, names):
        """更新选中: 带进度弹窗 + 取消 + 后台运行 (注册到后台任务注册表, 可找回).
        与 _do_plugin_update_all 同构, names 是已选中的插件 dir_name 列表.
        """
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or not names:
            return
        was_running = self._is_comfyui_running()
        try:
            from ui_qt.widgets.progress_dialog import ProgressDialog
            registry = getattr(self, "_bg_task_registry", None)
            task_title = tr("qt_app.update_selected", value1=len(names))
            task_id = registry.register(task_title) if registry else None
            status_init = tr("qt_app.updating_selected_nodes_cm_cli_update", value1=len(names))
            pd = ProgressDialog(self, title=tr("common.update_selected"), theme_manager=getattr(self, "theme_manager", None),
                                show_cancel=True, show_background=True)
            if registry and task_id:
                registry.set_dialog(task_id, pd)
                registry.update(task_id, status=status_init)
            pd.set_status(status_init)
            pd.set_progress(0, maximum=0)  # 脉冲
            pd.show()
            QtWidgets.QApplication.processEvents()

            def on_status(text):
                if registry and task_id:
                    registry.update(task_id, status=text)
                if pd.is_cancelled() or pd.is_backgrounded():
                    return
                try:
                    pd.set_status(text)
                except Exception:
                    pass

            def on_progress(cur, total, name):
                # cm-cli 逐插件进度行（plugin_service._cmcli_update_progress 流式解析）
                label = tr("qt_app.updating_node", cur=cur, total=total) + (f"：{name}" if name else "...")
                if registry and task_id and total > 0:
                    registry.update(task_id, status=label, progress=(cur, total))
                if pd.is_cancelled() or pd.is_backgrounded():
                    return
                try:
                    if total > 0:
                        pd.set_progress(cur, maximum=total)
                    pd.set_status(label)
                except Exception:
                    pass

            def on_done(success, message):
                try:
                    done_msg = message or tr("qt_app.selected_node_update_finished")
                    if was_running and not self._is_comfyui_running():
                        done_msg += self._PLUGIN_COMFYUI_DIED_HINT
                    # 同步弹窗到完成态 (后台模式下 on_status 跳过弹窗 UI, 这里统一更新;
                    # mark_complete 还会隐藏取消按钮——已完成的任务不该再有取消选项)
                    # B1 CR：success=False 分支原代码 done_msg + done_msg 会重复错误文案，修：只在成功才拼 ✓
                    try:
                        pd.mark_complete(done_msg)
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.complete(task_id, error=not success)
                        registry.update(task_id, status=done_msg)
                    # 失败且非取消 → 额外弹错误对话框（取消是用户主动行为，不弹）
                    if not success and not pd.is_cancelled():
                        self._show_plugin_error(
                            tr("common.update_selected"), done_msg, self._controller_error_detail(ctrl))
                        if pd.is_backgrounded():
                            return
                    if pd.is_cancelled():
                        try:
                            pd.close()
                        except Exception:
                            pass
                        return
                    if pd.is_backgrounded():
                        # 后台运行完成：结果弹窗告知（状态栏方案已弃用，2026-10）。
                        # 不自动 remove（保留历史）
                        self._notify_plugins_result(tr("common.update_selected"), done_msg)
                        return
                    # 前台: 停在完成态**等用户自己关**。原先 singleShot(1500) 自动
                    # close，用户反馈「没有完成提示，得去后台任务那里看」——1.5 秒
                    # 在用户切页面/窗口被盖住时根本来不及看，提示等于没有。
                    # mark_complete 已隐藏取消按钮，关闭交给弹窗自己的关闭按钮。
                    # 结果已显示在完成态弹窗上，不再另发通知。
                except Exception:
                    try:
                        pd.close()
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.remove(task_id)

            ctrl.run_update_selected(list(names), on_status=on_status, on_done=on_done,
                                      on_progress=on_progress,
                                      on_retry=lambda pending, other_count: self._handoff_plugin_force_update(
                                          pd, registry, task_id, pending, other_count))
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件更新选中弹窗失败", exc_info=True)
            except Exception:
                pass

    def _handoff_plugin_force_update(self, dialog, registry, task_id, names, other_count):
        cancelled = dialog.is_cancelled()
        status = (tr("qt_app.standard_update_finished_nodes_were_not", value1=len(names))
                  if cancelled else tr("qt_app.standard_update_finished_force_retrying_nodes", value1=len(names)))
        dialog.mark_complete(status)
        if registry and task_id:
            registry.update(task_id, status=status)
            registry.complete(task_id)
        dialog.close()
        if not cancelled:
            self._do_plugin_force_update(names, other_count=other_count)

    def _do_plugin_force_update(self, names, *, other_count=0):
        """报告强制重试的最终结果，不拼接普通更新的阶段文案。"""
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or not names:
            return
        was_running = self._is_comfyui_running()

        def _run(on_status, on_done, _on_progress, _cancel_event):
            def _adapted_done(ok, summary, _per_plugin):
                if other_count:
                    summary += tr("qt_app.other_nodes_went_through_the_standard", other_count=other_count)
                if was_running and not self._is_comfyui_running():
                    summary += self._PLUGIN_COMFYUI_DIED_HINT
                on_done(ok, summary)
            ctrl.run_force_update(list(names), on_status=on_status, on_done=_adapted_done)

        self._plugin_op_with_progress(
            title=tr("qt_app.force_retry_results") if other_count else tr("qt_app.node_update_results"),
            task_title=tr("qt_app.force_update", value1=len(names)),
            status_init=tr("qt_app.force_updating_nodes_git_reset_or", value1=len(names)),
            run_fn=_run,
            mark_success=False,
        )

    # ---- install / uninstall / disable / enable：共用进度弹窗编排 ----
    # 仿 _do_plugin_update_selected，但 on_done 带结果 (success, message)，
    # 据此弹成功/失败提示（旧路径丢弃 service 返回值 → 完全无反馈）。
    def _plugin_op_with_progress(self, *, title, task_title, status_init, run_fn,
                                 cancel_event=None, detail_mode="none", mark_success=True):
        """install/uninstall/disable/enable 共用的进度弹窗 + 后台任务编排。

        run_fn(on_status, on_done, on_progress, cancel_event) 由调用方提供，内部调
        controller.run_xxx；controller 通过 on_done(success: bool, message: str) 回报结果。
        on_progress 与 on_status 同款处理（更新 registry + set_status），install 用它接收
        cm-cli 流式阶段文案，其他操作忽略。cancel_event（threading.Event）仅 install 传：
        用户点取消时 set，service 层 kill cm-cli 进程；其他操作不传（run_hidden 不可取消）。

        detail_mode：失败弹窗里附带的 cm-cli 原始输出来源（issue #111）
          "none"      —— 不带（默认；uninstall/disable/enable/强制更新 无 cm-cli 输出）
          "controller"—— 取 controller 本次操作捕获的详情（install 用）
        """
        try:
            from ui_qt.widgets.progress_dialog import ProgressDialog
            registry = getattr(self, "_bg_task_registry", None)
            task_id = registry.register(task_title) if registry else None
            pd = ProgressDialog(self, title=title, theme_manager=getattr(self, "theme_manager", None),
                                show_cancel=True, show_background=True)
            if registry and task_id:
                registry.set_dialog(task_id, pd)
                registry.update(task_id, status=status_init)
            pd.set_status(status_init)
            pd.set_progress(0, maximum=0)  # 脉冲（批量操作的逐项进度走 on_status 文字）
            pd.show()
            QtWidgets.QApplication.processEvents()
            # 取消回调：用户点取消 → set cancel_event → service 层 kill cm-cli 进程
            if cancel_event is not None:
                pd.set_cancel_callback(lambda: cancel_event.set())

            def on_status(text):
                if registry and task_id:
                    registry.update(task_id, status=text)
                if pd.is_cancelled() or pd.is_backgrounded():
                    return
                try:
                    pd.set_status(text)
                except Exception:
                    pass

            def on_done(success, message):
                try:
                    try:
                        pd.mark_complete(message + " ✓" if success and mark_success else message)
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.complete(task_id, error=not success)
                        registry.update(task_id, status=message)
                    # 失败且非取消 → 额外弹错误对话框（取消是用户主动行为，不弹错误）
                    # 详情来源按操作类型取（issue #111）：
                    #   controller —— 本次操作自己的 cm-cli 详情（install 用）
                    # 不从 controller 无条件取：那是「最近一次失败」的槽位，会把
                    # 上一次更新的报错挂到本次无关的失败上。
                    detail = ""
                    if detail_mode == "controller":
                        detail = self._controller_error_detail(
                            getattr(self, "_plugin_controller", None))
                    if (detail or not success) and not pd.is_cancelled():
                        self._show_plugin_error(title, message, detail)
                        if pd.is_backgrounded():
                            return
                    if pd.is_cancelled():
                        try:
                            pd.close()
                        except Exception:
                            pass
                        return
                    if pd.is_backgrounded():
                        # 后台运行完成：结果弹窗告知（状态栏方案已弃用，2026-10）。
                        # 不自动 remove（保留历史）
                        self._notify_plugins_result(title, message)
                        return
                    # 前台：结果已显示在完成态弹窗上，等用户自己关，不再另发通知。
                except Exception:
                    try:
                        pd.close()
                    except Exception:
                        pass
                    if registry and task_id:
                        registry.remove(task_id)

            # on_progress 复用 on_status 的处理（更新 registry + set_status）；
            # install 用它接收 cm-cli 流式阶段文案，其他操作忽略。
            run_fn(on_status, on_done, on_status, cancel_event)
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning(f"{title}弹窗失败", exc_info=True)
            except Exception:
                pass

    def _do_plugin_install(self, spec):
        """安装插件：带进度弹窗 + 后台运行（cm-cli install 可能跑几分钟，可取消 kill 进程）。"""
        import threading
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or not spec:
            return
        cancel_event = threading.Event()
        short = str(spec).rstrip("/").split("/")[-1] or str(spec)
        self._plugin_op_with_progress(
            title=tr("qt_app.install_custom_node"),
            task_title=tr("qt_app.install", short=short),
            status_init=tr("plugins.installing_with_cm_cli_this_may", spec=short),
            cancel_event=cancel_event,
            detail_mode="controller",
            run_fn=lambda on_status, on_done, on_progress, ce: ctrl.run_install(
                spec, on_status=on_status, on_done=on_done,
                on_progress=on_progress, cancel_event=ce),
        )

    def _do_plugin_uninstall(self, dir_names):
        """卸载插件（批量）：带逐项进度 + 后台运行。二次确认由 _prompt_plugin_uninstall 负责。"""
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or not dir_names:
            return
        self._plugin_op_with_progress(
            title=tr("qt_app.uninstall_nodes"),
            task_title=tr("qt_app.uninstall", value1=len(dir_names)),
            status_init=tr("qt_app.uninstalling_nodes", value1=len(dir_names)),
            run_fn=lambda on_status, on_done, _on_progress, _ce: ctrl.run_uninstall(
                list(dir_names), on_status=on_status, on_done=on_done),
        )

    def _do_plugin_disable_selected(self, dir_names):
        """禁用插件（批量）：带逐项进度 + 后台运行（仿 _do_plugin_update_selected）。"""
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or not dir_names:
            return
        self._plugin_op_with_progress(
            title=tr("qt_app.disable_nodes"),
            task_title=tr("qt_app.disable", value1=len(dir_names)),
            status_init=tr("qt_app.disabling_nodes", value1=len(dir_names)),
            run_fn=lambda on_status, on_done, _on_progress, _ce: ctrl.run_disable(
                list(dir_names), on_status=on_status, on_done=on_done),
        )

    def _do_plugin_enable_selected(self, dir_names):
        """启用插件（批量）：带逐项进度 + 后台运行（仿 _do_plugin_update_selected）。"""
        ctrl = getattr(self, "_plugin_controller", None)
        if ctrl is None or not dir_names:
            return
        self._plugin_op_with_progress(
            title=tr("qt_app.enable_nodes"),
            task_title=tr("qt_app.enable", value1=len(dir_names)),
            status_init=tr("qt_app.enabling_nodes", value1=len(dir_names)),
            run_fn=lambda on_status, on_done, _on_progress, _ce: ctrl.run_enable(
                list(dir_names), on_status=on_status, on_done=on_done),
        )

    # 插件批量操作收尾时若发现 ComfyUI「开始时在跑、结束时没了」，追加这条提示。
    # 2026-10-03 事故：Manager 的重启机制（网页端 Apply/重启 + 依赖 reapply 二次
    # execv 链）把运行中的 ComfyUI 静默搞死，用户几分钟后才发现。检测用
    # _is_comfyui_running（与一键启动 toggle 同源：进程句柄 → HTTP 探测）。
    _PLUGIN_COMFYUI_DIED_HINT = (
        tr("qt_app.comfyui_has_stopped_check_service_status")
    )

    def _notify_plugins_result(self, title, message):
        """插件后台任务完成时的结果弹窗（仅后台态调用；前台由完成态进度弹窗自展示）。

        原方案是 QMainWindow 状态栏 showMessage(msg, 4000)——但状态栏是惰性创建的，
        首次提示会把窗口底部永久撑出一条空栏（4 秒后文字消失、栏还在），用户反馈
        「界面被弄大了」，2026-10 设计调整弃用。失败场景不走这里（各自 on_done 的
        show_error 已覆盖）。"""
        try:
            DialogHelper.show_info(self, title or tr("qt_app.custom_node_task"), message)
        except Exception:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("插件结果弹窗失败", exc_info=True)
            except Exception:
                pass

    def _refresh_bg_tasks_nav(self):
        """注册表变化 → 刷新「后台任务」nav 按钮文字（badge 效果）+ 同步页面。

        - 有活动任务：nav 显示「后台任务 (N)」（N=进行中数）
        - 无活动但有完成历史：显示「后台任务 ✓」（提示有可查看的历史）
        - 全空：恢复「后台任务」
        page 自身连了注册表信号会自动 refresh，这里只补 nav 按钮文字。
        """
        try:
            registry = getattr(self, "_bg_task_registry", None)
            btn_map = getattr(self, "_nav_btn_map", None) or {}
            btn = btn_map.get("tasks")
            if registry is None or btn is None:
                return
            n_active = registry.count_active()
            n_done = registry.count_done_unread()
            badge = f" ({n_active})" if n_active else (" ✓" if n_done else "")
            self._update_nav_label(btn, badge)
        except Exception:
            pass

    def _refresh_logs_nav(self, marker: str = ""):
        """LogViewerPage 收到信号 → 在「实时日志」nav 按钮上做未读提示。

        - marker == "__viewed__" / "__cleared__":用户切到了日志页,或关掉了
          「新日志提醒」,清掉未读标记,恢复正常标题
        - 其他值(含现在的 "__new__",以及历史发出的级别字符串如 INFO/WARNING/ERROR):
          仅作为"有未读"的信号,按钮加 "* " 前缀。不再按级别区分颜色
          (历史上的绿/黄/红 三色灯逻辑已移除、过于花式)。

        只在用户不在日志页时提示;到了日志页(showEvent)即清零。

        幂等:只有按钮文字**真的需要变**时才 setText。原来每行日志都 emit 一次
        "__new__" → 每行都 setText 一次 → 每次都触发 QSS 重新计算 + 重绘。高频
        日志(tqdm 每秒几十行)下这是持续的 UI 线程开销,表现为「切页要卡一下才
        响应」(点击事件排在重绘队列后面)。信号频率保持不变(测试锁住),只把
        重复的 setText 去掉。
        """
        try:
            btn_map = getattr(self, "_nav_btn_map", None) or {}
            btn = btn_map.get("logs")
            if btn is None:
                return
            self._update_nav_label(btn, "" if marker in ("__viewed__", "__cleared__") else " •")
        except Exception:
            pass

    def _safe_plugins_page(self):
        """安全拿到 plugins page（outdated_reported 回推时用），找不到返回 None。

        （a6199a4 提交时 def 行意外丢失，函数体被并进上一个方法尾部成为
        死代码——2026-10 检查更新卡「检查中」事故复盘时发现并补回。）
        """
        try:
            return getattr(self, "_plugins_page", None)
        except Exception:
            return None


    def _begin_visual_exit(self):
        """退出路径的第一拍：立刻撤掉可见面（主窗口 + 托盘图标）。

        停服链（WebUI taskkill + ComfyUI 软杀 1s 等待 + 强杀 + 端口扫描/探测）
        全程跑在 UI 线程，要 2-3 秒——期间窗口和托盘纹丝不动，用户以为没点上
        （issue #108 后续反馈「点了一段时间没反应才关」）。先 hide 再干活，
        感知上「点了就退」；不可见的收尾几秒无感。_perform_shutdown 里的
        tray.shutdown（hide + deleteLater）与之幂等兼容。
        """
        try:
            self.hide()
        except Exception:
            pass
        try:
            if getattr(self, "_tray", None):
                self._tray.hide()
        except Exception:
            pass

    def _perform_shutdown(self, event):
        """真正退出的后续流程：站伏 workers、关窗口、QApplication.quit。与原 closeEvent 后半段一致。"""
        logger = getattr(self, "logger", None)
        try:
            self._shutting_down = True
        except Exception:
            pass

        # 窗口几何记忆：MVP A 关闭时写 1 次（契合「绝不监听 resizeEvent 防 DWM 卡顿」）。
        # 最大化时用 normalGeometry 的尺寸（别把全屏 3800×2080 写成 base，下次在小屏启动就悲剧）。
        try:
            from config.migrations import persist_window_geometry
            cur_scale = self._compute_current_scale()
            p_w, p_h = int(self.width()), int(self.height())
            try:
                n_g = self.normalGeometry()
                n_w, n_h = int(n_g.width()), int(n_g.height())
            except Exception:
                n_w, n_h = p_w, p_h
            is_max = bool(self.isMaximized())
            persist_window_geometry(
                self.config, p_w, p_h, n_w, n_h, is_max, cur_scale,
            )
        except Exception as e_geo_save:
            try:
                if logger:
                    logger.info("窗口几何记忆保存失败（不影响退出）: %s", str(e_geo_save))
            except Exception:
                pass
        # 写盘：确保上面的 persist 结果（以及本次会话的其他设置变更）落到磁盘。
        try:
            self.save_config()
        except Exception as e_save:
            try:
                if logger:
                    logger.info("退出前 save_config 失败: %s", str(e_save))
            except Exception:
                pass

        # 停止所有版本检测 workers
        try:
            self._stop_workers("_version_workers")
            self._stop_workers("_gpu_workers")
            if logger:
                logger.info("所有版本检测 workers 已停止")
        except Exception as e:
            try:
                if logger:
                    logger.warning("停止 workers 时出错: %s", e)
            except Exception:
                pass

        # 托盘同步清理（不要在主窗口销毁后还在亮着）
        try:
            if getattr(self, "_tray", None):
                self._tray.shutdown()
        except Exception:
            pass

        try:
            super().closeEvent(event)
        except Exception:
            try:
                event.accept()
            except Exception:
                pass

        try:
            if logger:
                logger.info("调用 QApplication.quit()")
        except Exception:
            pass
        try:
            QtWidgets.QApplication.quit()
        except Exception:
            pass
        try:
            if logger:
                logger.info("closeEvent 完成")
        except Exception:
            pass

    def _show_from_tray(self):
        """从托盘恢复主窗口：显示、窗口置顶、不启动最大化。"""
        try:
            if self.isMinimized():
                self.showNormal()
        except Exception:
            pass
        try:
            self.show()
        except Exception:
            pass
        try:
            self.raise_()
            self.activateWindow()
        except Exception:
            pass
        try:
            if getattr(self, "logger", None):
                self.logger.info("从系统托盘恢复主窗口")
        except Exception:
            pass

    def _quit_from_tray(self):
        """从托盘菜单退出：设置标志位后延迟一拍调用 close()，走真正退出流程。

        Windows 上托盘右键菜单跑在原生模态消息循环（TrackPopupMenu）里，
        triggered 处理器必须立刻返回——同步 close() 会把整条退出链（停 WebUI
        timeout=8s + 停 ComfyUI + _tray.shutdown 的 deleteLater，即在菜单自己
        的处理器里删托盘图标）塞进菜单循环内执行，Windows 上这是已知坏模式：
        菜单僵住、点击看起来无效（issue #108「托盘右键关闭并退出无效」）。
        singleShot(0) 把 close 推迟到菜单循环退散后的下一拍事件循环。
        """
        try:
            if getattr(self, "logger", None):
                self.logger.info("从系统托盘退出启动器")
        except Exception:
            pass
        self._tray_quit_requested = True
        try:
            QtCore.QTimer.singleShot(0, self._close_from_tray_deferred)
        except Exception:
            self._close_from_tray_deferred()

    def _quit_from_tray_and_stop(self):
        """从托盘菜单退出并关闭 ComfyUI：走 closeEvent 场景 1b，先停服务再退出。

        同 _quit_from_tray：close() 必须从菜单的模态循环里延迟出来再调。
        """
        try:
            if getattr(self, "logger", None):
                self.logger.info("从系统托盘退出并关闭 ComfyUI")
        except Exception:
            pass
        self._tray_quit_and_stop_requested = True
        try:
            QtCore.QTimer.singleShot(0, self._close_from_tray_deferred)
        except Exception:
            self._close_from_tray_deferred()

    def _close_from_tray_deferred(self):
        """托盘退出路径的实际 close（已从菜单模态循环里延迟出来）。

        close() 返回 False / closeEvent 被忽略 / 异常 → 兜底 QApplication.quit()。
        若本次没走到 _perform_shutdown（_shutting_down 仍 False），复位两个托盘
        标志——否则它们永久残留，用户之后正常点 X 关窗会被劫持进托盘退出路径
        （跳过确认对话框直接停 ComfyUI / 直接退出）。
        """
        try:
            closed = self.close()
        except Exception:
            closed = False
            try:
                QtWidgets.QApplication.quit()
            except Exception:
                pass
        if closed is False:
            try:
                QtWidgets.QApplication.quit()
            except Exception:
                pass
        if not getattr(self, "_shutting_down", False):
            # close 没有走到关闭流程（被忽略/失败）——清标志，别污染后续关闭路径
            self._tray_quit_requested = False
            self._tray_quit_and_stop_requested = False

    def restart_for_update(self):
        """Apply the staged upgrade after this launcher has shut down."""
        from core import launcher_upgrade

        if self.has_active_background_tasks():
            DialogHelper.show_info(self, tr("common.launcher_updates"), tr("qt_app.restart_the_launcher_when_background_tasks"))
            return
        try:
            if launcher_upgrade.start_pending(launcher_upgrade.current_executable()):
                self._quit_from_tray()
        except (OSError, ValueError):
            self.logger.exception("无法启动更新程序")
            DialogHelper.show_warning(self, tr("common.launcher_updates"), tr("qt_app.could_not_start_the_updater_exit"))

    def run(self):
        try:
            if getattr(self, "services", None) and getattr(
                self.services, "startup", None
            ):
                # 启动时只执行公告检查，不做任何 Git / 版本远程访问
                self.services.startup.start_announcements_only()
        except Exception:
            pass
        try:
            import threading

            threading.Thread(target=self.services.process.monitor, daemon=True).start()
        except Exception:
            pass
        try:

            def _sync():
                try:
                    if getattr(self, "_in_size_move", False):
                        return
                    # 强制用主线程重绘，避免早期跨线程 setText 失效
                    labs = list(self._version_label_refs or [])
                    # 必须与 items 列表顺序一致: 内核, 前端, 模板库, Python, Torch, Git
                    vals = [
                        self.comfyui_version.get(),
                        self.frontend_version.get(),
                        self.template_version.get(),
                        self.python_version.get(),
                        self.torch_version.get(),
                        self.git_status.get(),
                    ]
                    # 只更新值标签（偶数索引），不更新标题标签（奇数索引）
                    for i in range(0, len(vals) * 2, 2):
                        if i < len(labs):
                            try:
                                new_text = vals[i // 2]
                                if labs[i].text() != new_text:
                                    labs[i].setText(new_text)
                            except Exception:
                                pass
                except Exception:
                    pass

            self._sync_timer = QtCore.QTimer(self)
            self._sync_timer.timeout.connect(_sync)
            self._sync_timer.start(1000)
        except Exception:
            pass
        self.show()

        # UI 主线程卡顿探针（issue: 切页偶发卡一下才响应）。
        # 卡顿时把主线程栈 dump 到 launcher/stall_probe.log —— 概率性卡顿光读代码
        # 定不了论，只能在卡顿当场抓栈。开销：正常时每 200ms 一次时间戳比较。
        # 阈值可用环境变量 COMFYUI_LAUNCHER_STALL_MS 覆盖（设 0 关闭）。
        try:
            from utils.ui_stall_probe import install_ui_stall_probe
            install_ui_stall_probe(self)
        except Exception:
            pass

        # 外置模型库漂移提示：extra_model_paths.yaml 被整合包更新/手动编辑改过，
        # 与「模型」页里配置的库不一致时 ComfyUI 会静默少加载路径。问用户要不要
        # 重新应用；两种回答都记进 config 的指纹，改库集合后自动重新询问。
        # 延迟到窗口显示之后再弹，避免和构造期/首帧抢 UI 线程。
        QtCore.QTimer.singleShot(600, self._maybe_prompt_model_path_drift)

        # 渲染模式升级提示：仅本次为兼容/安全时用 escalated_detail() 非 None 则
        # 提示用户（compat=视觉无感 / safe=明确说明可改回。
        try:
            from core.render_guard import (
                escalated_this_run as _escalated,
                escalated_detail as _detail_fn,
            )
            if _escalated():
                detail = _detail_fn()  # type: tuple | None
                if detail and len(detail) >= 2:
                    from_mode, to_mode = detail[0], detail[1]
                    # v9 D: 仅当 from != to（真切换）才弹窗。封顶 (from==to) 静默,
                    # 避免模式没变却报"已切换"的文案失真。
                    if from_mode != to_mode:
                        try:
                            from ui_qt.widgets.dialog_helper import DialogHelper
                            if to_mode == "safe":
                                DialogHelper.show_info(
                                    self,
                                    tr("qt_app.switched_to_safe_mode"),
                                    tr("qt_app.a_graphics_crash_was_detected_safe") +
                                 tr("qt_app.the_launcher_will_also_retry_auto"),
                                )
                            else:  # compat
                                DialogHelper.show_info(
                                    self,
                                    tr("qt_app.switched_to_compatibility_mode"),
                                    tr("qt_app.the_last_session_had_graphics_problems") +
                                 tr("qt_app.to_restore_auto_select_settings_appearance") +
                                 tr("qt_app.the_launcher_will_also_retry_auto"),
                                )
                        except Exception:
                            pass
        except Exception:
            pass

        # 初始化系统托盘（不可用时静默降级）
        try:
            self._tray = LauncherTray(
                app=self, theme_manager=self.theme_manager, parent=self
            )
            if not self._tray.init():
                if not self._tray_warned_unavailable:
                    self._tray_warned_unavailable = True
                    if getattr(self, "logger", None):
                        self.logger.info("系统不可用托盘，关闭主窗口将直接退出启动器")
        except Exception as e:
            try:
                if getattr(self, "logger", None):
                    self.logger.warning("托盘初始化失败: %s", e)
            except Exception:
                pass
        else:
            # 连接信号：从托盘恢复主窗口 / 从托盘退出
            self._tray.show_window_requested.connect(self._show_from_tray)
            self._tray.quit_requested.connect(self._quit_from_tray)
            self._tray.quit_and_stop_requested.connect(self._quit_from_tray_and_stop)

        # 延迟启动版本检测，让窗口先显示出来
        QtCore.QTimer.singleShot(0, lambda: self._start_version_detection())

        # 调试日志：检查 show() 后的窗口大小
        try:
            if getattr(self, "logger", None):
                self.logger.info(
                    "show() 后窗口大小: %dx%d", self.width(), self.height()
                )
                self.logger.info(
                    "centralWidget 大小: %dx%d",
                    self.centralWidget().width(),
                    self.centralWidget().height() if self.centralWidget() else 0,
                )
        except Exception:
            pass

        # 强制刷新布局以适配 High DPI 缩放
        try:
            self.qt_app.processEvents()
            self.updateGeometry()
            if hasattr(self, "centralWidget") and self.centralWidget():
                self.centralWidget().updateGeometry()
        except Exception:
            pass

        # 调试日志：检查 updateGeometry 后的窗口大小
        try:
            if getattr(self, "logger", None):
                self.logger.info(
                    "updateGeometry 后窗口大小: %dx%d", self.width(), self.height()
                )
                # 检查根目录配置（多环境：激活环境的 comfyui_root）
                comfy_root = self.get_active_paths().get("comfyui_root", "NOT_SET")
                self.logger.info("当前根目录配置: %s", comfy_root)
        except Exception:
            pass

        # 检查路径验证状态，如果失败则提示用户配置
        self._show_validation_dialog_if_needed()

        # 检查是否在验证对话框中用户选择了退出
        if getattr(self, "_early_exit", False):
            try:
                QtWidgets.QApplication.quit()
            except Exception:
                pass
            return

        try:
            self.qt_app.aboutToQuit.connect(self._on_app_quit_cleanup)
        except Exception:
            pass
        from core import launcher_upgrade
        if launcher_upgrade.is_packaged():
            try:
                executable = launcher_upgrade.current_executable()
            except OSError:
                self.logger.exception("无法定位启动器程序文件")
            else:
                QtCore.QTimer.singleShot(0, lambda: launcher_upgrade.mark_gui_ready(executable))
                QtCore.QTimer.singleShot(3500, lambda: launcher_upgrade.cleanup_worker(executable))
            if launcher_upgrade.public_key():
                QtCore.QTimer.singleShot(3500, self._new_pages["about_launcher"].check_on_startup)
        self.qt_app.exec_()

    def _show_validation_dialog_if_needed(self):
        """在窗口显示后检查验证状态并弹窗提示用户"""
        try:
            if getattr(self, "_root_validation_failed", False):
                self._force_select_root_dir()
                return

            if getattr(self, "_python_validation_failed", False):
                from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

                dlg = CustomConfirmDialog(
                    parent=self,
                    title=tr("qt_app.python_path_check_failed"),
                    content=(
                        tr("qt_app.python_executable_not_found_current_path", python_exec=self.python_exec)
                    ),
                    buttons=[{"text": tr("qt_app.got_it"), "role": "primary"}],
                    default_index=0,
                    theme_manager=self.theme_manager,
                )
                dlg.exec_()
        except Exception as e:
            if getattr(self, "logger", None):
                self.logger.warning("显示验证对话框失败: %s", str(e))

    def _force_select_root_dir(self):
        """强制用户选择有效的根目录"""
        from pathlib import Path as P
        from ui_qt.widgets.custom_confirm_dialog import CustomConfirmDialog

        while True:
            # 多环境支持：读激活环境的 comfyui_root
            _ap = self.get_active_paths()
            comfy_root = Path(
                _ap.get("comfyui_root") or "."
            ).resolve()
            comfy_dir = comfy_root / "ComfyUI"

            # 显示提示对话框
            dlg = CustomConfirmDialog(
                parent=self,
                title=tr("qt_app.set_the_root_folder"),
                content=(
                    tr("qt_app.comfyui_is_missing_or_invalid_root", comfy_root=comfy_root, comfy_dir=comfy_dir)
                ),
                buttons=[
                    {"text": tr("qt_app.choose_folder"), "role": "primary"},
                    {"text": tr("qt_app.exit"), "role": "secondary"},
                ],
                default_index=0,
                theme_manager=self.theme_manager,
            )
            dlg.exec_()
            result = dlg.get_result()  # 获取按钮索引：0=选择目录，1=退出程序

            # 用户选择退出
            if result == 1:
                # 在 exec_() 开始之前调用 close() 不会终止程序
                # 需要设置标志并在 run() 中检查
                self._early_exit = True
                self.close()
                return

            # 用户选择目录
            d = QtWidgets.QFileDialog.getExistingDirectory(
                self, tr("common.choose_comfyui_root"), str(Path.cwd())
            )

            if d:
                # 验证选择的目录
                selected_comfy_dir = Path(d) / "ComfyUI"
                if (
                    selected_comfy_dir.exists()
                    and (selected_comfy_dir / "main.py").exists()
                ):
                    # 验证通过，保存配置（多环境：写激活环境的 comfyui_root）
                    try:
                        from config.migrations import update_active_env
                        update_active_env(self.config, comfyui_root=d)
                    except Exception:
                        self.config.setdefault("paths", {})["comfyui_root"] = d
                    try:
                        saved_config = self.services.config.save(self.config)
                        if saved_config is not None:
                            self.config = saved_config
                    except Exception:
                        pass

                    # 更新 Python 路径
                    try:
                        base = Path(d).resolve()
                        python_embeded_dir = base / "python_embeded"
                        python_exe_path = python_embeded_dir / "python.exe"
                        if python_embeded_dir.exists() and python_exe_path.exists():
                            self.python_exec = str(python_exe_path.resolve())
                        else:
                            from utils import paths as PATHS

                            # 多环境支持：兜底用激活环境的 python_path
                            configured = self.get_active_paths().get(
                                "python_path", "python_embeded/python.exe"
                            )
                            py = PATHS.resolve_python_exec(
                                selected_comfy_dir, configured
                            )
                            self.python_exec = str(py)
                        # 多环境支持：写激活环境的 python_path
                        try:
                            from config.migrations import update_active_env
                            update_active_env(self.config, python_path=self.python_exec)
                        except Exception:
                            self.config.setdefault("paths", {})["python_path"] = (
                                self.python_exec
                            )
                        try:
                            self.services.config.save(self.config)
                        except Exception:
                            pass
                    except Exception:
                        pass

                    # 更新启动页面的显示
                    try:
                        if hasattr(self, "_launch_page") and self._launch_page:
                            if hasattr(self._launch_page, "_root_show"):
                                self._launch_page._root_show.setText(d)
                            if hasattr(self._launch_page, "_py_show"):
                                self._launch_page._py_show.setText(self.python_exec)
                    except Exception:
                        pass

                    # 清除验证失败标志
                    self._root_validation_failed = False

                    # 获取版本信息（更新启动页面）
                    try:
                        self.get_version_info("all")
                    except Exception:
                        pass

                    # 刷新版本页面的内核信息
                    try:
                        if hasattr(self, "_new_pages") and "version" in self._new_pages:
                            version_page = self._new_pages["version"]
                            if hasattr(version_page, "_refresh_kernel_section"):
                                version_page._refresh_kernel_section()
                    except Exception:
                        pass

                    # 刷新模型库页面的显示
                    try:
                        if hasattr(self, "_new_pages") and "models" in self._new_pages:
                            models_page = self._new_pages["models"]
                            if hasattr(models_page, "refresh_from_config"):
                                models_page.refresh_from_config()
                    except Exception:
                        pass

                    # 显示成功提示
                    success_dlg = CustomConfirmDialog(
                        parent=self,
                        title=tr("qt_app.settings_saved"),
                        content=tr("qt_app.root_folder_comfyui_folder", d=d, selected_comfy_dir=selected_comfy_dir),
                        buttons=[{"text": tr("common.ok"), "role": "primary"}],
                        default_index=0,
                        theme_manager=self.theme_manager,
                    )
                    success_dlg.exec_()
                    return
                else:
                    # 验证失败，显示错误并继续循环
                    error_dlg = CustomConfirmDialog(
                        parent=self,
                        title=tr("qt_app.invalid_folder"),
                        content=(
                            tr("qt_app.no_valid_comfyui_installation_found_selected", d=d, selected_comfy_dir=selected_comfy_dir)
                        ),
                        buttons=[{"text": tr("qt_app.choose_again"), "role": "primary"}],
                        default_index=0,
                        theme_manager=self.theme_manager,
                    )
                    error_dlg.exec_()
            else:
                # 用户取消了目录选择，显示提示并继续循环
                cancel_dlg = CustomConfirmDialog(
                    parent=self,
                    title=tr("qt_app.no_folder_selected"),
                    content=tr("qt_app.the_launcher_needs_a_valid_root"),
                    buttons=[
                        {"text": tr("qt_app.continue"), "role": "primary"},
                        {"text": tr("qt_app.exit"), "role": "secondary"},
                    ],
                    default_index=0,
                    theme_manager=self.theme_manager,
                )
                cancel_dlg.exec_()
                if cancel_dlg.get_result() == 1:
                    self.close()
                    return

    def _shutdown_log_handles(self):
        """aboutToQuit 阶段释放所有日志相关资源,避免 daemon 线程被强杀导致 fd 泄漏。

        调用方:_on_app_quit_cleanup(Qt aboutToQuit 信号,所有退出路径都会经过)。

        三件事,任一失败都 swallow(aboutToQuit 阶段任何异常都会被 Qt 吞成 noisy 警告,
        内部已经按段 try/except 隔离):

        1) 找 QApplication 所有顶层 widget 下的 LogViewerPage 子对象,
           调它们的 stop_tailing()。LogTailer 是 daemon=True 后台线程,launcher
           关闭时如果不在这里停,会被 QApplication.quit() 强杀,finally 块里
           f.close() 不保证执行 -> ComfyUI 日志 fd 泄漏到 OS 兜底。

        2) logging.shutdown() -- Python 标准做法:flush + close + remove 已
           注册的所有 handler。RotatingFileHandler 没显式 shutdown 时,最后
           若干行日志会因 buffer 未 flush 丢失。

        3) 双保险:显式 close + remove launcher 名下的 handler。logging.shutdown
           在被多次调用 / handler 被替换的情况下偶有遗漏;再清一遍确保
           RotatingFileHandler 一定 close。
        """
        try:
            # 1) 停所有 LogViewerPage 的 tailer,释放 ComfyUI 日志 fd
            try:
                from PyQt5 import QtWidgets
                from ui_qt.log_viewer import LogViewerPage
                app = QtWidgets.QApplication.instance()
                if app is not None:
                    for w in app.topLevelWidgets():
                        try:
                            pages = w.findChildren(LogViewerPage)
                        except Exception:
                            pages = []
                        for page in pages:
                            try:
                                page.stop_tailing()
                            except Exception:
                                pass
            except Exception:
                pass

            # 2) logging.shutdown():全局 flush + close + remove 已注册 handler
            try:
                import logging as _L
                _L.shutdown()
            except Exception:
                pass

            # 3) 双保险:显式 close + remove launcher logger 上的 handler
            try:
                import logging as _L
                launcher_logger = _L.getLogger("comfyui_launcher")
                for h in list(launcher_logger.handlers):
                    try:
                        h.close()
                    except Exception:
                        pass
                    try:
                        launcher_logger.removeHandler(h)
                    except Exception:
                        pass
            except Exception:
                pass
        except Exception:
            # 最外层兜底:这一段任何意外都不能影响 launcher 退出
            pass

    def _on_app_quit_cleanup(self):
        # 日志清理放最前面:先把 launcher.log flush 完,再停可能还在 log 的 worker,
        # 让 worker 收尾的几条日志也能写盘。
        try:
            self._shutdown_log_handles()
        except Exception:
            pass
        try:
            w = getattr(self, "_ver_worker", None)
            if w and w.isRunning():
                try:
                    w.requestInterruption()
                except Exception:
                    pass
                try:
                    w.quit()
                except Exception:
                    pass
                try:
                    w.wait(1500)
                except Exception:
                    pass
        except Exception:
            pass
