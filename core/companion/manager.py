"""伴生服务生命周期管理: start / stop / status / update.

服务是生命周期单元 (用户拍板): 对外只有「服务起来了 / 停了 / 什么状态」,
内部 1~N 条命令 (openjutsu = build 一次性步骤 + proxy/app 两个长驻进程) 是实现细节.

语义对齐 WebuiProcessManager (老 webui 路径), 差异点全部来自「多进程 + 端口就绪」:
  - 就绪 = 全部 PortBinding 端口在监听 (start 路径端口优先不做 HTTP, 既有拍板)
  - stop = 进程树终止 + 端口复核 + **身份过滤**清残
  - pidfile = pidstore v2 多进程 (launcher/<service_id>.pid)

webui-legacy spec 不走本类 (strangler: 老五件套本期不动), 构造时显式拒绝.
"""
from __future__ import annotations

from core.i18n import tr
import atexit
import hashlib
import os
import socket
import subprocess
import threading
import time
from datetime import datetime
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional
from uuid import uuid4

from core.companion import pidstore, proctree, registry
from utils.common import SingletonLock


def _svc_log_path(app: Any, service_id: str) -> Path:
    """服务日志: <cwd>/launcher/<service_id>.log (build/proxy/app 三路输出合一, 带前缀)."""
    try:
        cwd = Path(getattr(app, "_cwd", ".") or ".").resolve()
    except Exception:
        cwd = Path(".").resolve()
    return cwd / "launcher" / (service_id + ".log")


def _port_listening(port: int, timeout: float = 0.5) -> bool:
    """127.0.0.1:port 能否连上 (最便宜的「在监听」判定, 不做 HTTP)."""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except Exception:
        return False


# runtime 字符串 → 模块路径. runtime 的模块级函数接口 (duck typing):
#   resolve_paths(app, env_id=None) -> dict
#   check_deps(paths) -> {"ok", "missing", "available"}
#   build_steps(paths, ports, comfy_port) -> [步骤]      ← 新接口 (可选)
#   build_step_cmd / build_proxy_cmd / build_app_cmd       ← 老接口 (兼容)
#   comfyui_port(app) -> int
#   update(app, paths, on_progress=None) -> dict
#   ready_probe(paths, ports) -> bool                      ← 可选 (HTTP 就绪探针)
#   log_mode() -> "pipe" | "file"                          ← 可选 (子进程输出方式)
_RUNTIME_MODULES = {
    "openjutsu": "core.companion.openjutsu_runtime",
    "h3-engine": "core.companion.h3_runtime",
}


class CompanionServiceManager:
    """一个 (app, service_id) 对应一个实例. 不依赖 PyQt5, CLI/GUI 复用."""

    def __init__(self, app: Any, service_id: str, *, env_id: Optional[str] = None):
        self.app = app
        self.spec = registry.get(service_id)
        if self.spec.runtime == "webui-legacy":
            raise ValueError(
                tr("manager.use_webuiprocessmanager_or_the_webui_command", service_id=service_id))
        self.env_id = env_id
        self._procs: Dict[str, Dict[str, Any]] = {}  # role -> {"proc": Popen, "thread": Thread}
        # 收养失败后的退避截止时间戳（time.monotonic）。见 _try_adopt 的说明。
        self._adopt_cooldown_until = 0.0

    # ---------------- 路径 / 端口 ----------------

    def _runtime(self):
        """runtime 模块 (duck-typed 模块级函数接口).

        分发表在 _RUNTIME_MODULES: runtime 字符串 → 模块路径. 加新 runtime 只需
        加一条表项 + 一个模块, 不用再往 manager 里堆 if (旧实现是
        `if spec.runtime == "openjutsu"` 的硬编码 if, 第三个 runtime 就该拆表).
        """
        name = self.spec.runtime
        if name == "webui-legacy":
            raise ValueError(
                tr("manager.use_webuiprocessmanager_or_the_webui_command", service_id=self.spec.id))
        mod_path = _RUNTIME_MODULES.get(name)
        if not mod_path:
            raise ValueError(tr("manager.unknown_runtime", name=name))
        import importlib
        return importlib.import_module(mod_path)

    def _paths(self) -> Dict[str, Any]:
        return self._runtime().resolve_paths(self.app, env_id=self.env_id)

    def _ports(self) -> Dict[str, int]:
        return registry.resolved_ports(self.app, self.spec)

    def _root(self) -> Optional[Path]:
        """服务 root 的**未 resolve** 路径 (身份门用).

        身份门要靠命令行/工作目录里的**环境专属路径文本**把多个环境分开,
        所以这里不能 resolve 掉 junction (见 registry.resolve_root_raw).
        """
        return registry.resolve_root_raw(self.app, self.spec, env_id=self.env_id)

    def _pidfile_path(self) -> Path:
        try:
            cwd = Path(getattr(self.app, "_cwd", ".") or ".").resolve()
        except Exception:
            cwd = Path(".").resolve()
        return pidstore.default_path(cwd, self.spec.id)

    def _log_path(self) -> Path:
        return _svc_log_path(self.app, self.spec.id)

    def _identity_rules(self) -> List:
        return list(self.spec.identity.values())

    # ---------------- pidstore 读取 (含身份门) ----------------

    def _raw_store(self) -> Optional[dict]:
        return pidstore.read(self._pidfile_path())

    def _owns_store(self, raw: dict) -> bool:
        if raw.get("env_id") and raw["env_id"] != self._effective_env_id():
            return False
        if isinstance(raw.get("root"), str) and raw["root"]:
            root = self._root()
            return root is not None and os.path.normcase(str(root)) == os.path.normcase(raw["root"])
        if self.spec.id == "openjutsu":
            # 旧记录没有包根。仍存活的 PID 必须能用当前包的身份规则验证。
            return all(not pidstore.is_alive(e["pid"]) or self._matches_role(e["pid"], e["role"])
                       for e in raw["processes"])
        return True

    def _matches_role(self, pid: int, role: str) -> bool:
        root = self._root()
        rule = self.spec.identity.get(role)
        if rule is not None:
            return proctree.is_service_pid(pid, rule, root)
        return proctree.is_our_pid(pid, self._identity_rules(), root)

    def _write_store(self, processes, ports, log_path, *, env_id=None):
        kwargs = {"root": self._root()} if self.spec.id == "openjutsu" else {}
        pidstore.write(self._pidfile_path(), self.spec.id, processes, ports, log_path,
                       env_id=env_id, **kwargs)

    @contextmanager
    def _lifecycle_lock(self, *, wait_timeout: float = 0.0):
        # GUI 与 CLI 共用一个 PID 文件，检查归属和改写必须在同一次操作内。
        key = hashlib.sha256(os.path.normcase(str(self._pidfile_path())).encode()).hexdigest()
        lock = SingletonLock(f"mie-{self.spec.id}-{key}")
        deadline = time.monotonic() + wait_timeout
        acquired = lock.acquire()
        while not acquired and time.monotonic() < deadline:
            time.sleep(0.1)
            acquired = lock.acquire()
        try:
            yield acquired
        finally:
            if acquired:
                lock.release()
                atexit.unregister(lock.release)

    def _live_processes(self, *, clear_stale: bool = True) -> List[Dict[str, Any]]:
        """读 pidstore, 逐 pid 存活 + 身份校验, 返 live 子集.

        全死 → 顺手清 pidfile (幽灵自愈, 同 webui._live_webui_pidfile_data 语义);
        部分死 → 只返活的 (stop 只杀活的, status 如实展示).
        """
        raw = self._raw_store()
        if raw is None:
            return []
        if self.spec.id == "openjutsu" and not self._owns_store(raw):
            return []
        # 环境闸门: pidstore 记的是**别的环境**的实例 → 不认 (也不杀它).
        # pidfile 路径跨环境共用 (<cwd>/launcher/<service_id>.pid), 而 CLI 的 --env
        # 能指向别的环境; 少了这道闸, `service stop h3-engine --env X` 会杀掉 Y 环境
        # 正在跑的实例 (2026-11-18 接入 H3 时发现).
        store_env = raw.get("env_id")
        if store_env:
            eff_env = self._effective_env_id()
            if eff_env and store_env != eff_env:
                return []
        root = self._root()
        live: List[Dict[str, Any]] = []
        for e in raw.get("processes") or []:
            pid = e.get("pid")
            role = str(e.get("role") or "")
            rule = self.spec.identity.get(role)
            ok = False
            if rule is not None:
                ok = pidstore.is_alive(pid) and proctree.is_service_pid(pid, rule, root)
            else:
                # 未知 role: 任一身份规则命中即可 (向后兼容手改的 pidstore)
                ok = pidstore.is_alive(pid) and proctree.is_our_pid(pid, self._identity_rules(), root)
            if ok and self.spec.id == "h3-engine":
                import psutil
                try:
                    ok = self._runtime().matches_entry(psutil.Process(pid), self._paths())
                except (psutil.Error, OSError, RuntimeError):
                    ok = False
            if ok:
                live.append({"pid": pid, "role": role})
        if not live and clear_stale:
            try:
                pidstore.clear(self._pidfile_path())
                try:
                    getattr(self.app, "logger", None) and self.app.logger.warning(
                        "%s.pid 幽灵清理：记录的进程均已不在（或身份不符），按未运行处理",
                        self.spec.id)
                except Exception:
                    pass
            except Exception:
                pass
        return live

    def _try_adopt(self) -> bool:
        """收养: pidstore 失联但端口被**身份校验过**的本服务进程占用 → 重写 pidstore.

        与 ComfyUI 的 adopt_external_service 同思路 (只收养身份校验过的 PID);
        要求**每个**绑定端口都有命中身份的占用者, 任一端口是无关节程 → 不收养
        (走正常的端口占用报错路径).

        退避: 收养要扫端口(Windows 上 netstat 子进程, 几百 ms)。**服务没跑**是
        常态 → pidstore 一直为空 → 每次状态查询都会重跑一遍完整扫描。页面的
        5 秒轮询定时器于是把 UI 线程每 5 秒堵一次(实测: 切页要卡一下才响应,
        launcher/stall_probe.log 主线程栈顶 = probe.find_pids_by_port_safe →
        subprocess.run)。所以失败后退避一小段时间, 别再每 5 秒重扫。
        退避只影响长驻进程内的重复调用; CLI 每次是新进程, 语义不变。
        """
        try:
            import time as _time
            now = _time.monotonic()
            if now < self._adopt_cooldown_until:
                return False
        except Exception:
            now = None

        raw = self._raw_store() or {}
        if raw and not self._owns_store(raw):
            return False
        root = self._root()
        ports = self._ports()
        processes: List[Dict[str, Any]] = []
        seen: set = set()
        owned = getattr(self._runtime(), "owned_listener", None)
        if owned:
            try:
                listener = owned(self._paths(), ports)
            except Exception:
                return self._adopt_failed(now)
            if listener is None:
                return self._adopt_failed(now)
            processes.append({"pid": listener[0].pid, "role": "app"})
        if self.spec.id == "openjutsu":
            processes = self._matching_listeners(ports)
        for binding in (() if owned or self.spec.id == "openjutsu" else self.spec.ports):
            port = ports.get(binding.role, binding.default_port)
            try:
                from core.probe import find_pids_by_port_safe
                occupy = find_pids_by_port_safe(str(port))
            except Exception:
                occupy = []
            matched = None
            for opid in occupy:
                if opid in seen or opid == os.getpid():
                    continue
                if proctree.is_our_pid(opid, self._identity_rules(), root):
                    matched = opid
                    break
            if matched is None:
                return self._adopt_failed(now)
            seen.add(matched)
            processes.append({"pid": matched, "role": binding.role})
        if not processes:
            return self._adopt_failed(now)
        try:
            self._write_store(processes, ports, self._log_path(), env_id=self._effective_env_id())
            try:
                getattr(self.app, "logger", None) and self.app.logger.info(
                    "%s.pid 收养：端口占用者身份校验通过，重写 pidstore (pids=%s)",
                    self.spec.id, [e["pid"] for e in processes])
            except Exception:
                pass
        except Exception:
            return self._adopt_failed(now)
        # 收养成功 → 解除退避
        try:
            self._adopt_cooldown_until = 0.0
        except Exception:
            pass
        return True

    # 收养失败后的退避时长（秒）。5 秒轮询 × 退避 → 端口扫描频率降到 ~1/4。
    _ADOPT_COOLDOWN_SEC = 20.0

    def _adopt_failed(self, now: Optional[float] = None) -> bool:
        """收养失败 → 进入退避窗口，返回 False（语义与原来一致）。"""
        try:
            import time as _time
            base = now if now is not None else _time.monotonic()
            self._adopt_cooldown_until = base + self._ADOPT_COOLDOWN_SEC
        except Exception:
            pass
        return False

    def _effective_env_id(self) -> Optional[str]:
        if self.env_id:
            return self.env_id
        try:
            return self._paths().get("env_id")
        except Exception:
            return self.env_id

    def _matching_listeners(self, ports, listening=None):
        """按各端口的角色和包根识别监听进程，包括 npm 的 Next 子进程。"""
        from core.probe import find_pids_by_port_safe

        processes = []
        seen = set()
        for role, port in ports.items():
            if not (listening[role] if listening is not None else _port_listening(port)):
                continue
            for pid in find_pids_by_port_safe(str(port)):
                if pid not in seen and self._matches_role(pid, role):
                    seen.add(pid)
                    processes.append({"pid": pid, "role": role})
                    break
        return processes

    # ---------------- 对外 API ----------------

    def is_running(self) -> bool:
        """服务是否有活着的 (身份校验过) 进程.

        pidstore 失联时尝试按端口找回进程。OpenJutsu 的残留进程也算存活，
        因此退出清理和更新闸门仍能看到部分退出的服务。
        """
        return bool(self._status_processes())

    def _status_processes(self):
        with self._lifecycle_lock() as acquired:
            if acquired:
                return self._find_live_processes()
            return self._live_processes(clear_stale=False)

    def _find_live_processes(self):
        live = self._live_processes()
        if not live and self._try_adopt():
            live = self._live_processes()
        return live

    def status(self) -> dict:
        """状态查询. 四态语义与 webui 对齐 (running=进程层, ready=加端口层):
        进程在+端口通=就绪; 进程在+端口不通=启动中; 进程不在+端口通=端口被占; 都不=未跑.
        """
        live = self._status_processes()
        ports = self._ports()
        raw = self._raw_store() or {}
        if self.spec.id == "openjutsu" and raw and not self._owns_store(raw):
            raw = {}
        ports_state = {
            b.role: {"port": ports.get(b.role, b.default_port),
                     "listening": _port_listening(ports.get(b.role, b.default_port))}
            for b in self.spec.ports
        }
        running = bool(live)
        ready = running and all(v["listening"] for v in ports_state.values())
        if ready and self.spec.id == "openjutsu":
            ready = len(self._matching_listeners(ports, {r: True for r in ports})) == len(ports)
        url = None
        if self.spec.browser_url_role:
            br = ports_state.get(self.spec.browser_url_role)
            if br:
                url = f"http://127.0.0.1:{br['port']}"
        # 语义健康 (可选): runtime 能给出更细的判据时附上 (H3 的 /api/health)
        health = None
        if running:
            try:
                info = getattr(self._runtime(), "health_info", None)
                if callable(info):
                    health = info(self._paths(), ports)
                owned = getattr(self._runtime(), "owned_listener", None)
                if ready and owned:
                    listener = owned(self._paths(), ports)
                    ready = bool(listener and any(e["pid"] == listener[0].pid for e in live))
            except Exception:
                health = None
                ready = False
        return {
            "service_id": self.spec.id,
            "name": self.spec.name,
            "running": running,
            "ready": ready,
            "pids": live,
            "ports": ports_state,
            "url": url,
            "log_path": str(self._log_path()),
            "since": raw.get("started_at"),
            "env_id": raw.get("env_id"),
            "health": health,
        }

    def start(self, *, timeout: float = 120.0, no_wait: bool = False) -> dict:
        """启动服务. 阻塞到全部端口就绪或 timeout (no_wait 则 spawn 完即返).

        返 {ok, exit_code, error, pids, ports, url, elapsed_sec, already_running,
            adopted, log_path, env_id}; exit_code 语义: 6=ComfyUI 未跑 / 7=未安装 /
            8=依赖缺失 / 1=其他失败 / 0=成功(含 already_running).
        """
        with self._lifecycle_lock(wait_timeout=2.0) as acquired:
            if acquired:
                return self._start(timeout, no_wait)
        return self._busy_result()

    def _busy_result(self):
        return {"ok": False, "exit_code": 1, "service_id": self.spec.id,
                "error": tr("manager.is_busy_try_again_later", name=self.spec.name)}

    def _start(self, timeout, no_wait):
        start_t = time.time()
        result = {
            "ok": False, "exit_code": 1, "error": None,
            "pids": [], "ports": {}, "url": None,
            "elapsed_sec": 0.0, "already_running": False, "adopted": False,
            "log_path": str(self._log_path()), "env_id": None,
            "service_id": self.spec.id,
        }
        def _fail(error: str, exit_code: int, **extra) -> dict:
            result.update({"ok": False, "exit_code": exit_code, "error": error,
                           "elapsed_sec": time.time() - start_t}, **extra)
            return result

        # 1. 共用记录仍由其他环境使用时，保留进程和记录。
        ports = self._ports()
        if self.spec.id == "openjutsu":
            raw = self._raw_store()
            if raw and not self._owns_store(raw):
                occupied = [p for p in (raw.get("ports") or {}).values() if _port_listening(p)]
                if occupied or any(pidstore.is_alive(e["pid"]) for e in raw["processes"]):
                    port_text = "、".join(map(str, occupied))
                    error = tr("manager.another_openjutsu_environment_is_using_port", port_text=port_text) if occupied else (
                        tr("manager.stop_openjutsu_in_the_other_environment"))
                    return _fail(error, 1, port_in_use=bool(occupied))

        live = self._live_processes(clear_stale=self.spec.id != "openjutsu")
        adopted = False
        if not live and not self._raw_store() and self._try_adopt():
            live = self._live_processes()
            adopted = bool(live)
        if live:
            if self.spec.id == "openjutsu":
                listeners = self._matching_listeners(ports)
                if len(listeners) == len(ports):
                    result.update(ok=True, exit_code=0, already_running=True, adopted=adopted,
                                  pids=listeners, ports=ports, env_id=self._effective_env_id(),
                                  url=f"http://127.0.0.1:{ports['app']}",
                                  elapsed_sec=time.time() - start_t)
                    return result
            if self.spec.id == "h3-engine" and _port_listening(self._ports()["app"]):
                listener = self._runtime().owned_listener(self._paths(), self._ports())
                if not listener or all(e["pid"] != listener[0].pid for e in live):
                    return _fail(tr("manager.port_in_use_cannot_confirm_that"), 1, port_in_use=True)
            if self.spec.id != "openjutsu":
                result.update({"ok": True, "exit_code": 0, "already_running": True,
                           "adopted": adopted, "pids": live, "ports": ports,
                           "elapsed_sec": time.time() - start_t,
                           "env_id": self._effective_env_id()})
                return result

        # 3. 可用性 (退出码 7)
        avail = registry.availability(self.app, self.spec, env_id=self.env_id)
        if not avail["available"]:
            missing = ", ".join(avail["missing_markers"])
            return _fail(tr("manager.service_unavailable_or_missing_root_missing", name=self.spec.name, value3=avail['root'], missing=missing), 7)

        # 4. 依赖闸门 (退出码 8)
        try:
            paths = self._paths()
        except Exception as e:
            return _fail(tr("manager.cannot_resolve_path", e=e), 7)
        deps = self._runtime().check_deps(paths)
        if not deps["ok"]:
            return _fail(tr("manager.missing_dependencies") + ", ".join(deps["missing"]), 8,
                         missing=deps["missing"])

        # 5. 选一次实际 ComfyUI 端口，探活、代理和网页共用。
        comfy_port = self._comfyui_port(paths)
        if self.spec.requires_comfyui and not self._comfyui_running(comfy_port):
            return _fail(tr("manager.start_comfyui_before_starting_this_service"), 6)

        # 6. 端口预检
        raw = self._raw_store() if self.spec.id == "openjutsu" else None
        if self.spec.id == "openjutsu" and (
                live or (raw and self._owns_store(raw)) or self._matching_listeners(ports)):
            stopped = self._stop_openjutsu(timeout=10.0)
            if not stopped["ok"]:
                return _fail(stopped["error"], 1)
        result["ports"] = ports
        result["env_id"] = paths.get("env_id")
        for binding in self.spec.ports:
            port = ports.get(binding.role, binding.default_port)
            try:
                from core.probe import find_pids_by_port_safe
                occupy = find_pids_by_port_safe(str(port))
            except Exception:
                occupy = []
            if occupy or _port_listening(port):
                return _fail(tr("manager.port_in_use_pid_stop_that", port=port, value3=', '.join(map(str, occupy)), config_key=binding.config_key),
                             1, port_in_use=True)

        # 7. 日志文件
        log_path = self._log_path()
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            if log_path.exists():
                log_path.unlink()
        except Exception:
            pass

        def _append_log(text: str) -> None:
            try:
                with open(log_path, "a", encoding="utf-8", errors="replace") as hf:
                    hf.write(text)
            except Exception:
                pass

        _append_log(f"=== {self.spec.id} spawn at {datetime.now().isoformat()} ===\n")

        # 8. 步骤执行. 步骤由 runtime 决定 (新接口 build_steps): 一次性步骤
        #    ("once", 跑完必须退出 0) + 长驻步骤 ("long", 一直挂着).
        #    openjutsu 仍是老接口 (build_step_cmd/build_proxy_cmd/build_app_cmd),
        #    这里做兼容回落, 两个 runtime 共用同一条执行链.
        try:
            steps = self._build_steps(paths, ports, comfy_port)
        except Exception as e:
            error = tr("manager.could_not_build_launch_command", e=e)
            _append_log(error + "\n")
            return _fail(error, 1)
        if not steps:
            return _fail(tr("manager.no_startup_steps_provided"), 1)

        log_mode = self._log_mode()
        processes: List[Dict[str, Any]] = []
        for step in steps:
            role = str(step.get("role") or "app")
            kind = str(step.get("kind") or "long")
            cmd, env, cwd = step["cmd"], step["env"], step["cwd"]
            _append_log(f"cmd[{role}]: {' '.join(str(c) for c in cmd)}\ncwd: {cwd}\n")
            if kind == "once":
                step_ok, step_err = self._run_step(cmd, env, cwd, log_path,
                                                   role=role, timeout=600)
                if not step_ok:
                    return _fail(tr("manager.step_failed_log", role=role, step_err=step_err, log_path=log_path), 1)
                continue
            try:
                proc = self._spawn(role, cmd, env, cwd, log_path, log_mode=log_mode)
            except Exception as e:
                # 已起的部分进程清掉, 不留半套
                self._kill_spawned()
                self._clear_store()
                return _fail(tr("manager.could_not_start", role=role, e=e), 1)
            processes.append({"pid": proc.pid, "role": role})
            try:
                self._write_store(processes, ports, log_path, env_id=paths.get("env_id"))
            except Exception:
                pass

        result["pids"] = processes
        if self.spec.browser_url_role:
            result["url"] = f"http://127.0.0.1:{ports.get(self.spec.browser_url_role, 0)}"

        # 10. 等就绪 (默认看端口; runtime 可再给一个语义探针, 如 H3 的
        #     /api/health —— 端口通不代表「是我们的服务」)
        if no_wait:
            result.update({"ok": True, "exit_code": 0,
                           "elapsed_sec": time.time() - start_t})
            return result

        probe = self._ready_probe()
        owned = getattr(self._runtime(), "owned_listener", None)
        deadline = time.time() + timeout
        ready = False
        listeners = []
        dead_roles: List[str] = []
        while time.time() < deadline:
            dead_roles = [role for role, v in self._procs.items()
                          if v["proc"].poll() is not None]
            if dead_roles and (self.spec.id != "openjutsu" or "proxy" in dead_roles
                               or self._procs["app"]["proc"].returncode != 0):
                break
            if all(_port_listening(p) for p in ports.values()):
                if self.spec.id == "openjutsu":
                    listeners = self._matching_listeners(ports, {r: True for r in ports})
                    if len(listeners) != len(ports):
                        time.sleep(0.5)
                        continue
                elif owned:
                    listener = owned(paths, ports)
                    if not listener or all(e["pid"] != listener[0].pid for e in processes):
                        time.sleep(0.5)
                        continue
                elif probe is not None:
                    try:
                        if not probe(paths, ports):
                            time.sleep(0.5)
                            continue
                    except Exception:
                        time.sleep(0.5)
                        continue
                ready = True
                break
            time.sleep(0.5)

        if ready:
            # npm 的根进程可能先退出。记录实际监听端口的 Next 进程。
            if listeners:
                try:
                    self._write_store(listeners, ports, log_path, env_id=paths.get("env_id"))
                except OSError:
                    # 启动时的 PID 记录仍可用于清理，Next 监听进程也可按端口找回。
                    pass
            result["pids"] = [{"pid": e["pid"], "role": e["role"]}
                              for e in self._live_processes()] or processes
            result.update({"ok": True, "exit_code": 0,
                           "elapsed_sec": time.time() - start_t})
            return result

        if dead_roles:
            # 某根进程已死 → 半套状态无意义, 全清
            if self.spec.id == "openjutsu":
                self._stop_openjutsu(timeout=10.0)
            else:
                self._kill_spawned()
                self._clear_store()
            return _fail(tr("manager.process_exited_at_startup_log", value1=', '.join(dead_roles), log_path=log_path), 1)

        # 超时但进程都活着: 语义同 webui (不杀, 留给用户 stop/查日志)
        try:
            getattr(self.app, "logger", None) and self.app.logger.warning(
                "%s 启动超时 (%.0fs), 进程仍在运行", self.spec.id, timeout)
        except Exception:
            pass
        return _fail(tr("manager.startup_timed_out_after_s_log", name=self.spec.name, timeout=timeout, log_path=log_path), 1)

    def stop(self, *, timeout: float = 10.0, force: bool = False) -> dict:
        """停止服务 (幂等, 未跑返 ok=True). 树杀 + 身份过滤清残."""
        with self._lifecycle_lock(wait_timeout=2.0) as acquired:
            if acquired:
                if self.spec.id == "h3-engine":
                    return self._stop_h3(timeout, force)
                return self._stop_openjutsu(timeout)
        return self._busy_result()

    def _stop_openjutsu(self, timeout):
        from core.probe import clear_port_pid_cache, find_pids_by_port_safe

        start_t = time.time()
        raw = self._raw_store()
        own_store = raw is not None and self._owns_store(raw)
        ports = set(self._ports().values())
        if own_store:
            ports.update((raw.get("ports") or {}).values())
        elif raw:
            # 两个环境可指向同一目录（包括 junction）。这时只能从记录的环境停服。
            recorded_root, root = raw.get("root"), self._root()
            if not recorded_root or (root and os.path.normcase(os.path.realpath(root)) ==
                                     os.path.normcase(os.path.realpath(recorded_root))):
                ports.difference_update((raw.get("ports") or {}).values())
        pids = {e["pid"] for e in self._live_processes(clear_stale=False)}
        pids.update(v["proc"].pid for role, v in self._procs.items()
                    if v["proc"].poll() is None and self._matches_role(v["proc"].pid, role))
        killed = False
        for pid in pids:
            killed |= proctree.kill_tree(pid, timeout=max(3.0, timeout))
        clear_port_pid_cache()
        listening = [port for port in sorted(ports) if _port_listening(port)]
        killed |= bool(proctree.sweep_stragglers(listening, self._identity_rules(), self._root()))
        clear_port_pid_cache()

        residual = [port for port in listening if _port_listening(port)]
        still_ours = any(
            proctree.is_our_pid(pid, self._identity_rules(), self._root())
            for port in residual for pid in find_pids_by_port_safe(str(port))
        ) or bool(self._live_processes(clear_stale=False))
        if not still_ours:
            if own_store:
                self._clear_store()
            self._kill_spawned(join_only=True)

        return {
            "ok": not still_ours,
            "exit_code": 1 if still_ours else 0,
            "killed": killed,
            "residual_ports": residual,
            "elapsed_sec": time.time() - start_t,
            "error": tr("manager.could_not_stop_openjutsu_in_this") if still_ours else None,
            "service_id": self.spec.id,
        }

    def _stop_h3(self, timeout: float, force: bool) -> dict:
        import psutil

        start_t = time.time()
        ports = self._ports()
        port = ports["app"]
        killed = False
        error = None
        raw = self._raw_store() or {}
        env = self._effective_env_id()
        foreign_store = bool(raw.get("env_id") and env and raw["env_id"] != env)
        listener = None
        try:
            paths = self._paths()
            runtime = self._runtime()
            listener = runtime.owned_listener(paths, ports) if _port_listening(port) else None
            if listener:
                process, health = listener
                if health.get("idle") is False and not force:
                    error = tr("manager.h3_studio_is_rendering_if_you")
                else:
                    process.terminate()
                    process.wait(timeout=timeout)
                    killed = True
            elif not _port_listening(port) and not foreign_store:
                launch = self._procs.get("app")
                if launch and launch["proc"].poll() is None:
                    # A handle created by this manager also covers a service
                    # that has not bound the port yet.
                    process = launch["proc"]
                    process.terminate()
                    process.wait(timeout=timeout)
                    killed = True
                elif self._live_processes():
                    error = tr("manager.h3_studio_not_ready_cannot_verify")
        except (psutil.Error, subprocess.SubprocessError, OSError, RuntimeError) as exc:
            error = tr("manager.could_not_stop_h3_studio", exc=exc)
        residual = [port] if _port_listening(port) else []
        if residual and not killed and not error:
            error = tr("manager.port_in_use_cannot_verify_h3", port=port)
        if not error and not residual and not foreign_store:
            self._clear_store()
            self._kill_spawned(join_only=True)
        if residual and not error:
            error = tr("manager.port_still_in_use_after_stopping", port=port)
        return {"ok": not error, "exit_code": 1 if error else 0,
                "killed": killed, "residual_ports": residual,
                "elapsed_sec": time.time() - start_t, "error": error,
                "service_id": self.spec.id}

    def install(self, *, on_progress=None, repo_url=None) -> dict:
        """下载安装服务本体 (runtime 提供 install 钩子时).

        幂等: 目标目录已有内容 → 跳过下载 (不删用户数据), 返回 already_exists.
        """
        return self._run_maintenance(tr("common.install"), self._install, on_progress=on_progress,
                                     repo_url=repo_url)

    def _install(self, *, on_progress=None, repo_url=None) -> dict:
        rt = self._runtime()
        fn = getattr(rt, "install", None)
        if not callable(fn):
            return {"ok": False, "error": tr("manager.download_unavailable_for_service_s") % self.spec.name,
                    "exit_code": 1, "service_id": self.spec.id}
        try:
            paths = self._paths()
        except Exception as e:
            return {"ok": False, "error": tr("manager.cannot_resolve_path_s") % e, "exit_code": 7,
                    "service_id": self.spec.id}
        try:
            res = fn(self.app, paths, on_progress=on_progress, repo_url=repo_url)
        except TypeError:
            res = fn(self.app, paths, on_progress=on_progress)
        except Exception as e:
            return {"ok": False, "error": tr("manager.download_failed_s") % e, "exit_code": 1,
                    "service_id": self.spec.id}
        res.setdefault("exit_code", 0 if res.get("ok") else 1)
        res["service_id"] = self.spec.id
        return res

    def setup(self, *, on_progress=None) -> dict:
        """装服务的运行依赖 (runtime 提供 setup 钩子时)."""
        return self._run_maintenance(tr("common.install_dependencies"), self._setup, on_progress=on_progress)

    def _setup(self, *, on_progress=None) -> dict:
        rt = self._runtime()
        fn = getattr(rt, "setup", None)
        if not callable(fn):
            return {"ok": False, "error": tr("manager.service_s_needs_no_dependencies") % self.spec.name,
                    "exit_code": 1, "service_id": self.spec.id}
        try:
            paths = self._paths()
        except Exception as e:
            return {"ok": False, "error": tr("manager.cannot_resolve_path_s") % e, "exit_code": 7,
                    "service_id": self.spec.id}
        try:
            res = fn(self.app, paths, on_progress=on_progress)
        except Exception as e:
            return {"ok": False, "error": tr("manager.dependency_installation_failed_s") % e, "exit_code": 1,
                    "service_id": self.spec.id}
        res.setdefault("exit_code", 0 if res.get("ok") else 1)
        res["service_id"] = self.spec.id
        return res

    def update(self, *, on_progress=None, replace_link=None) -> dict:
        """更新链 (委托 runtime). 前置: 服务已安装且未在跑."""
        return self._run_maintenance(tr("common.update"), self._update, on_progress=on_progress,
                                     replace_link=replace_link)

    def _update(self, *, on_progress=None, replace_link=None) -> dict:
        if self.spec.id != "openjutsu" and self._find_live_processes():
            return {"ok": False, "error": tr("manager.stop_the_service_before_updating"),
                    "exit_code": 1, "service_id": self.spec.id}
        avail = registry.availability(self.app, self.spec, env_id=self.env_id)
        if not avail["available"]:
            return {"ok": False, "error": tr("manager.service_not_installed_cannot_update"), "exit_code": 7,
                    "service_id": self.spec.id}
        try:
            paths = self._paths()
        except Exception as e:
            return {"ok": False, "error": tr("manager.cannot_resolve_path", e=e), "exit_code": 7,
                    "service_id": self.spec.id}
        if replace_link is not None:
            if self.spec.id != "h3-engine" or paths["root"] != replace_link:
                return {"ok": False, "error": tr("manager.install_path_changed_confirm_again"), "exit_code": 1,
                        "service_id": self.spec.id}
            res = self._runtime().replace_linked_install(self.app, paths, on_progress=on_progress)
        else:
            res = self._runtime().update(self.app, paths, on_progress=on_progress)
        res.setdefault("exit_code", 0 if res.get("ok") else 1)
        res["service_id"] = self.spec.id
        return res

    def _run_maintenance(self, action, operation, **kwargs):
        with self._lifecycle_lock(wait_timeout=2.0) as acquired:
            if not acquired:
                return self._busy_result()
            if self.spec.id != "openjutsu":
                return operation(**kwargs)
            if self._live_processes() or self._matching_listeners(self._ports()):
                return {"ok": False, "exit_code": 1, "service_id": self.spec.id,
                        "error": tr("manager.stop_openjutsu_in_this_environment_first", action=action)}
            result = operation(**kwargs)
            try:
                log_path = self._log_path()
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as log:
                    log.write(f"\n=== OpenJutsu {action} ({datetime.now().isoformat()}) ===\n")
                    log.write((result.get("log") or result.get("error") or "完成") + "\n")
            except OSError:
                pass
            return result

    def remove(self, *, expected_root: Path) -> dict:
        """Remove the confirmed installation by moving it intact outside the service roots."""
        def failure(message, code=1):
            return {"ok": False, "error": message, "exit_code": code, "service_id": self.spec.id}

        with self._lifecycle_lock(wait_timeout=2.0) as acquired:
            if not acquired:
                return self._busy_result()
            root = self._root()
            if root is None or not root.is_dir():
                return failure(tr("companion.no_installation_folder_to_remove_in"), 7)
            if root != expected_root:
                return failure(tr("manager.installation_path_changed_or_points_to"))

            try:
                if root.resolve(strict=True) != root:
                    return failure(tr("manager.cannot_remove_a_linked_installation", root=root))
                if self._find_live_processes() or self._matching_listeners(self._ports()):
                    return failure(tr("manager.stop_before_removal", name=self.spec.name))
                if self.spec.id == "h3-engine" and self._comfyui_running():
                    return failure(tr("manager.stop_comfyui_before_removing_h3_studio"))

                package = root.parents[len(Path(self.spec.root).parts) - 1]
                archive = package / "launcher" / "removed-services"
                if archive.resolve() != archive:
                    return failure(tr("manager.cannot_remove_backup_path_contains_a", archive=archive))
                archive.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                backup = archive / f"{root.name}-{stamp}-{uuid4().hex[:8]}"
                root.rename(backup)
            except OSError as exc:
                return failure(tr("manager.cannot_move_the_installation_close_programs", exc=exc))

        return {"ok": True, "exit_code": 0, "backup_path": str(backup), "service_id": self.spec.id}

    # ---------------- 内部 ----------------

    def _port_of(self, ports: Dict[str, int], role: str, fallback: int) -> int:
        """某个 role 的生效端口 (spec 声明的默认值为兜底)."""
        for b in self.spec.ports:
            if b.role == role:
                return int(ports.get(role, b.default_port))
        return int(ports.get(role, fallback))

    def _build_steps(self, paths: Dict[str, Any], ports: Dict[str, int],
                     comfy_port: Optional[int] = None) -> List[Dict[str, Any]]:
        """runtime 给出的启动步骤列表.

        新接口 (build_steps): 返回 [{"role", "kind": "once"|"long", "cmd", "env", "cwd"}].
        老接口兼容 (openjutsu): build_step_cmd / build_proxy_cmd / build_app_cmd,
        这里翻译成同一种形状 —— 执行链只有一条, 免得两个 runtime 各写一套.
        """
        rt = self._runtime()
        if comfy_port is None:
            comfy_port = self._comfyui_port(paths)
        builder = getattr(rt, "build_steps", None)
        if builder is not None:
            steps = builder(paths, ports, comfy_port)
            return list(steps or [])
        steps: List[Dict[str, Any]] = []
        step_cmd = getattr(rt, "build_step_cmd", None)
        if step_cmd is not None:
            cmd, env, cwd = step_cmd(paths)
            steps.append({"role": "build", "kind": "once",
                          "cmd": cmd, "env": env, "cwd": cwd})
        proxy_port = self._port_of(ports, "proxy", 8197)
        app_port = self._port_of(ports, "app", 8198)
        proxy_cmd = getattr(rt, "build_proxy_cmd", None)
        if proxy_cmd is not None:
            cmd, env, cwd = proxy_cmd(paths, proxy_port, comfy_port)
            steps.append({"role": "proxy", "kind": "long",
                          "cmd": cmd, "env": env, "cwd": cwd})
        app_cmd = getattr(rt, "build_app_cmd", None)
        if app_cmd is not None:
            cmd, env, cwd = app_cmd(paths, app_port, proxy_port, comfy_port)
            steps.append({"role": "app", "kind": "long",
                          "cmd": cmd, "env": env, "cwd": cwd})
        return steps

    def _log_mode(self) -> str:
        """子进程输出方式: "pipe" (默认, launcher 进程内的 drain 线程转发) 或
        "file" (子进程直接写日志文件).

        "file" 的理由: CLI 起完就退出时, 管道读端随 launcher 进程一起消失,
        子进程再写 stdout 会抛 BrokenPipeError —— Flask 这类每次请求都写日志的
        服务会直接把请求打挂. 长驻服务一律用 file.
        """
        try:
            mode = getattr(self._runtime(), "log_mode", None)
            if callable(mode):
                return "file" if str(mode()) == "file" else "pipe"
        except Exception:
            pass
        return "pipe"

    def _ready_probe(self):
        """runtime 的语义就绪探针 (可选): fn(paths, ports) -> bool.

        默认只看端口在不在听. H3 提供了 HTTP 健康探针 (/api/health) —— 端口通
        不等于「跑的是我们的工作台」, 端口被别的 app 抢走时端口照样是通的.
        """
        try:
            probe = getattr(self._runtime(), "ready_probe", None)
            if callable(probe):
                return probe
        except Exception:
            pass
        return None

    def _comfyui_running(self, port: Optional[int] = None) -> bool:
        if self.spec.id == "openjutsu":
            try:
                from core.probe import find_pids_by_port_safe, is_http_reachable
                paths = self._paths()
                if port is None:
                    port = self._comfyui_port(paths)
                owns_pid = self._runtime().owns_comfyui_pid
                return any(owns_pid(paths, pid)
                           for pid in find_pids_by_port_safe(str(port))) and is_http_reachable(
                               self.app, port=port)
            except Exception:
                return False
        try:
            from core.cli.runner import service_status
            return bool((service_status(self.app) or {}).get("running"))
        except Exception:
            return False

    def _comfyui_port(self, paths: Optional[dict] = None) -> int:
        try:
            if self.spec.id == "openjutsu":
                return int(self._runtime().comfyui_port(self.app, paths))
            return int(self._runtime().comfyui_port(self.app))
        except Exception:
            return 8188

    def _spawn(self, role: str, cmd: list, env: dict, cwd: str, log_path: Path,
               log_mode: str = "pipe"):
        """起一个长驻子进程.

        log_mode="file": 子进程 stdout/stderr 直接指向日志文件 (父进程这边关掉
        自己的句柄, 子进程持有独立副本) —— launcher 退出后子进程照样能写日志.
        log_mode="pipe": 老行为, launcher 进程内的 drain 线程把管道内容写进日志
        (带 "[role] " 前缀, 多进程输出合一的可读性靠它).
        """
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        if log_mode == "file":
            fh = open(log_path, "ab")
            try:
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=fh, stderr=subprocess.STDOUT,
                    cwd=cwd, env=env, close_fds=True, creationflags=creationflags,
                )
            finally:
                try:
                    fh.close()
                except Exception:
                    pass
            self._procs[role] = {"proc": proc, "thread": None}
            return proc
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, cwd=cwd, env=env, close_fds=True,
            creationflags=creationflags,
        )
        t = threading.Thread(target=self._drain, args=(proc, role, log_path),
                             daemon=True, name=f"{self.spec.id}_{role}_drain")
        t.start()
        self._procs[role] = {"proc": proc, "thread": t}
        return proc

    def _drain(self, proc: subprocess.Popen, role: str, log_path: Path) -> None:
        """逐行写日志, 加 [role] 前缀 (多进程输出合一的可读性靠它)."""
        stream = None
        try:
            if proc.stdout is None:
                return
            stream = proc.stdout
            prefix = ("[" + role + "] ").encode("utf-8")
            for raw in stream:
                try:
                    with open(log_path, "ab") as lf:
                        lf.write(prefix + raw)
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

    def _run_step(self, cmd: list, env: dict, cwd: str, log_path: Path, *,
                  role: str, timeout: float) -> tuple:
        """一次性步骤: Popen + 流式写日志 + 有界等待. 返 (ok, error)."""
        try:
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, cwd=cwd, env=env,
                                    close_fds=True, creationflags=creationflags)
        except Exception as e:
            return False, str(e)
        t = threading.Thread(target=self._drain, args=(proc, role, log_path),
                             daemon=True, name=f"{self.spec.id}_{role}_step")
        t.start()
        deadline = time.time() + timeout
        while time.time() < deadline:
            rc = proc.poll()
            if rc is not None:
                t.join(timeout=2.0)
                return (rc == 0), (None if rc == 0 else f"exit {rc}")
            time.sleep(0.3)
        proctree.kill_tree(proc.pid)
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        t.join(timeout=2.0)
        return False, tr("manager.timed_out_s", timeout=timeout)

    def _kill_spawned(self, *, join_only: bool = False) -> None:
        """清理自有句柄记录; join_only=True 只收线程不杀进程 (进程已被树杀的收尾)."""
        for role, v in list(self._procs.items()):
            proc = v["proc"]
            if not join_only:
                try:
                    if proc.poll() is None:
                        proctree.kill_tree(proc.pid)
                except Exception:
                    pass
        for role, v in list(self._procs.items()):
            t = v.get("thread")
            if t is None:
                continue
            try:
                t.join(timeout=2.0)
            except Exception:
                pass
        self._procs.clear()

    def _clear_store(self) -> None:
        try:
            raw = self._raw_store() if self.spec.id == "openjutsu" else None
            if raw and not self._owns_store(raw):
                return
            pidstore.clear(self._pidfile_path())
        except Exception:
            pass
