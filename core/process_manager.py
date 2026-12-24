"""
负责管理 ComfyUI 子进程的启动、停止、监控和状态刷新。
从 comfyui_launcher_enhanced.py 中提取。
"""

from core.i18n import tr
import os
import shutil
import subprocess
import threading
import locale
import logging
from pathlib import Path

from core.probe import is_http_reachable, find_pids_by_port_safe, is_comfyui_pid
from core.kill import kill_pids
from core.process_events import emit_event, ProcessEvent
try:
    from ui_qt.widgets.dialog_helper import DialogHelper
except Exception:
    DialogHelper = None
from utils.common import run_hidden

# 尝试导入 psutil，如果失败则在相关功能中回退
try:
    import psutil  #
except ImportError:
    psutil = None


class ProcessManager:
    def __init__(self, app):
        """
        初始化进程管理器。
        :param app: 主 ComfyUILauncherEnhanced 实例的引用。
        """
        self.app = app
        self.comfyui_process = None
        self._stopping = False
        self._probe_cache = None  # (running: bool, monotonic_ts: float)
        self._probe_cache_ttl_idle = 5.0
        self._refresh_in_flight = False
        self._refresh_pending = False
        self._launch_cancel = threading.Event()
        self._launch_spawn_lock = threading.Lock()
        self._launch_on_ready = None
        self._launch_observer = None

    def _post_to_ui(self, fn):
        try:
            self.app.ui_post(fn)
        except Exception:
            try:
                self.app.root.after(0, fn)
            except Exception:
                pass

    def toggle_comfyui(self, *, on_ready=None):
        # 防抖与状态保护：启动进行中时弹窗确认是否取消启动(而非静默忽略),
        # 让用户能中止一次误启动。停止过程中仍静默忽略(停止是幂等快速操作,
        # 重复点没有意义,反而可能干扰)。
        try:
            if getattr(self, "_stopping", False):
                return
            if getattr(self.app, "_launching", False):
                try:
                    self.app.logger.info("启动中再次点击:询问用户是否取消启动")
                except Exception:
                    pass
                cancel = self._ask_yes_no(
                    tr("process_manager.starting"),
                    tr("process_manager.comfyui_is_starting_cancel_startup"),
                    default=False,
                    event=ProcessEvent.STARTING,
                    yes_text=tr("process_manager.cancel_startup"),
                    no_text=tr("process_manager.continue_startup"),
                    destructive=True,
                )
                if cancel:
                    try:
                        self.app.logger.info("用户确认取消启动,执行停止")
                    except Exception:
                        pass
                    self.stop_comfyui()
                return
            # 停止过程中静默忽略点击(停止幂等,重复点无意义)
            if getattr(self, "_stopping", False):
                try:
                    self.app.logger.warning("忽略重复点击：正在停止中")
                except Exception:
                    pass
                return
        except Exception:
            pass
        try:
            self.app.logger.info("点击一键启动/停止")
        except Exception:
            pass

        # 优先基于按钮状态判断（状态机模式），避免重新检测导致状态不同步
        # 状态: "idle" = 未运行, "running" = 运行中, "starting" = 操作中
        btn_state = getattr(self.app.big_btn, "_state", "idle")
        if btn_state == "running":
            # 按钮显示"停止"，用户点击 → 执行停止
            self.stop_comfyui()
            return
        elif btn_state == "starting":
            # 正在操作中，忽略点击
            return

        # 先记录启动任务并更新按钮，然后返回事件循环让 Qt 绘制。
        # HTTP/端口扫描放后台；弹窗、按钮更新仍由 UI 线程处理。
        self._launch_on_ready = on_ready
        try:
            self.app._launching = True
            self._launch_cancel = threading.Event()
            self.app.big_btn.set_state("starting")
            self.app.big_btn.set_display(tr("common.starting"), tr("common.click_to_stop"))
        except Exception:
            pass

        cancel = self._launch_cancel
        try:
            port = (self.app.custom_port.get() or "8188").strip()
        except Exception:
            port = "8188"

        def probe():
            try:
                running = bool(self.comfyui_process and self.comfyui_process.poll() is None)
                if not running:
                    running = is_http_reachable(self.app, _log=False)
                if cancel.is_set():
                    return
                pids = [] if running else find_pids_by_port_safe(port)
                self._post_to_ui(lambda: self._finish_launch_probe(cancel, running, pids, port))
            except Exception as exc:
                self._post_to_ui(lambda msg=str(exc): self.on_start_failed(msg)
                                 if not cancel.is_set() else None)

        self._preflight_thread = threading.Thread(target=probe, daemon=True)
        try:
            self._preflight_thread.start()
        except Exception as exc:
            self.on_start_failed(str(exc))

    def _finish_launch_probe(self, cancel, running, pids, port):
        if cancel.is_set() or cancel is not self._launch_cancel:
            return

        def _show_idle():
            self._launch_on_ready = None
            self.app._launching = False
            self.app.big_btn.set_state("idle")
            self.app.big_btn.set_display(tr("launch.start"))

        # 如果检测到运行但按钮状态是 idle，说明状态不同步，先修正状态
        if running:
            if getattr(self, "_launch_on_ready", None) is not None:
                # 联启动作不能沿用普通 toggle 的停止分支。用户可从首页再启动所选服务。
                self._launch_on_ready = None
                self.app._launching = False
                self._apply_running_state(True)
                return
            try:
                self.app.big_btn.set_state("running")
                self.app.big_btn.set_display(tr("common.running_2"), tr("common.click_to_stop"))
            except Exception:
                pass
            # 然后执行停止
            self.app._launching = False
            self.stop_comfyui()
            return

        if pids:
            pid_text = ", ".join(map(str, pids)) if pids else tr("common.unknown")
            proceed_open = self._ask_yes_no(
                tr("process_manager.port_in_use"),
                tr("process_manager.port_is_in_use_pid_open", port=port, pid_text=pid_text),
                default=True,
                event=ProcessEvent.STARTING,
                yes_text=tr("common.open_in_browser"),
                no_text=tr("process_manager.do_not_open"),
            )
            if proceed_open:
                _show_idle()
                try:
                    self.app.open_comfyui_web()
                except Exception:
                    pass
                return
            else:
                restart = self._ask_yes_no(
                    tr("process_manager.port_in_use"),
                    tr("process_manager.stop_the_existing_instance_and_start"),
                    default=False,
                    event=ProcessEvent.STARTING,
                    yes_text=tr("process_manager.stop_and_restart"),
                    no_text=tr("common.cancel"),
                    destructive=True,
                )
                if restart:
                    try:
                        self.stop_all_comfyui_instances()
                    except Exception:
                        pass
                    self.start_comfyui()
                    return
                else:
                    try:
                        self.app.logger.warning("端口占用，用户取消重启: %s", port)
                    except Exception:
                        pass
                    _show_idle()
                    return
        # 未占用则正常启动
        self.start_comfyui()

    def start_comfyui(self, *, check_port=False):
        if not getattr(self.app, "_launching", False):
            self._launch_cancel = threading.Event()
        self.app._launching = True
        self.app.big_btn.set_state("starting")
        self.app.big_btn.set_display(tr("common.starting"), tr("common.click_to_stop"))
        cancel = self._launch_cancel
        self._prepare_thread = threading.Thread(
            target=self._prepare_launch, args=(cancel, check_port), daemon=True,
        )
        try:
            self._prepare_thread.start()
        except Exception as exc:
            self.on_start_failed(str(exc))

    def inspect_comfyui_queue(self):
        """Find this environment's ComfyUI and inspect its queue off the UI thread."""
        from core.cli import pidfile
        from core.probe import comfyui_queue_has_jobs, owns_comfyui_pid

        path = self.app.get_active_paths().get("comfyui_root")
        if not path:
            return None, None
        root = Path(path)
        env_id = self.app.config.get("active_env_id")
        recorded = pidfile.read(pidfile.default_path(self.app._cwd))
        try:
            port = int(str(self.app.custom_port.get() or "8188").strip())
        except ValueError:
            port = 8188
        other_pid = None
        if recorded:
            if recorded.get("env_id") not in (None, env_id):
                other_pid = recorded["pid"]
            elif isinstance(recorded.get("port"), int) and owns_comfyui_pid(root, recorded["pid"]):
                port = recorded["port"]
        pids = [pid for pid in find_pids_by_port_safe(str(port))
                if pid != other_pid and owns_comfyui_pid(root, pid)]
        if len(pids) == 1:
            return (env_id, pids[0], port), comfyui_queue_has_jobs(port)
        proc = self.comfyui_process
        if proc and proc.pid != other_pid and proc.poll() is None and owns_comfyui_pid(root, proc.pid):
            return (env_id, proc.pid, port), None
        return None, None

    def start_comfyui_for_service(self, on_status):
        """Start only, never toggle or interrupt an existing ComfyUI launch."""
        if self._stopping or getattr(self.app, "_launching", False):
            on_status("busy", tr("process_manager.comfyui_is_starting_or_stopping_try"))
            return
        if self.comfyui_process and self.comfyui_process.poll() is None:
            on_status("busy", tr("process_manager.comfyui_is_already_running_wait_until"))
            return
        self._launch_observer = on_status
        self.start_comfyui(check_port=True)

    def _report_launch(self, phase, detail=""):
        observer = self._launch_observer
        if phase != "starting":
            self._launch_observer = None
        if observer is not None:
            try:
                observer(phase, detail)
            except Exception:
                logging.getLogger(__name__).exception("更新 ComfyUI 启动状态失败")

    def restart_comfyui_when_idle(self, target, on_refused, *, on_status=None):
        """Recheck before stopping. Only report startup for the replacement process."""
        from core.cli.pidfile import is_alive
        from core.companion.proctree import kill_tree
        from core.probe import clear_port_pid_cache
        from core.runner_stop import _stop_console_log_window, _stop_tracked_process
        from time import monotonic, sleep

        if self._stopping or getattr(self.app, "_launching", False):
            on_refused(tr("process_manager.comfyui_is_starting_or_stopping_try_2"))
            return
        env_id = target[0] if target is not None else self.app.config.get("active_env_id")
        self._stopping = True
        self.app.big_btn.set_state("starting")
        self.app.big_btn.set_display(tr("process_manager.restarting"))

        def finish(error):
            self._stopping = False
            if getattr(self.app, "_shutting_down", False):
                return
            if error:
                self.refresh_running_status_async()
                on_refused(error)
            elif self.app.config.get("active_env_id") != env_id:
                self.refresh_running_status_async()
                on_refused(tr("process_manager.return_to_the_original_environment_before"))
            else:
                _stop_console_log_window(self)
                self.on_process_ended()
                self._launch_observer = on_status
                self._report_launch("starting")
                self.start_comfyui()

        def restart():
            try:
                clear_port_pid_cache()
                current, jobs = self.inspect_comfyui_queue()
                if (self.app.config.get("active_env_id") != env_id
                        or (target is not None and current != target)
                        or (current is not None and current[0] != env_id)):
                    return tr("process_manager.environment_or_process_changed_check_before")
                if current is None:
                    return tr("process_manager.cannot_locate_the_current_comfyui_process")
                if jobs is True:
                    return tr("h3.wait_for_active_and_queued_jobs")
                if jobs is None:
                    return tr("h3.could_not_verify_that_the_comfyui")
                pid = current[1]
                tracked = self.comfyui_process
                if tracked and tracked.pid == pid:
                    _stop_tracked_process(self.app, self)
                else:
                    kill_tree(pid)
                deadline = monotonic() + 3
                while is_alive(pid) and monotonic() < deadline:
                    sleep(0.1)
                if is_alive(pid):
                    return tr("process_manager.could_not_stop_comfyui_try_again")
                clear_port_pid_cache()
            except Exception as exc:
                self.app.logger.warning("重启 ComfyUI 失败: %s", exc)
                return tr("process_manager.could_not_restart_comfyui_check_the")
            return ""

        def worker():
            error = restart()
            self._post_to_ui(lambda: finish(error))

        try:
            threading.Thread(target=worker, daemon=True).start()
        except Exception:
            finish(tr("process_manager.could_not_begin_restart_try_again"))

    def _prepare_launch(self, cancel, check_port=False):
        if cancel.is_set():
            return
        def failed(message):
            def show():
                if not cancel.is_set():
                    self.on_start_failed(message)
                    self._show_error(tr("companion_launch.startup_failed"), message)
            self._post_to_ui(show)

        try:
            # A service prompt can stay open while an external instance starts.
            # Unlike the home toggle, never offer to stop the existing listener.
            if check_port:
                port = str(self.app.custom_port.get() or "8188").strip()
                if is_http_reachable(self.app, _log=False, port=port):
                    self._post_to_ui(lambda: self.on_start_success() if not cancel.is_set() else None)
                    return
                if find_pids_by_port_safe(port):
                    failed(tr("process_manager.port_in_use_comfyui_is_not", port=port))
                    return
            from core.launcher_cmd import build_launch_params

            cmd, env, run_cwd, py, main = build_launch_params(self.app)
            try:
                if getattr(self.app, "services", None):
                    self.app.services.runtime.pre_start_up()
            except Exception:
                pass
            if not py.exists():
                failed(tr("process_manager.python_not_found", py=py))
                return
            if not main.exists():
                failed(tr("process_manager.entry_point_not_found", main=main))
                return
            try:
                from pathlib import Path as _P

                rver = run_hidden(
                    [str(py), "--version"], capture_output=True, text=True, timeout=0.8
                )
                if rver.returncode != 0:
                    failed(tr("process_manager.cannot_run_python", py=py))
                    return
            except Exception as _e:
                failed(str(_e))
                return
            try:
                _gd = getattr(self.app, "gpu_device", None)
                _gdv = -1
                if _gd is not None:
                    try:
                        _gdv = int(_gd.get())
                    except Exception:
                        _gdv = -1
                self.app.logger.info(
                    "gpu: 解析结果 gpu_device=%s (%s)",
                    _gdv, ("不传 --cuda-device" if _gdv < 0 else f"将追加 --cuda-device {_gdv}"),
                )
            except Exception:
                pass
            try:
                self.app.logger.info("启动命令: %s", " ".join(cmd))
            except Exception:
                pass
            try:
                self.app.logger.info(
                    "环境变量(HF_ENDPOINT): %s", env.get("HF_ENDPOINT", "")
                )
            except Exception:
                pass
            try:
                self.app.logger.info(
                    "环境变量(GITHUB_ENDPOINT): %s", env.get("GITHUB_ENDPOINT", "")
                )
            except Exception:
                pass
            from core.runner_start import start as run_start
            # 计算 ComfyUI 日志路径,让 spawn 时把 stdout/stderr 重定向过去
            # LogViewerPage tail 同一个文件,实时日志才能看到内容
            try:
                from utils.paths import comfy_root_from_config, logs_file as _logs_file
                _comfy_root = comfy_root_from_config(self.app.config)
                _log_path = _logs_file(_comfy_root)
            except Exception:
                _log_path = None

            self._post_to_ui(lambda: run_start(self.app, self, cmd, env, run_cwd, log_path=_log_path)
                             if not cancel.is_set() else None)
        except Exception as e:
            failed(str(e))

    def on_start_success(self, *, ready=True):
        on_ready, self._launch_on_ready = getattr(self, "_launch_on_ready", None), None
        self.app._launching = False
        self._invalidate_probe_cache()
        try:
            self.app.logger.info("ComfyUI 启动成功")
        except Exception:
            pass
        self._apply_running_state(True)
        self._report_launch("ready" if ready else "timeout")
        if on_ready is not None and not ready:
            logging.getLogger(__name__).warning("ComfyUI 未在启动超时前就绪，已跳过联启动作")
        elif on_ready is not None:
            try:
                on_ready()
            except Exception:
                logging.getLogger(__name__).exception("启动所选进阶服务失败")
        try:
            mode = (self.app.browser_open_mode.get() or "default").strip()
        except Exception:
            try:
                mode = (
                    self.app.config.get("launch_options", {}).get("browser_open_mode")
                    or "default"
                ).strip()
            except Exception:
                mode = "default"
        try:
            mode = mode.lower()
        except Exception:
            mode = "default"
        if mode in ("disable", "none"):
            mode = "none"
        elif mode in ("webbrowser", "custom"):
            mode = "custom"
        else:
            mode = "default"
        if mode == "custom":
            # runner_start 已通过 /system_stats 确认就绪，直接打开浏览器
            try:
                self.app.open_comfyui_web()
            except Exception:
                pass

    def on_start_failed(self, error):  #
        self._launch_on_ready = None
        self.app._launching = False
        self._report_launch("failed", str(error))
        self._invalidate_probe_cache()
        try:
            self.app.logger.error("ComfyUI 启动失败: %s", error)
        except Exception:
            pass
        self.app.big_btn.set_state("idle")
        self.app.big_btn.set_display(tr("launch.start"))
        self.comfyui_process = None

    def stop_comfyui(self):  #
        # 防止重复触发停止
        if getattr(self, "_stopping", False):
            return True
        self._stopping = True
        self._launch_on_ready = None
        cancelling = bool(getattr(self.app, "_launching", False))
        self._launch_cancel.set()
        self._report_launch("cancelled")
        self._invalidate_probe_cache()

        try:
            self.app.big_btn.set_state("starting")
            self.app.big_btn.set_display(tr("common.stopping"))
        except Exception:
            pass

        def _bg():
            try:
                # 与 spawn 串行：取消早于 spawn 则不再创建；晚于 spawn 则停掉新进程。
                with self._launch_spawn_lock:
                    if cancelling and self.comfyui_process is None:
                        def cancelled():
                            self.app._launching = False
                            self.app.big_btn.set_state("idle")
                            self.app.big_btn.set_display(tr("launch.start"))
                        self._post_to_ui(cancelled)
                        return
                try:
                    from core.runner_stop import stop as run_stop
                    import time

                    killed = False
                    try:
                        # 若未跟踪到子进程，先尝试全局关闭（适配外部启动实例）
                        if not (
                            self.comfyui_process and self.comfyui_process.poll() is None
                        ):
                            try:
                                self.app.stop_all_comfyui_instances()
                            except Exception:
                                pass
                    except Exception:
                        pass
                    killed = run_stop(self.app, self)

                    # 等待进程真正结束（最多 3 秒），只看 Popen.poll()。
                    # 循环里不再探测 HTTP：进程已死时 urlopen 会卡在 socket
                    # TIME_WAIT 上，单次 0.4–1.9s × 50 次能拖到 90s+ ——
                    # 这正是之前「点完停止要等半天」的根因。
                    # 端口是否真的释放，统一交给 on_process_ended 一次性探测。
                    for _ in range(30):
                        try:
                            if (
                                self.comfyui_process
                                and self.comfyui_process.poll() is None
                            ):
                                time.sleep(0.1)
                                continue
                        except Exception:
                            pass
                        break

                    try:
                        # 再次确认最终状态：仅看 Popen.poll()。
                        # 删除原本在 else 分支里多余的 is_http_reachable 探测——
                        # on_process_ended 内部还会再做一次，重复且无意义。
                        final_running = False
                        try:
                            if (
                                self.comfyui_process
                                and self.comfyui_process.poll() is None
                            ):
                                final_running = True
                        except Exception:
                            pass

                        if not final_running:
                            self._post_to_ui(self.on_process_ended)
                        else:
                            self._post_to_ui(self._refresh_running_status)
                    except Exception:
                        pass
                except Exception:
                    pass
            finally:
                self._stopping = False

        try:
            self._stop_thread = threading.Thread(target=_bg, daemon=True)
            self._stop_thread.start()
        except Exception:
            self._stopping = False
        return True

    def stop_comfyui_sync(self):
        self._launch_on_ready = None
        cancelling = bool(getattr(self.app, "_launching", False))
        self._launch_cancel.set()
        self._report_launch("cancelled")
        with self._launch_spawn_lock:
            if cancelling and self.comfyui_process is None:
                self.app._launching = False
                self.app.big_btn.set_state("idle")
                self.app.big_btn.set_display(tr("launch.start"))
                return True
        try:
            self.app.big_btn.set_state("starting")
            self.app.big_btn.set_display(tr("common.stopping"))
        except Exception:
            pass
        try:
            from core.runner_stop import stop as run_stop
        except Exception:
            return False
        try:
            if not (self.comfyui_process and self.comfyui_process.poll() is None):
                try:
                    self.app.stop_all_comfyui_instances()
                except Exception:
                    pass
        except Exception:
            pass
        killed = run_stop(self.app, self)
        try:
            import time

            # 与 stop_comfyui 保持一致：循环里只看 Popen.poll()，
            # 不做 HTTP 探测（端口是否释放由 on_process_ended 一次探测决定）。
            for _ in range(30):
                try:
                    if self.comfyui_process and self.comfyui_process.poll() is None:
                        time.sleep(0.1)
                        continue
                except Exception:
                    pass
                break
        except Exception:
            pass
        running = False
        try:
            if self.comfyui_process and self.comfyui_process.poll() is None:
                running = True
            if not running:
                self.on_process_ended()
            else:
                self._refresh_running_status()
        except Exception:
            pass
        return not running

    def _show_error(self, title, msg):
        # Emit error event instead of showing dialog
        emit_event(ProcessEvent.ERROR, {"error": msg})
        try:
            if getattr(self.app, "headless", False):
                try:
                    self.app.logger.error(f"{title}: {msg}")
                except Exception:
                    pass
                return
            try:
                # Fallback to PyQt5 dialog if not headless
                from PyQt5 import QtWidgets

                QtWidgets.QMessageBox.critical(None, title, msg)
            except Exception:
                try:
                    self.app.logger.error(f"{title}: {msg}")
                except Exception:
                    pass
        except Exception:
            try:
                self.app.logger.error(f"{title}: {msg}")
            except Exception:
                pass

    def _ask_yes_no(
        self,
        title: str,
        msg: str,
        default: bool = True,
        event: ProcessEvent | None = None,
        yes_text: str = tr("dialog_helper.yes"),
        no_text: str = tr("dialog_helper.no"),
        destructive: bool = False,
    ) -> bool:
        """统一弹窗的 Yes/No 确认 (走 DialogHelper, 与项目其它弹窗风格一致).

        headless (CLI / 自动化) 直接返回 default, 不弹窗.
        PyQt5 / DialogHelper 不可用时也走 default 兜底.
        """
        if event:
            emit_event(event)
        # headless / 无 GUI 路径
        try:
            if getattr(self.app, "headless", False):
                return default
        except Exception:
            pass
        if DialogHelper is None:
            return default
        parent = None
        try:
            parent = (
                getattr(self.app, "root", None)
                or getattr(self.app, "big_btn", None)
                or getattr(self.app, "main_window", None)
            )
        except Exception:
            parent = None
        try:
            return bool(
                DialogHelper.show_confirmation(
                    parent,
                    title,
                    msg,
                    yes_text=yes_text,
                    no_text=no_text,
                    destructive=destructive,
                )
            )
        except Exception:
            return default

    def _find_pids_by_port_safe(self, port_str):  #
        # 解析端口并通过 psutil 或 netstat 查找 PID 列表
        try:
            port = int(port_str)
        except Exception:
            return []
        # 优先使用 psutil
        if psutil:
            try:
                pids = set()
                try:
                    for conn in psutil.net_connections(kind="inet"):  #
                        try:
                            if conn.laddr and conn.laddr.port == port:
                                if conn.status in (
                                    "LISTEN",
                                    "ESTABLISHED",
                                ):  # 监听或连接中
                                    if conn.pid:
                                        pids.add(conn.pid)
                        except Exception:
                            pass
                except Exception:
                    pass
                if pids:
                    return list(pids)
            except Exception:
                pass
        # 回退到 netstat 解析（Windows）
        try:
            import subprocess
            import re

            cmd = ["netstat", "-ano"]
            # 使用系统首选编码并忽略解码错误，且隐藏子进程窗口
            preferred_enc = locale.getpreferredencoding(False) or "utf-8"  #
            r = run_hidden(
                cmd,
                capture_output=True,
                text=True,
                encoding=preferred_enc,
                errors="ignore",
            )
            if r.returncode == 0 and r.stdout:
                pids = set()
                # 只认 TCP 的 LISTENING 或 ESTABLISHED，避免 TIME_WAIT/Close 等状态误判
                pattern_tcp = re.compile(  #
                    rf"^\s*TCP\s+\S+:{port}\s+\S+:\S+\s+(LISTENING|ESTABLISHED)\s+(\d+)\s*$",
                    re.IGNORECASE,
                )
                for line in r.stdout.splitlines():
                    m = pattern_tcp.match(line)
                    if m:
                        try:
                            _pid = int(m.group(2))
                            if _pid > 0:
                                pids.add(_pid)
                        except Exception:
                            pass
                # 不再统计 UDP（ComfyUI 使用 HTTP/TCP），以减少误判
                return list(pids)
        except Exception:
            pass
        return []

    def _is_comfyui_pid(self, pid: int) -> bool:  # **修正后的代码块**
        # 通过 cmdline/exe/cwd 多重特征判断是否为 ComfyUI 相关进程
        if psutil:
            try:
                p = psutil.Process(pid)  #
                # 成功获取进程对象 p，在其内部安全获取属性
                try:
                    cmdline = " ".join(p.cmdline()).lower()
                except Exception:
                    cmdline = ""
                try:
                    exe = (p.exe() or "").lower()
                except Exception:
                    exe = ""
                try:
                    cwd = (p.cwd() or "").lower()
                except Exception:
                    cwd = ""

                # 关键特征：main.py、comfyui 字样。
                if "main.py" in cmdline and (
                    "comfyui" in cmdline or "windows-standalone-build" in cmdline
                ):
                    return True
                if "comfyui" in cmdline or "comfyui" in exe or "comfyui" in cwd:
                    return True
            except (psutil.NoSuchProcess, Exception):
                # 进程不存在或获取信息失败，跳过 psutil 检查
                pass

        # 回退：使用 wmic 获取命令行（在部分 Windows 环境可用）
        if os.name == "nt":
            try:
                # 首次检测 wmic 是否存在并缓存结果；不存在则不再尝试，避免日志噪音
                try:
                    if getattr(self.app, "_wmic_available", None) is None:
                        # 确保 app 对象上有 _wmic_available 属性
                        self.app._wmic_available = bool(shutil.which("wmic"))  #
                except Exception:
                    self.app._wmic_available = False

                if self.app._wmic_available:
                    # 避免路径访问异常导致整个方法中断
                    try:
                        # 多环境支持：读激活环境的 comfyui_root
                        paths = self.app.get_active_paths() if hasattr(self.app, "get_active_paths") \
                            else self.app.config.get("paths", {})
                        base = Path(paths.get("comfyui_root") or ".").resolve()
                        comfy_root = str((base / "ComfyUI").resolve()).lower()
                    except Exception:
                        comfy_root = None

                    preferred_enc = locale.getpreferredencoding(False) or "utf-8"  #
                    try:
                        r = run_hidden(
                            [  #
                                "wmic",
                                "process",
                                "where",
                                f"ProcessId={pid}",
                                "get",
                                "CommandLine",
                                "/format:list",
                            ],
                            capture_output=True,
                            text=True,
                            encoding=preferred_enc,
                            errors="ignore",
                        )
                        if r.returncode == 0 and r.stdout:
                            out = r.stdout.lower()
                            if (
                                ("comfyui" in out)
                                or ("main.py" in out)
                                or (comfy_root and comfy_root in out)
                            ):
                                return True
                    except FileNotFoundError:
                        # 运行期确认 wmic 不存在，则标记为不可用，后续不再尝试
                        self.app._wmic_available = False
                    except Exception:
                        pass
            except Exception:
                pass

        return False

    def _kill_pids(self, pids):  #
        # 优先使用 psutil 优雅终止，失败则回退到 taskkill
        try:
            self.app.logger.info("准备终止进程列表: %s", ", ".join(map(str, pids)))
        except Exception:
            pass
        killed_any = False
        if psutil:
            try:
                procs_to_wait = []
                for pid in pids:
                    try:
                        p = psutil.Process(pid)  #
                        p.terminate()
                        procs_to_wait.append(p)
                        try:
                            self.app.logger.info("发送terminate信号: PID=%s", str(pid))
                        except Exception:
                            pass
                    except Exception:
                        pass
                if procs_to_wait:
                    # 批量等待
                    gone, alive = psutil.wait_procs(procs_to_wait, timeout=3)  #
                    if gone:
                        killed_any = True
                        try:
                            self.app.logger.info(
                                "psutil 等待结束：已终止 %d 个进程", len(gone)
                            )
                        except Exception:
                            pass
                    # 对未结束的进程发送 SIGKILL (kill)
                    for p in alive:
                        try:
                            p.kill()
                            killed_any = True
                        except Exception:
                            pass
            except Exception:
                pass
        # 对未结束的进程使用 taskkill 强制终止（Windows）
        if os.name == "nt":
            try:
                for pid in pids:
                    # 不使用 /T 参数，避免误杀子进程（如浏览器）
                    run_hidden(
                        ["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True,
                        text=True,
                    )
                killed_any = True
                try:
                    self.app.logger.info(
                        "taskkill 强制终止：%s", ", ".join(map(str, pids))
                    )
                except Exception:
                    pass
            except Exception:
                pass
        if not killed_any:
            try:
                self.app.logger.error("无法终止目标进程：%s", ", ".join(map(str, pids)))
            except Exception:
                pass
            raise RuntimeError(tr("kill.cannot_stop_target_process"))

    def _invalidate_probe_cache(self) -> None:
        self._probe_cache = None

    def _resolve_running(self, _log: bool = False) -> bool:
        """解析 ComfyUI 是否在跑：优先 Popen，否则 HTTP（带短时缓存）。"""
        try:
            if self.comfyui_process and self.comfyui_process.poll() is None:
                return True
        except Exception:
            pass
        import time
        from core.probe import is_http_reachable

        now = time.monotonic()
        cached = self._probe_cache
        if cached is not None:
            running, ts = cached
            ttl = 1.0 if running else self._probe_cache_ttl_idle
            if now - ts < ttl:
                return running
        running = is_http_reachable(self.app, _log=_log)
        self._probe_cache = (running, now)
        return running

    def is_running_fast(self) -> bool:
        """非阻塞的'是否在跑'快速判断：本进程 Popen + 探针缓存，绝不做 HTTP。

        供 UI 线程（如托盘菜单 aboutToShow）调用，避免阻塞主线程。
        5s 状态定时器会在 UI 线程持续刷新 _probe_cache，所以缓存值足够新。
        """
        try:
            if self.comfyui_process and self.comfyui_process.poll() is None:
                return True
        except Exception:
            pass
        cached = self._probe_cache
        if cached is not None:
            return bool(cached[0])
        return False

    def _apply_running_state(self, running: bool) -> None:
        fn = getattr(self.app, "_apply_comfyui_running_ui", None)
        if callable(fn):
            fn(running)
            return
        try:
            if running:
                self.app.big_btn.set_state("running")
                self.app.big_btn.set_display(tr("common.running_2"), tr("common.click_to_stop"))
            else:
                self.app.big_btn.set_state("idle")
                self.app.big_btn.set_display(tr("launch.start"))
        except Exception:
            pass

    def _is_http_reachable(self) -> bool:  #
        return self._resolve_running(_log=False)

    def _refresh_running_status(self):  #
        # 启动中或停止中时，不刷新按钮状态，避免覆盖中间态
        if getattr(self.app, '_launching', False) or getattr(self, '_stopping', False):
            return
        # 根据进程与端口探测结果统一刷新按钮状态
        try:
            running = self._resolve_running(_log=False)
            self._apply_running_state(running)
        except Exception:
            pass

    def refresh_running_status_async(self):  #
        if self._refresh_in_flight:
            self._refresh_pending = True
            return
        self._refresh_in_flight = True

        def _bg():
            try:
                # 启动中或停止中时，不刷新按钮状态，避免覆盖中间态
                if getattr(self.app, '_launching', False) or getattr(self, '_stopping', False):
                    return
                running = self._resolve_running(_log=False)

                def _ui():
                    try:
                        # 二次检查：防止在异步回调期间状态已变化
                        if getattr(self.app, '_launching', False) or getattr(self, '_stopping', False):
                            return
                        self._apply_running_state(running)
                    except Exception:
                        pass

                try:
                    self._post_to_ui(_ui)
                except Exception:
                    pass
            except Exception:
                pass
            finally:
                self._refresh_in_flight = False
                if self._refresh_pending:
                    self._refresh_pending = False
                    self.refresh_running_status_async()

        try:
            import threading

            threading.Thread(target=_bg, daemon=True).start()
        except Exception:
            self._refresh_in_flight = False

    def monitor_process(self):  #
        from core.runner import monitor

        monitor(self.app, self)

    def on_process_ended(self):  #
        try:
            self.app.logger.info("ComfyUI 进程结束")
        except Exception:
            pass
        self.comfyui_process = None
        # 关闭 spawn 时挂在 pm 上的 log file handle,避免文件被锁住
        try:
            fh = getattr(self, "_log_file_handle", None)
            if fh is not None:
                fh.flush()
                fh.close()
                self._log_file_handle = None
        except Exception:
            pass
        self._invalidate_probe_cache()
        # 根据端口探测决定显示“停止”或“一键启动”
        try:
            self._apply_running_state(self._resolve_running(_log=False))
        except Exception:
            try:
                self.app.big_btn.set_state("idle")
                self.app.big_btn.set_display(tr("launch.start"))
            except Exception:
                pass

    def stop_all_comfyui_instances(self) -> bool:  #
        """尝试关闭所有检测到的 ComfyUI 实例（包括非本启动器启动的）。

        返回 True 表示至少成功终止一个进程。
        """
        killed = False
        pids = set()
        # 1) 通过端口查找（当前自定义端口）
        try:
            port = (self.app.custom_port.get() or "8188").strip()
            for pid in find_pids_by_port_safe(port):
                try:
                    if is_comfyui_pid(self.app, pid):
                        pids.add(pid)
                except Exception:
                    pass
        except Exception:
            pass
        # 2) 通过进程枚举查找（可能是不同端口或手动启动）
        if psutil:
            try:
                for p in psutil.process_iter(attrs=["pid"]):  #
                    pid = p.info.get("pid")
                    if not pid:
                        continue
                    try:
                        if is_comfyui_pid(self.app, int(pid)):
                            pids.add(int(pid))
                    except Exception:
                        pass
            except Exception:
                # 若无 psutil，可忽略此步骤（已有端口方法与回退的 taskkill）
                pass
        # 移除自身跟踪的句柄，避免重复
        try:
            if self.comfyui_process and self.comfyui_process.poll() is None:
                pids.discard(self.comfyui_process.pid)
        except Exception:
            pass
        if not pids:
            try:
                port = (self.app.custom_port.get() or "8188").strip()
            except Exception:
                port = "8188"
            try:
                cand = find_pids_by_port_safe(port)
            except Exception:
                cand = []
            for pid in cand:
                try:
                    pids.add(int(pid))
                except Exception:
                    pass
        if pids:
            try:
                kill_pids(self.app, list(pids))
                killed = True
            except Exception:
                try:
                    self.app.logger.error(
                        "在 stop_all_comfyui_instances 中统一终止进程失败"
                    )
                except Exception:
                    pass

        return killed
