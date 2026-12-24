from core.i18n import tr
import os
from pathlib import Path
from utils import paths as PATHS
from PyQt5 import QtWidgets
from ui_qt.widgets.dialog_helper import DialogHelper

def open_dir(app, path: Path):
    try:
        app.logger.info("打开目录: %s", str(path))
    except Exception:
        pass
    path.mkdir(parents=True, exist_ok=True)
    if path.exists():
        os.startfile(str(path))
    else:
        DialogHelper.show_warning(None, tr("plugin.folder_not_found"), tr("models.folder_not_found", base_path=path))

def open_file(app, path: Path):
    try:
        app.logger.info("打开文件: %s", str(path))
    except Exception:
        pass
    if path.exists():
        os.startfile(str(path))
    else:
        DialogHelper.show_warning(None, tr("h3.file_not_found"), tr("package_update.file_not_found", source=path))

def _active_paths(app):
    """多环境支持：读激活环境的 paths 子 dict。"""
    if hasattr(app, "get_active_paths"):
        return app.get_active_paths()
    return app.config.get("paths", {}) if isinstance(getattr(app, "config", None), dict) else {}


def open_root_dir(app):
    root = PATHS.get_comfy_root(_active_paths(app))
    open_dir(app, root)

def open_logs_file(app):
    root = PATHS.get_comfy_root(_active_paths(app))
    open_file(app, PATHS.logs_file(root))

def open_input_dir(app):
    root = PATHS.get_comfy_root(_active_paths(app))
    open_dir(app, PATHS.input_dir(root))

def open_output_dir(app):
    root = PATHS.get_comfy_root(_active_paths(app))
    open_dir(app, PATHS.output_dir(root))

def open_plugins_dir(app):
    root = PATHS.get_comfy_root(_active_paths(app))
    open_dir(app, PATHS.plugins_dir(root))

def open_workflows_dir(app):
    base = PATHS.get_comfy_root(_active_paths(app))
    wf = PATHS.workflows_dir(base)
    try:
        app.logger.info("打开工作流目录: %s", str(wf))
    except Exception:
        pass
    if wf.exists():
        os.startfile(str(wf))
    else:
        DialogHelper.show_info(None, tr("common.notice"), tr("ui_actions.save_a_workflow_first_to_create"))
def open_launcher_log(app):
    try:
        from pathlib import Path
        p = Path.cwd() / "launcher" / "launcher.log"
    except Exception:
        try:
            p = Path("launcher/launcher.log")
        except Exception:
            p = None
    if p and p.exists():
        os.startfile(str(p))
    else:
        DialogHelper.show_info(None, tr("common.notice"), tr("ui_actions.launcher_log_not_found_launcher_launcher"))
def open_web(app):
    url = f"http://127.0.0.1:{app.custom_port.get() or '8188'}"
    try:
        app.logger.info("打开网页: %s", url)
    except Exception:
        pass
    import webbrowser
    mode = "default"
    try:
        mode = (app.browser_open_mode.get() or "default").strip()
    except Exception:
        try:
            mode = (app.config.get("launch_options", {}).get("browser_open_mode") or "default").strip()
        except Exception:
            mode = "default"
    mode = mode.lower()
    if mode in ("disable", "none"):
        mode = "none"
    elif mode in ("webbrowser", "custom"):
        mode = "custom"
    else:
        mode = "default"
    if mode == "none":
        return
    if mode == "custom":
        path = ""
        try:
            path = (app.custom_browser_path.get() or "").strip()
        except Exception:
            try:
                path = (app.config.get("launch_options", {}).get("custom_browser_path") or "").strip()
            except Exception:
                path = ""
        if path:
            try:
                webbrowser.register("custom-browser", None, webbrowser.BackgroundBrowser(path))
                b = webbrowser.get("custom-browser")
                b.open(url)
                return
            except Exception:
                pass
        DialogHelper.show_info(None, tr("common.notice"), tr("ui_actions.custom_browser_unavailable_using_the_default"))
    webbrowser.open(url)


def package_logs(app, parent=None):
    """Prompt the user for a save location, then bundle launcher + ComfyUI logs.

    Returns the resulting zip ``Path`` on success, ``None`` if the user
    cancelled the dialog, or ``False`` if packaging itself failed.
    """
    from datetime import datetime as _dt
    from services.log_package_service import create_log_package

    default_dir = Path.cwd() / "launcher" / "logs"
    try:
        default_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    default_name = f"comfyui-logs-{_dt.now().strftime('%Y%m%d_%H%M%S')}.zip"
    default_path = str(default_dir / default_name)

    path_str, _ = QtWidgets.QFileDialog.getSaveFileName(
        parent,
        tr("ui_actions.save_log_archive"),
        default_path,
        tr("ui_actions.zip_files_zip"),
    )
    if not path_str:
        return None  # user cancelled

    try:
        return create_log_package(app, Path(path_str))
    except Exception as e:
        try:
            app.logger.error("日志打包失败: %s", e)
        except Exception:
            pass
        return False
