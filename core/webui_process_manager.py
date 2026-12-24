"""WebUI 进程管理 (spawn / stop / probe).

不走 core.runner_start (跟 ComfyUI start_page / big_btn 绑太紧), 也不走
core.process_manager (跟 ComfyUI 自带的 browser_open / version_workers 耦合).
本模块是独立的轻量包装:
  - spawn: subprocess.Popen, stdout/stderr 进 log file
  - stop: pidfile + psutil / taskkill
  - probe: pidfile + is_http_reachable
  - pidfile: 独立 webui.pid, 跟 comfyui.pid 互不干扰

放在 core/ 是因为它不依赖 PyQt5, 可以在 CLI + GUI 两侧复用.
GUI 层 (ui_qt.pages.webui_page) 只是绑定 UI 状态机, 真正干活交给本模块.
"""
from __future__ import annotations

from core.i18n import tr
import os
import time
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from utils.common import run_hidden


# --- 兼容缺 psutil 的环境 ---
try:
    import psutil  # type: ignore
    _HAS_PSUTIL = True
except Exception:
    psutil = None  # type: ignore
    _HAS_PSUTIL = False


def _webui_log_path(app: Any) -> Path:
    """WebUI 启动器写的日志文件 (<cwd>/launcher/webui.log)."""
    try:
        cwd = Path(getattr(app, "_cwd", ".") or ".").resolve()
    except Exception:
        cwd = Path(".").resolve()
    return cwd / "launcher" / "webui.log"


def _is_webui_pid(pid: int | None) -> bool:
    """校验 PID 是不是 WebUI 工作台进程（cmdline 含 ``flask_app``）。

    为什么不能只看「PID 活着」：webui 进程死掉没走 stop 时 pidfile 会残留，
    Windows 复用 PID 很积极——2026-10-03 实测，8 月的 webui.pid（pid=13596）
    被毫不相干的 Grok Bot.exe 复用，`is_running` 连续一个多月误报「已启动」，
    `stop` 甚至会 taskkill /F 误杀那个进程。cmdline 特征 ``flask_app`` 覆盖
    两种启动形态（``python -m app.flask_app`` 与 ``python -c "...from
    app.flask_app import main..."``，见 webui_launcher_cmd）。与 ComfyUI 侧的
    ``core.probe.is_comfyui_pid`` 同一套思路。
    """
    if pid is None or int(pid) <= 0:
        return False
    pid = int(pid)
    if _HAS_PSUTIL:
        try:
            if pid == os.getpid():
                return False
            p = psutil.Process(pid)
            try:
                cmdline = " ".join(p.cmdline()).lower()
            except Exception:
                cmdline = ""
            if "flask_app" in cmdline:
                return True
        except Exception:
            pass
    if os.name == "nt":
        # psutil 缺失时的 wmic 兜底（同 is_comfyui_pid 的降级路径）
        try:
            import shutil as _shutil
            if not _shutil.which("wmic"):
                return False
            r = run_hidden(
                ["wmic", "process", "where", f"ProcessId={pid}",
                 "get", "CommandLine", "/format:list"],
                capture_output=True, text=True, errors="ignore", timeout=5,
            )
            if r.returncode == 0 and r.stdout and "flask_app" in r.stdout.lower():
                return True
        except Exception:
            pass
    return False


# 历史说明: 此处曾装过 3 道全局 hook (unraisablehook / sys.excepthook / sys.stderr
# 猴补丁) 想吞掉 subprocess._readerthread 在 Python 3.13 上读 cp1252 字节时的
# UnicodeDecodeError (CPython issue 118526 / 121633). 但子线程未捕获异常走的是
# threading.excepthook 而非 sys.excepthook, 所以那 3 道 hook 对目标无效, 徒增全局
# 副作用, 已删除. 子进程 Python 自身的 stdout encoding 由 spawn env 里的
# PYTHONIOENCODING=utf-8 + PYTHONLEGACYWINDOWSSTDIO=1 兜底 (见 build_webui_launch_params);
# 残留的 readerthread cp1252 warning 属已知 cosmetic 噪声.


class WebuiProcessManager:
    """WebUI 子进程管理. 一个 app 对应一个实例.

    跟 ProcessManager (ComfyUI) 完全独立, 不共享 pidfile / log / process handle.
    """

    def __init__(self, app: Any):
        self.app = app
        self.webui_process: Optional[subprocess.Popen] = None
        self._stopping = False
        self._log_file_handle: Optional[Any] = None
        self._drain_thread: Optional[Any] = None

    # ---------------- pidfile ----------------
    def _pidfile_path(self) -> Path:
        try:
            cwd = Path(getattr(self.app, "_cwd", ".") or ".").resolve()
        except Exception:
            cwd = Path(".").resolve()
        from core.cli.webui_pidfile import default_path
        return default_path(cwd)

    def _pidfile_data(self) -> Optional[dict]:
        from core.cli.webui_pidfile import read
        return read(self._pidfile_path())

    def _live_webui_pidfile_data(self) -> Optional[dict]:
        """读取 pidfile 并做**身份校验**：PID 活着但 cmdline 不是 flask_app → 视为失联。

        Windows 复用 PID 很积极（2026-10-03 实测：8 月的 webui.pid 被无关进程
        复用，页面误报「已启动」一个多月、stop 会误杀）。命中幽灵时顺手清掉
        pidfile（自愈），调用方按未运行处理。
        """
        pd = self._pidfile_data()
        if pd is None:
            return None
        pid = pd.get("pid")
        if not _is_webui_pid(pid):
            try:
                from core.cli.webui_pidfile import clear
                clear(self._pidfile_path())
                try:
                    getattr(self.app, "logger", None) and self.app.logger.warning(
                        "webui.pid 幽灵清理：PID %s 已被非 WebUI 进程复用，按未运行处理", pid)
                except Exception:
                    pass
            except Exception:
                pass
            return None
        return pd

    # ---------------- probe ----------------
    def is_running(self, *, timeout: float = 1.5) -> bool:
        """综合判定: Popen 句柄在 + webui 进程 PID 活(身份校验过) (任一即可, 优先级 Popen > PID).

        PID 活不算数——必须 cmdline 是 flask_app（防 PID 复用误报/误杀）。
        HTTP 不参与（Flask 启动慢，进程在就算 running）。"""
        try:
            if self.webui_process and self.webui_process.poll() is None:
                return True
        except Exception:
            pass
        return self._live_webui_pidfile_data() is not None

    def is_http_reachable(self, port: int | None = None, timeout: float = 1.5) -> bool:
        """对 webui 端口做最小 HTTP 探活 (GET / 返 200)."""
        try:
            if port is None:
                cfg = getattr(self.app, "config", {}) or {}
                webui_options = cfg.get("webui_options", {}) if isinstance(cfg, dict) else {}
                port = int(webui_options.get("port") or "8199")
            import socket
            # 先 TCP connect, 避免 urllib 对不监听端口拖 timeout
            with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
                pass
            # TCP 通再做 HTTP probe
            from urllib.request import urlopen
            try:
                resp = urlopen(f"http://127.0.0.1:{int(port)}/", timeout=timeout)
                return 200 <= getattr(resp, "status", 200) < 500
            except Exception:
                # TCP 通但 HTTP 还没好 (Flask 启动中) — 仍视为 running
                return True
        except Exception:
            return False

    # ---------------- start ----------------
    def start_webui(self, *, env_id: str | None = None, timeout: float = 60.0) -> dict:
        """同步启动 WebUI. 阻塞到 http 200 或 timeout.

        返: {"ok": bool, "pid": int|None, "port": int, "url": str,
              "elapsed_sec": float, "error": str|None}
        """
        from core.webui_launcher_cmd import build_webui_launch_params
        from core.cli.webui_pidfile import write as write_pidfile

        start_t = time.time()
        # 1. 已在跑 — 直接返回（身份校验过：幽灵 pidfile 不拦截 start）
        existing = self._live_webui_pidfile_data()
        if existing is not None:
            port = int(existing.get("port") or 0)
            return {
                "ok": True,
                "pid": existing.get("pid"),
                "port": port,
                "url": f"http://127.0.0.1:{port}",
                "elapsed_sec": time.time() - start_t,
                "error": None,
                "already_running": True,
                "env_id": existing.get("env_id"),
            }

        # 2. 构造命令
        try:
            cmd, env, run_cwd, py, webui_root = build_webui_launch_params(self.app, env_id=env_id)
        except Exception as e:
            return {
                "ok": False, "pid": None, "port": 0, "url": "",
                "elapsed_sec": time.time() - start_t,
                "error": tr("webui_process_manager.build_webui_launch_params_failed") + str(e),
            }

        # 3. 路径校验
        if not Path(py).exists():
            return {
                "ok": False, "pid": None, "port": 0, "url": "",
                "elapsed_sec": time.time() - start_t,
                "error": tr("webui_dependencies.cannot_run_python") + str(py),
            }
        if not webui_root.exists():
            return {
                "ok": False, "pid": None, "port": 0, "url": "",
                "elapsed_sec": time.time() - start_t,
                "error": tr("webui_process_manager.webui_folder_missing") + str(webui_root),
            }
        # flask_app 入口校验
        flask_app = webui_root / "app" / "flask_app.py"
        if not flask_app.exists():
            return {
                "ok": False, "pid": None, "port": 0, "url": "",
                "elapsed_sec": time.time() - start_t,
                "error": tr("webui_process_manager.webui_entry_point_missing") + str(flask_app),
            }

        # 4. 端口 (从 config 推)
        try:
            cfg = getattr(self.app, "config", {}) or {}
            webui_options = cfg.get("webui_options", {}) if isinstance(cfg, dict) else {}
            port = int(webui_options.get("port") or 8199)
        except Exception:
            port = 8199

        # 5. 端口占用检查 — 占用则 abort
        try:
            from core.probe import find_pids_by_port_safe
            occupancy = find_pids_by_port_safe(str(port))
        except Exception:
            occupancy = []
        if occupancy:
            return {
                "ok": False, "pid": None, "port": port, "url": "",
                "elapsed_sec": time.time() - start_t,
                "error": tr("webui_process_manager.port_in_use_pid_stop_that", port=port, value3=', '.join(map(str, occupancy))),
                "port_in_use": True,
            }

        # 6. log file: 走 subprocess.PIPE + 自定义 pump 线程, 避免 Python 3.13
        # _readerthread 在直接给 fd 时按 UTF-8 解码老日志 (cp1252) 报 UnicodeDecodeError.
        log_path = _webui_log_path(self.app)
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        # truncate 老日志 (避免 cp1252 字节残留被 Popen 内部读时炸)
        try:
            if log_path.exists():
                log_path.unlink()
        except Exception:
            pass
        # header 写一行 spawn 时间 + cmd, 方便查日志时一眼定位
        try:
            with open(log_path, "a", encoding="utf-8", errors="replace") as hf:
                hf.write("=== webui spawn at " + datetime.now().isoformat() + " ===\n")
                hf.write("cmd: " + " ".join(cmd) + "\n")
                hf.write("cwd: " + str(run_cwd) + "\n")
                hf.write("\n")
        except Exception:
            pass

        # 7. spawn. 用 PIPE + 自定义 drain 线程, 把 stdout 写到 log file.
        try:
            # win32 必须显式 CREATE_NO_WINDOW, 否则 GUI 模式下会弹黑色 cmd 窗口.
            # (Popen 不会自动加这个 flag; installer/dependencies 走 run_hidden 也各自显式设.)
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            self.webui_process = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,  # 合并到 stdout
                cwd=run_cwd,
                env=env,
                close_fds=True,
                creationflags=creationflags,
            )

            # drain thread: 把 stdout 写到 log file
            log_path_for_drain = log_path
            def _drain_and_log():
                # 持有 stream 引用, 遍历到 EOF 后在 finally 显式关闭, 避免留下
                # unclosed BufferedReader/FileIO (-W error 下会报 ResourceWarning).
                stream = None
                try:
                    proc = self.webui_process
                    if proc is None or proc.stdout is None:
                        return
                    stream = proc.stdout
                    for raw in stream:
                        try:
                            with open(log_path_for_drain, "ab") as lf:
                                lf.write(raw)
                        except Exception:
                            pass
                except Exception:
                    pass
                finally:
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass

            import threading as _threading
            self._drain_thread = _threading.Thread(
                target=_drain_and_log,
                daemon=True,
                name="webui_drain",
            )
            self._drain_thread.start()
        except Exception as e:
            return {
                "ok": False, "pid": None, "port": port, "url": "",
                "elapsed_sec": time.time() - start_t,
                "error": tr("webui_process_manager.could_not_start_process") + str(e),
            }

        pid = self.webui_process.pid

        # 8. 写 pidfile (env_id 解析)
        try:
            from config.migrations import resolve_active_paths_for_webui
            cfg = getattr(self.app, "config", {}) or {}
            pw = resolve_active_paths_for_webui(cfg if isinstance(cfg, dict) else {})
            env_id_eff = pw.get("env_id")
        except Exception:
            env_id_eff = None
        try:
            write_pidfile(self._pidfile_path(), pid, port, log_path, env_id=env_id_eff)
        except Exception as e:
            try:
                self.app.logger.warning("写 webui pidfile 失败: %s", e)
            except Exception:
                pass

        # 9. 阻塞等 HTTP 就绪
        url = f"http://127.0.0.1:{port}"
        deadline = time.time() + timeout
        ready = False
        while time.time() < deadline:
            if self.webui_process.poll() is not None:
                # 进程已退出
                break
            if self.is_http_reachable(port=port, timeout=1.0):
                ready = True
                break
            time.sleep(0.5)

        if not ready:
            try:
                self.app.logger.warning("WebUI 启动超时 (%.1fs)", timeout)
            except Exception:
                pass

        return {
            "ok": ready,
            "pid": pid,
            "port": port,
            "url": url,
            "elapsed_sec": time.time() - start_t,
            "error": None if ready else tr("webui_process_manager.webui_startup_timed_out_waiting_for"),
            "env_id": env_id_eff,
            "log_path": str(log_path),
        }

    # ---------------- stop ----------------
    def stop_webui(self, *, timeout: float = 8.0, force: bool = False) -> dict:
        """同步停止 WebUI. 幂等: 未跑返 ok=True.

        返: {"ok": bool, "pid": int|None, "elapsed_sec": float, "error": str|None}
        """
        start_t = time.time()
        from core.cli.webui_pidfile import clear as clear_pidfile

        # 身份校验过的读取：幽灵 pidfile（PID 被无关进程复用）不参与 taskkill，
        # 防止 stop 误杀（2026-10-03 实测 pidfile PID 是 Grok Bot.exe）。
        pd = self._live_webui_pidfile_data()
        pid = None
        if pd:
            pid = pd.get("pid")

        # 1. Popen 句柄还在 -> 直接 terminate
        popen_killed = False
        try:
            if self.webui_process and self.webui_process.poll() is None:
                pid = self.webui_process.pid
                try:
                    self.webui_process.terminate()
                except Exception:
                    pass
                # 等到真的退出
                try:
                    self.webui_process.wait(timeout=timeout)
                    popen_killed = True
                except Exception:
                    pass
                if not popen_killed or force:
                    try:
                        self.webui_process.kill()
                        self.webui_process.wait(timeout=2)
                        popen_killed = True
                    except Exception:
                        pass
        except Exception:
            pass

        # 2. 通过 PID taskkill (兜底, 处理外部启动 / 句柄丢失)
        port_killed = False
        if pid and not popen_killed:
            try:
                if os.name == "nt":
                    r = run_hidden(
                        ["taskkill", "/PID", str(pid), "/F"],
                        capture_output=True, timeout=5,
                    )
                    port_killed = (r.returncode == 0)
                else:
                    import signal
                    os.kill(int(pid), signal.SIGTERM)
                    port_killed = True
            except Exception:
                pass

        # 3. 兜底: 按端口杀 (如果 pidfile 失效)
        if not popen_killed and not port_killed:
            try:
                cfg = getattr(self.app, "config", {}) or {}
                webui_options = cfg.get("webui_options", {}) if isinstance(cfg, dict) else {}
                port = int(webui_options.get("port") or 8199)
            except Exception:
                port = 8199
            try:
                from core.probe import find_pids_by_port_safe
                occupy = find_pids_by_port_safe(str(port))
            except Exception:
                occupy = []
            for opid in occupy:
                # 身份过滤（2026-11-07 事故）：这条兜底此前对端口占用者无差别
                # taskkill /F，本机另一个任务的 WebUI 服务（占用 8199 的 pid
                # 21588）被误杀。只杀 cmdline 特征校验过的 webui 进程；校验
                # 不过的占用者留给用户处理（与 ComfyUI 侧 / 伴生服务框架的
                # 「停止清残必须身份过滤」同一原则）。
                try:
                    if not _is_webui_pid(opid):
                        continue
                except Exception:
                    continue
                try:
                    if os.name == "nt":
                        run_hidden(
                            ["taskkill", "/PID", str(opid), "/F"],
                            capture_output=True, timeout=5,
                        )
                    else:
                        # POSIX: 没有 taskkill, 走 SIGTERM
                        import signal
                        os.kill(int(opid), signal.SIGTERM)
                    port_killed = True
                except Exception:
                    pass

        # 4. 清 pidfile
        try:
            clear_pidfile(self._pidfile_path())
        except Exception:
            pass

        # 5. 关 log handle
        try:
            if self._log_file_handle is not None:
                self._log_file_handle.flush()
                self._log_file_handle.close()
                self._log_file_handle = None
        except Exception:
            pass

        # 6. 等 drain thread 收尾 (它在 stream.close() 后会自然退出; 给短超时防卡).
        # 进程已停 -> stdout 读到 EOF -> drain 循环结束 -> finally 关 stream -> 线程退出.
        if self._drain_thread is not None:
            try:
                self._drain_thread.join(timeout=2.0)
            except Exception:
                pass
            self._drain_thread = None

        self.webui_process = None

        return {
            "ok": True,
            "pid": pid,
            "elapsed_sec": time.time() - start_t,
            "error": None,
            "killed": popen_killed or port_killed,
        }

    # ---------------- status ----------------
    def status(self) -> dict:
        """查询 WebUI 状态 (进程层 + HTTP 探活, 分开表达).

        语义分层 (跟 is_running / http_reachable 对齐):
        - running: 进程是否存在 (pidfile 活[身份校验] / Popen 句柄活), 含 Flask 启动中.
        - http_reachable: 配置端口是否有服务在监听 (无条件探测, 可能是别的进程占用).
        四状态矩阵: 进程在+端口通=就绪; 进程在+端口不通=启动中;
                    进程不在+端口通=端口被占(非本进程); 进程不在+端口不通=未跑.
        """
        start_t = time.time()
        pd = self._live_webui_pidfile_data()
        try:
            cfg = getattr(self.app, "config", {}) or {}
            webui_options = cfg.get("webui_options", {}) if isinstance(cfg, dict) else {}
            port = int(webui_options.get("port") or 8199)
        except Exception:
            port = 8199

        process_running = self.is_running()
        # 无条件探测端口: 端口可能被其他进程占用, 不能假设"没进程就端口不通".
        http_ok = self.is_http_reachable(port, timeout=1.0)

        return {
            "running": process_running,
            "pid": pd.get("pid") if pd else (
                # pidfile 缺失时, 仅当 Popen 句柄仍存活才回退到句柄 PID.
                # 句柄存在但进程已退出 (poll() 非 None) 不算, 避免返回 running=False + 旧 PID.
                self.webui_process.pid
                if (self.webui_process is not None
                    and self.webui_process.poll() is None)
                else None
            ),
            "port": port,
            "url": f"http://127.0.0.1:{port}",
            "http_reachable": http_ok,
            "log_path": str(_webui_log_path(self.app)) if pd is not None else None,
            "since": pd.get("started_at") if pd else None,
            "env_id": pd.get("env_id") if pd else None,
        }
