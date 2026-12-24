from core.i18n import tr
import threading
import concurrent.futures
from pathlib import Path
from utils.common import run_hidden
from utils import pip as PIPUTILS


def refresh_version_info(app, scope: str = "all"):
    try:
        app.logger.info("开始获取版本信息")
    except Exception:
        pass
    if getattr(app, "_version_info_loading", False):
        return
    app._version_info_loading = True
    if scope == "all":
        for v in (
            app.comfyui_version,
            app.frontend_version,
            app.template_version,
            app.python_version,
            app.torch_version,
        ):
            v.set(tr("common.loading"))
    elif scope == "core_only":
        try:
            app.comfyui_version.set(tr("common.loading"))
        except Exception:
            pass
    elif scope == "front_only":
        try:
            app.frontend_version.set(tr("common.loading"))
        except Exception:
            pass
    elif scope == "template_only":
        try:
            app.template_version.set(tr("common.loading"))
        except Exception:
            pass
    elif scope == "selected":
        try:
            if app.update_core_var.get():
                app.comfyui_version.set(tr("common.loading"))
            if app.update_frontend_var.get():
                app.frontend_version.set(tr("common.loading"))
            if app.update_template_var.get():
                app.template_version.set(tr("common.loading"))
        except Exception:
            pass
    elif scope == "python_related":
        for v in (
            app.frontend_version,
            app.template_version,
            app.python_version,
            app.torch_version,
        ):
            try:
                v.set(tr("common.loading"))
            except Exception:
                pass

    def _post(fn):
        try:
            app.ui_post(fn)
        except Exception:
            try:
                app.root.after(0, fn)
            except Exception:
                pass

    def worker():
        try:
            # 多环境支持：读激活环境的 comfyui_root
            paths = app.get_active_paths() if hasattr(app, "get_active_paths") \
                else (app.config.get("paths", {}) if isinstance(getattr(app, "config", None), dict) else {})
            base = Path(paths.get("comfyui_root") or ".").resolve()
            root = (base / "ComfyUI").resolve()

            # Git 检查逻辑
            if scope != "python_related":
                git_cmd, git_source_text = app.resolve_git()
                repo_state = ""
                if git_cmd is None:
                    repo_state = tr("common.git_not_found")
                elif not root.exists():
                    repo_state = tr("common.comfyui_not_found")
                else:
                    try:
                        r_repo = run_hidden(
                            [git_cmd, "rev-parse", "--is-inside-work-tree"],
                            cwd=str(root),
                            capture_output=True,
                            text=True,
                            timeout=5,
                        )
                        if r_repo.returncode != 0 and "dubious ownership" in (
                            getattr(r_repo, "stderr", "") or ""
                        ):
                            try:
                                if getattr(app, "services", None) and getattr(
                                    app.services, "git", None
                                ):
                                    app.services.git.fix_unsafe_repo(str(root))
                                    r_repo = run_hidden(
                                        [git_cmd, "rev-parse", "--is-inside-work-tree"],
                                        cwd=str(root),
                                        capture_output=True,
                                        text=True,
                                        timeout=5,
                                    )
                            except Exception:
                                pass
                        repo_state = (
                            tr("version.git_ok")
                            if (
                                r_repo.returncode == 0
                                and r_repo.stdout.strip() == "true"
                            )
                            else tr("common.not_a_git_repository")
                        )
                    except Exception:
                        repo_state = tr("common.not_a_git_repository")
                git_text_to_show = (
                    repo_state
                    if repo_state in (tr("common.git_not_found"), tr("common.not_a_git_repository"), tr("common.comfyui_not_found"))
                    else git_source_text
                )
                _post(lambda: app.git_status.set(git_text_to_show))

                def _update_git_controls():
                    status = app.git_status.get()
                    disable = status in (tr("common.not_a_git_repository"), tr("common.comfyui_not_found"), tr("common.git_not_found"))
                    try:
                        if hasattr(app, "core_chk"):
                            app.core_chk.config(
                                state="disabled" if disable else "normal"
                            )
                        if hasattr(app, "front_chk"):
                            app.front_chk.config(
                                state="disabled" if disable else "normal"
                            )
                        if hasattr(app, "tpl_chk"):
                            app.tpl_chk.config(
                                state="disabled" if disable else "normal"
                            )
                        if hasattr(app, "batch_update_btn"):
                            app.batch_update_btn.config(
                                state="disabled" if disable else "normal"
                            )
                    except:
                        pass

                _post(_update_git_controls)

            core_needed = (
                (scope == "all")
                or (scope == "core_only")
                or (scope == "selected" and app.update_core_var.get())
            )
            executor = concurrent.futures.ThreadPoolExecutor(max_workers=4)
            futures = []

            def _submit(fn):
                try:
                    f = executor.submit(fn)
                    futures.append(f)
                except Exception:
                    pass

            try:
                if getattr(app, "logger", None):
                    app.logger.info(
                        "版本任务: core_needed=%s root_exists=%s git_path=%s",
                        str(core_needed),
                        str(root.exists()),
                        str(bool(app.git_path)),
                    )
            except Exception:
                pass
            if scope == "all" or scope == "python_related":

                def _python_ver():
                    try:
                        r = run_hidden(
                            [app.python_exec, "--version"],
                            capture_output=True,
                            text=True,
                            timeout=10,
                        )
                        if r.returncode == 0:
                            _post(
                                lambda v=r.stdout.strip().replace("Python ", ""): (
                                    app.python_version.set(v)
                                )
                            )
                        else:
                            _post(lambda: app.python_version.set(tr("common.fetch_failed")))
                    except Exception:
                        _post(lambda: app.python_version.set(tr("common.fetch_failed")))

                _submit(_python_ver)

                def _torch_ver():
                    try:
                        ver = PIPUTILS.get_package_version(
                            "torch", app.python_exec, logger=app.logger
                        )
                        if ver:
                            _post(lambda v=ver: app.torch_version.set(v))
                        else:
                            _post(lambda: app.torch_version.set(tr("common.not_installed")))
                    except Exception:
                        _post(lambda: app.torch_version.set(tr("common.fetch_failed")))

                _submit(_torch_ver)
            if (
                scope == "all"
                or scope == "front_only"
                or scope == "python_related"
                or (scope == "selected" and app.update_frontend_var.get())
            ):

                def _front_ver():
                    try:
                        ver = PIPUTILS.get_package_version(
                            "comfyui-frontend-package",
                            app.python_exec,
                            logger=app.logger,
                        )
                        if ver:
                            _post(lambda v=ver: app.frontend_version.set(v))
                        else:
                            _post(lambda: app.frontend_version.set(tr("common.not_installed")))
                    except Exception:
                        _post(lambda: app.frontend_version.set(tr("common.fetch_failed")))

                _submit(_front_ver)
            if (
                scope == "all"
                or scope == "template_only"
                or scope == "python_related"
                or (scope == "selected" and app.update_template_var.get())
            ):

                def _tpl_ver():
                    try:
                        ver = PIPUTILS.get_package_version(
                            "comfyui-workflow-templates",
                            app.python_exec,
                            logger=app.logger,
                        )
                        if ver:
                            _post(lambda v=ver: app.template_version.set(v))
                        else:
                            _post(lambda: app.template_version.set(tr("common.not_installed")))
                    except Exception:
                        _post(lambda: app.template_version.set(tr("common.fetch_failed")))

                _submit(_tpl_ver)
            if core_needed and root.exists() and app.git_path:

                def _core_ver():
                    try:
                        try:
                            if getattr(app, "logger", None):
                                app.logger.info(
                                    "内核版本: describe 开始 cwd=%s git=%s",
                                    str(root),
                                    str(app.git_path),
                                )
                        except Exception:
                            pass

                        # 获取 commit hash
                        commit = ""
                        try:
                            r2 = run_hidden(
                                [app.git_path, "rev-parse", "--short", "HEAD"],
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
                                [app.git_path, "describe", "--tags", "--exact-match", "HEAD"],
                                cwd=str(root),
                                capture_output=True,
                                text=True,
                                timeout=8,
                            )
                            if r3.returncode != 0 and "dubious ownership" in (
                                getattr(r3, "stderr", "") or ""
                            ):
                                try:
                                    if getattr(app, "services", None) and getattr(
                                        app.services, "git", None
                                    ):
                                        app.services.git.fix_unsafe_repo(str(root))
                                        r3 = run_hidden(
                                            [app.git_path, "describe", "--tags", "--exact-match", "HEAD"],
                                            cwd=str(root),
                                            capture_output=True,
                                            text=True,
                                            timeout=8,
                                        )
                                except Exception:
                                    pass
                            if r3.returncode == 0:
                                exact_tag = r3.stdout.strip()
                        except Exception:
                            pass

                        # 获取日期
                        date_str = None
                        try:
                            r4 = run_hidden(
                                [app.git_path, "log", "-1", "--format=%cs", "HEAD"],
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

                        def _set():
                            try:
                                if hasattr(app, "comfyui_commit"):
                                    app.comfyui_commit.set(display)
                            except Exception:
                                pass
                            try:
                                app.comfyui_version.set(display)
                            except Exception:
                                pass
                            try:
                                if getattr(app, "logger", None):
                                    app.logger.info(
                                        "本地内核版本: tag=%s commit=%s display=%s",
                                        exact_tag,
                                        commit,
                                        display,
                                    )
                            except Exception:
                                pass

                        _post(_set)
                    except Exception:
                        _post(lambda: app.comfyui_version.set(tr("common.not_found")))

                _submit(_core_ver)
            elif core_needed:
                try:
                    msg = (
                        tr("common.git_not_found")
                        if not app.git_path
                        else (tr("common.comfyui_not_found") if not root.exists() else tr("common.not_found"))
                    )
                    _post(lambda m=msg: app.comfyui_version.set(m))
                except Exception:
                    _post(lambda: app.comfyui_version.set(tr("common.not_found")))
            try:
                executor.shutdown(wait=False)
            except Exception:
                pass
        finally:
            app._version_info_loading = False

    threading.Thread(target=worker, daemon=True).start()

    def _watchdog():
        try:
            import time

            time.sleep(10)

            def _fix():
                try:
                    if (app.python_version.get() or "").startswith(tr("common.loading_2")):
                        app.python_version.set(tr("common.fetch_failed"))
                    if (app.torch_version.get() or "").startswith(tr("common.loading_2")):
                        app.torch_version.set(tr("common.fetch_failed"))
                    if (app.frontend_version.get() or "").startswith(tr("common.loading_2")):
                        app.frontend_version.set(tr("common.fetch_failed"))
                    if (app.template_version.get() or "").startswith(tr("common.loading_2")):
                        app.template_version.set(tr("common.fetch_failed"))
                    if (app.comfyui_version.get() or "").startswith(tr("common.loading_2")):
                        app.comfyui_version.set(tr("common.not_found"))
                except Exception:
                    pass

            _post(_fix)
            app._version_info_loading = False
        except Exception:
            app._version_info_loading = False

    try:
        threading.Thread(target=_watchdog, daemon=True).start()
    except Exception:
        pass
