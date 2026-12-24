from core.i18n import tr
import os
import subprocess
import time
from utils.common import run_hidden

try:
    import psutil
except ImportError:
    psutil = None


def _stop_tracked_process(app, pm) -> bool:
    killed = False
    if getattr(pm, "comfyui_process", None) and pm.comfyui_process.poll() is None:
        pid_str = str(pm.comfyui_process.pid)
        if os.name == "nt":
            try:
                # 先尝试软终止
                r_soft = run_hidden(
                    ["taskkill", "/PID", pid_str], capture_output=True, text=True
                )
                try:
                    app.logger.info(
                        "停止跟踪进程: taskkill rc=%s",
                        getattr(r_soft, "returncode", "N/A"),
                    )
                except Exception:
                    pass

                # 等待进程结束（最多 1 秒）。
                # ComfyUI 没有优雅退出逻辑，1 秒够用；超时后立刻走 taskkill /F。
                for _ in range(10):
                    if pm.comfyui_process.poll() is not None:
                        killed = True
                        break
                    time.sleep(0.1)

                # 如果进程还在，强制终止
                if not killed:
                    try:
                        app.logger.info("软终止未成功，尝试强制终止 PID=%s", pid_str)
                    except Exception:
                        pass
                    r_hard = run_hidden(
                        ["taskkill", "/PID", pid_str, "/F"],
                        capture_output=True,
                        text=True,
                    )
                    try:
                        app.logger.info(
                            "停止跟踪进程: taskkill /F rc=%s",
                            getattr(r_hard, "returncode", "N/A"),
                        )
                    except Exception:
                        pass
                    if r_hard.returncode == 0:
                        killed = True
                    else:
                        try:
                            pm.comfyui_process.terminate()
                            pm.comfyui_process.wait(timeout=5)
                            killed = True
                        except subprocess.TimeoutExpired:
                            pm.comfyui_process.kill()
                            killed = True
                        except Exception as e3:
                            try:
                                from PyQt5 import QtWidgets

                                app.root.after(
                                    0,
                                    lambda: QtWidgets.QMessageBox.critical(
                                        None, tr("common.error"), tr("common.stop_failed", e3=e3)
                                    ),
                                )
                            except Exception:
                                pass
            except Exception:
                try:
                    pm.comfyui_process.terminate()
                    pm.comfyui_process.wait(timeout=5)
                    killed = True
                except subprocess.TimeoutExpired:
                    pm.comfyui_process.kill()
                    killed = True
                except Exception as e2:
                    try:
                        from PyQt5 import QtWidgets

                        app.root.after(
                            0,
                            lambda: QtWidgets.QMessageBox.critical(
                                None, tr("common.error"), tr("common.stop_failed", e3=e2)
                            ),
                        )
                    except Exception:
                        pass
        else:
            try:
                pm.comfyui_process.terminate()
                pm.comfyui_process.wait(timeout=5)
                killed = True
            except subprocess.TimeoutExpired:
                pm.comfyui_process.kill()
                killed = True
            except Exception as e:
                try:
                    from PyQt5 import QtWidgets

                    app.root.after(
                        0,
                        lambda: QtWidgets.QMessageBox.critical(
                            None, tr("common.error"), tr("common.stop_failed", e3=e)
                        ),
                    )
                except Exception:
                    pass
    return killed


def _stop_by_port_fallback(app) -> bool:
    killed = False
    if killed:
        return killed

    try:
        port = (app.custom_port.get() or "8188").strip()
    except Exception:
        port = "8188"
    try:
        from core.probe import find_pids_by_port_safe, is_comfyui_pid
        from core.kill import kill_pids

        pids = []
        try:
            pids = find_pids_by_port_safe(port)
        except Exception:
            pids = []
        try:
            app.logger.info(
                "端口进程解析: port=%s, candidates=%s",
                port,
                ",".join(map(str, pids)) if pids else "<none>",
            )
        except Exception:
            pass
        filtered = [pid for pid in pids if is_comfyui_pid(app, pid)]
        try:
            app.logger.info(
                "判定为 ComfyUI 的 PID: %s",
                ",".join(map(str, filtered)) if filtered else "<none>",
            )
        except Exception:
            pass
        if not filtered and pids:
            try:
                app.logger.warning("特征判定为空，回退为端口候选集进行终止")
            except Exception:
                pass
            filtered = pids
        if filtered:
            try:
                kill_pids(app, filtered)
                killed = True
            except Exception:
                pass
    except Exception:
        pass
    return killed


def _stop_console_log_window(pm) -> None:
    proc = getattr(pm, "_console_log_process", None)
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=2)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def stop(app, pm):
    try:
        app.logger.info("用户点击停止：开始关闭 ComfyUI")
    except Exception:
        pass
    app._launching = False
    killed = False

    killed = _stop_tracked_process(app, pm)
    if not killed:
        killed = _stop_by_port_fallback(app)
    _stop_console_log_window(pm)

    try:
        app.logger.info("停止流程完成: killed=%s", killed)
    except Exception:
        pass
    return killed
