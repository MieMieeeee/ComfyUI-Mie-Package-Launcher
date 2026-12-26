"""插件（custom_nodes）管理服务 —— 包装 ComfyUI-Manager 的 cm-cli。

为什么是 cm-cli 而不是 Manager 的 HTTP API：
- HTTP API（/manager/queue/* 等）路由挂在 ComfyUI server 上，必须 ComfyUI 在跑。
- cm-cli.py 用 ComfyUI 内置 python + COMFYUI_PATH 即可**独立运行**（import manager_core，
  不 import manager_server），复用 Manager 全部能力：git 更新 + 每个插件的 pip 依赖
  （PIPFixer）+ CNR registry + snapshot。
- 队列 API 只用于 uninstall/disable/enable（纯目录操作）。install/update 明确**不走**
  队列 API（2026-10 策略调整）：队列任务完成后 Manager 网页前端会弹「Apply/重启」，
  用户点击产生 os.execv 换 PID 的重启（启动器跟踪不到），且更新写入的依赖会被
  「预约」到启动脚本列表，下次启动触发 prestartup 的「Restarting to reapply
  dependency installation」二次重启链（Windows 下其 execv 命令不可靠）——曾把
  运行中的 ComfyUI 静默搞死。启动器语义是「重启 ComfyUI 后生效」，重启时机自己掌握。

调用形态（传统版优先 cm_fast，Python 包版直接调用当前环境的模块）：
    传统版 [python_path, cm_fast.py|cm_cli_path, "update", "all"]
    Python 包版 [python_path, "-m", "cm_cli", "update", *plugin_ids]
    env: COMFYUI_PATH=<comfyui_dir>   # cm-cli.py:26 靠它定位 ComfyUI
         CM_FAST_MANAGER_DIR=<manager_dir>  # 仅 cm_fast：定位 cm-cli.py（可选，可推导）
    cwd: 传统版的 ComfyUI-Manager 目录或活动 Python 的 site-packages

cm_fast 包装器（services/_runner_scripts/cm_fast.py，运行时物化）：
- 原生 cm-cli 硬编码 reload(dont_wait=False) + Windows getctime/NTFS 隧道使
  缓存永远判过期 → 每次调用同步全量拉 CNR ~5.5 分钟（实测）。
- 包装器 monkey-patch is_file_created_within_one_day(mtime) + reload(dont_wait=True)，
  行为/参数/输出行与 cm-cli 完全一致；install(CNR) 且缓存文件缺失时 exit 3，
  本服务收到 3 自动转原生 cm-cli 兜底（付一次慢速全量建缓存）。

Phase 1：仅 update（update_all / update_selected）。
后续（cm-cli 已支持，同一套 _run_cmcli 包装）：
    simple-show（列已装，注意依赖 registry 数据，本地模式可能为空）/ install /
    uninstall / enable / disable / fix / save-snapshot ...
"""
from __future__ import annotations

from core.i18n import tr
import os
import logging
import itertools
import json
import re
import sys
import threading
import time
import subprocess
import concurrent.futures
from pathlib import Path
from typing import Any, Optional

from config.migrations import resolve_active_paths
from utils import paths as PATHS
from utils.common import run_hidden


def _parse_version(v: str) -> tuple:
    """把语义版本字符串（如 '1.2.10'）转成可比较的元组 (1, 2, 10)。

    非数字段当 0 处理；空串/nightly 等 → (-1,) 保证小于任何正式版。
    用于 CNR 插件「本地版本 < registry 最新版」判断。
    """
    if not v:
        return (-1,)
    parts = []
    for p in str(v).split("."):
        try:
            parts.append(int(p))
        except (ValueError, TypeError):
            parts.append(0)
    return tuple(parts) if parts else (-1,)

# cm-cli update 全量可能很久（N 个插件 git + pip）；给个宽松上限。
_DEFAULT_TIMEOUT = 3600
# 返回 log 截断长度（cm-cli 输出是人类文本，可能很长）。
_LOG_LIMIT = 4000
# cm_fast 包装器约定退出码：install(CNR) 时 registry 缓存文件缺失，需转原生 cm-cli。
_CM_FAST_EXIT_CACHE_MISSING = 3
# Manager HTTP API 探测缓存 TTL（秒）；轮询间隔（秒）。
_API_PROBE_TTL = 30.0
_API_POLL_INTERVAL = 1.0
# git pull 失败 stderr 命中这些特征 → 归类为网络/镜像问题（区别于代码冲突），
# detail 明确提示重试/换代理，避免用户当成插件本身坏了（issue #107 截图里的
# gh-proxy.com schannel SSL 握手失败即此类）。
_GIT_NET_ERR_MARKERS = (
    "schannel", "ssl", "tls", "unable to access", "could not resolve host",
    "failed to connect", "connection was reset", "connection timed out",
    "rpc failed", "failed to receive handshake",
)
# outdated_plugins 的 git ls-remote 并发度。IO 等待型（网络往返），线程数翻倍
# 不增加 CPU 压力；8 是实测平衡点（30+ git 插件：串行 ~50s → 8 并发 ~7s）。
# 再高会撞镜像/远端的并发限流，得不偿失。
_OUTDATED_MAX_WORKERS = 8


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise concurrent.futures.CancelledError


logger = logging.getLogger("comfyui_launcher")
# 流式执行 cm-cli 时的日志序号（便于在 launcher.log 检索某次 install 的完整原始输出）
_stream_counter = itertools.count(1)


def _truncate(text: str, limit: int = _LOG_LIMIT) -> str:
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"


def _tail(text: str, limit: int = _LOG_LIMIT) -> str:
    """取文本**尾部** limit 个字符（头部截断带标记）。

    为什么不用 _truncate：cm-cli 失败时的 traceback 在输出**末尾**，_truncate 保留
    头部会把 traceback 整段切掉 → 失败弹窗只剩一句「cm-cli update 退出码 1」，
    用户和开发者都看不到真正原因（issue #111）。错误详情一律走 _tail。
    """
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)
    if len(text) <= limit:
        return text
    return tr("plugin.leading_characters_omitted", value1=len(text) - limit) + text[-limit:]


def _cmcli_output(res: dict) -> str:
    """把一次 cm-cli 调用的 stdout/stderr 合成一段文本。

    流式路径 stderr 已并入 stdout（非流式才有独立 stderr），两段都非空时按
    stdout → stderr 顺序拼接（traceback 在 stderr，保留在尾部）。

    非 str 值一律忽略（测试里 _run_cmcli 常被 mock 成 MagicMock，直接 .strip()
    会拿到 MagicMock 再 join 炸掉）。
    """
    parts = []
    for key in ("stdout", "stderr"):
        v = res.get(key) if isinstance(res, dict) else None
        if not isinstance(v, str):
            continue
        v = v.strip()
        if v:
            parts.append(v)
    return "\n".join(parts)


_UPDATE_SKIP = re.compile(
    r"^\s*\d+\s*/\s*\d+\s*\[\s*SKIPPED\s*\]\s*:\s*(.+?)\s*=>\s*"
    r"(Not installed|Not found|Disabled)\s*$", re.IGNORECASE,
)


def _cmcli_update_progress(raw: str) -> Optional[tuple[int, int, str]]:
    """解析 cm-cli update 的逐插件进度行，供进度弹窗驱动 k/N 进度条。

    cm-cli（含 cm_fast 包装器，输出行一致）每完成一个插件打一行：
        "1/5 [  UPDATED ]: comfyui-foo => done"
        "3/12 [  SKIPPED  ]: ComfyUI-MiniMaxH3-Context-Loop => Not installed"
    即 "{done}/{total} [ {状态} ]: {插件名} => {结果}"（名字可能带 => 后的结果尾巴，
    结果本身可能折行——只取 => 前的名字）。FETCH DATA / git 原始输出等噪声行返回
    None。返回 (done, total, name)。
    """
    if not raw:
        return None
    line = raw.strip()
    m = re.match(r"^(\d+)\s*/\s*(\d+)\s*\[\s*[^\]]*\]\s*:\s*(.+?)(?:\s*=>.*)?$", line)
    if not m:
        return None
    try:
        done, total = int(m.group(1)), int(m.group(2))
    except ValueError:
        return None
    if done < 1 or total < 1 or done > total:
        return None
    name = m.group(3).strip()
    return (done, total, name) if name else None


def _cmcli_install_stage(raw: str) -> Optional[str]:
    """把一行 cm-cli install 输出映射成中文阶段消息。

    重要：cm-cli（ComfyUI-Manager）install 时，git/pip 子进程的原始输出被 Popen
    capture（stdout=PIPE，不透传），所以这里匹配的是 **cm-cli 自己用 print 输出
    的阶段文案**（见 manager_core.gitclone_install / try_install_script），而非
    git/pip 的原始行（那些拿不到）。无匹配返回 None（调用方据此决定是否更新 UI，
    避免刷屏）。
    """
    if not raw:
        return None
    line = raw.rstrip("\r\n")
    low = line.lower()

    # cm-cli 自己 print 的阶段（manager_core.gitclone_install / try_install_script）
    if line.startswith("Download: git clone") or line.startswith("CLONE into"):
        return tr("plugin.cloning_git_repository")
    if line == "Installation was successful.":
        return tr("plugin.clone_complete_preparing_dependencies")
    if "install: pip packages" in low:
        return tr("plugin.installing_python_dependencies")
    if line.startswith("Try fixing:") or line.startswith("Attempt to fixing"):
        return tr("plugin.repairing_dependencies")
    if line.startswith("STASH:"):
        return tr("plugin.handling_local_changes")
    # "Install: <url>" —— 开始（放最后，避免和 "Install: pip packages" 冲突）
    if line.startswith("Install: "):
        return tr("plugin.starting_installation")
    return None


class PluginService:
    """把 ComfyUI-Manager 的 cm-cli 当 subprocess 调用。"""

    def __init__(self, app):
        self.app = app
        # P1-3 meta-review：_fill_git_info 的 per-plugin git info 5 分钟 TTL 缓存
        # key: str(plugin_dir)，value: {"ts": monotonic秒, "version":..., "remote_url":..., "local_date":...}
        # 写操作（更新/安装/卸载/启用禁用）必须主动 evict，别让老版本号留在缓存里。
        self._git_info_cache: dict[str, dict[str, Any]] = {}
        self._git_info_ttl: float = 5 * 60.0  # 5 分钟
        # P2-2 meta-review：list_registry_plugins 的单条文件 mtime 缓存。
        # key: (str(path), mtime_ns)，value: parsed list[dict]
        # 每次调用先找最文件，mtime 同则直接返回上次解析结果，避免每次搜索重扫 2MB JSON。
        self._reg_cache: tuple = (None, None, None)  # (path_str, mtime_ns, result)
        # CNR registry 双索引缓存（id → entry / repo url → entry），同样 mtime 失效
        self._reg_index_cache: tuple = (None, None, None)
        # Manager API 可用性探测缓存 (port, ts, ok)，TTL 见 _API_PROBE_TTL
        self._api_probe_cache: tuple = (None, 0.0, False)
        # issue #107：CNR 插件重装后版本未动过的抑制集。
        # key: str(plugin_dir)，value: (重装后 pyproject version, 当时的 registry latest)。
        # outdated_plugins 对命中且两元组都没变的插件不再重复标记「有更新」——
        # 否则上游元数据不一致时「扫描说有更新 → 更新 → 版本没动」永久循环。
        self._cnr_nomove: dict[str, tuple] = {}

    # ---- 缓存辅助（P1-3 meta-review）----
    def _evict_git_info_cache(self, target: Any = None) -> None:
        """失效 git info 缓存。

        target 取值：
        - None              → 清空全部（安装新插件 / 不确定改了哪些时用）
        - str(plugin_name)  → 按插件名 evict（对应 custom_nodes/<name>）
        - Path(plugin_dir)  → 按插件目录 evict
        - list[str] / list[Path] → 批量 evict
        """
        try:
            c = self._git_info_cache
            if target is None:
                c.clear()
                return
            tgts = target if isinstance(target, (list, tuple)) else [target]
            cn_dir = PATHS.plugins_dir(self._comfyui_dir())
            for t in tgts:
                try:
                    if isinstance(t, Path):
                        c.pop(str(t), None)
                    elif isinstance(t, str):
                        # 传目录直接 pop；传插件名拼 custom_nodes/<name> 再 pop
                        if t in c:
                            c.pop(t, None)
                        else:
                            c.pop(str(cn_dir / t), None)
                except Exception:
                    pass
        except Exception:
            pass

    # ---- 路径解析（全部复用 utils.paths，无新配置）----
    def _comfyui_dir(self) -> Path:
        # comfy_root_from_config 已自带 /ComfyUI，返回的就是 ComfyUI 代码目录
        # （即 COMFYUI_PATH 应设的值，也是 custom_nodes 的父目录）。
        return PATHS.comfy_root_from_config(getattr(self.app, "config", None))

    def configured_root(self) -> Path | None:
        """Return the active ComfyUI code directory when it contains main.py."""
        paths = resolve_active_paths(getattr(self.app, "config", None) or {})
        if not str(paths.get("comfyui_root") or "").strip():
            return None
        try:
            root = PATHS.get_comfy_root(paths)
            return root if (root / "main.py").is_file() else None
        except (OSError, ValueError):
            return None

    def _python_exec(self) -> Optional[str]:
        try:
            # 多环境支持：读激活环境的 python_path
            paths = self.app.get_active_paths() if hasattr(self.app, "get_active_paths") \
                else (getattr(self.app, "config", None) or {}).get("paths", {})
            py_cfg = (paths or {}).get("python_path") or "python_embeded/python.exe"
            return str(PATHS.resolve_python_exec(self._comfyui_dir(), py_cfg))
        except Exception:
            return None

    def _cm_cli_path(self) -> Optional[Path]:
        """Find the CLI in the active environment, never the launcher's Python."""
        legacy = self._comfyui_dir() / "custom_nodes" / "ComfyUI-Manager" / "cm-cli.py"
        py = self._python_exec()
        if py and Path(py).is_file():
            prefix = Path(py).parent
            if prefix.name.lower() == "scripts":
                prefix = prefix.parent
            packages = prefix / "Lib" / "site-packages"
            module = packages / "cm_cli" / "__main__.py"
            if module.is_file() and (packages / "comfyui_manager").is_dir():
                if not legacy.is_file() or self._new_manager_enabled():
                    return module
        return legacy if legacy.is_file() else None

    def _new_manager_enabled(self) -> bool:
        opts = (getattr(self.app, "config", None) or {}).get("launch_options") or {}
        if not isinstance(opts, dict):
            opts = {}
        extra = getattr(self.app, "extra_launch_args", None)
        args = extra.get() if extra is not None else opts.get("extra_args", "")
        enabled = getattr(self.app, "use_new_manager", None)
        return bool(opts.get("use_new_manager") or (enabled is not None and enabled.get())
                    or "--enable-manager" in str(args).split())

    @staticmethod
    def _module_cli(cm: Optional[Path]) -> bool:
        return cm is not None and cm.name == "__main__.py" and cm.parent.name == "cm_cli"

    def _cmcli_invocation(self, py, cm, script, args):
        """Keep streaming and blocking calls on the same backend and Git settings."""
        root = self._comfyui_dir()
        env = os.environ.copy()
        env["COMFYUI_PATH"] = str(root)
        env.pop("CM_FAST_MANAGER_DIR", None)
        if self._module_cli(cm):
            cmd = [py, "-m", "cm_cli", *args]
            cwd = cm.parent.parent
            # Manager 4.7's pip build never waits for a missing CNR cache.
            # Let the first registry install populate it instead of silently skipping.
            if (len(args) >= 2 and args[0] == "install" and "://" not in args[1]
                    and not args[1].startswith("git@")
                    and not any((root / "user" / "__manager" / "cache").glob("*_nodes.json"))):
                cmd.extend(["--mode", "remote"])
        else:
            cmd = [py, str(script), *args]
            cwd = cm.parent
            if script != cm:
                env["CM_FAST_MANAGER_DIR"] = str(cm.parent)
        self._apply_git_proxy_env(env)
        self._apply_git_exec_env(env)
        return cmd, env, str(cwd)

    def is_available(self) -> bool:
        """ComfyUI-Manager 与 ComfyUI 内置 python 是否就绪。"""
        cm = self._cm_cli_path()
        py = self._python_exec()
        return bool(cm) and bool(py) and Path(py).exists()

    # ---- 逐插件枚举（per-plugin 粒度管理的基础）----
    def list_installed(self, *, include_git_info=True, cancel_event=None) -> list[dict[str, Any]]:
        """枚举 custom_nodes 下已装插件（直接文件系统探测，不依赖 server/registry）。

        返回 [{name, dir_name, kind, enabled, version, remote_url, local_date}], 按名称排序。

        字段说明：
        - name:      展示用的纯插件名（已刻掉 .disabled 后缀）。
        - dir_name:  custom_nodes 下的真实目录名（禁用插件带 .disabled 后缀）。
                     git/cm-cli 等磁盘操作一律用这个，不用 name。
        - enabled:   是否启用。ComfyUI-Manager 用给目录加 .disabled 后缀的方式禁用，
                     这里据此判断（entry.name.endswith('.disabled')）。
        - kind:      插件来源类型，三态（与 ComfyUI-Manager 对齐）：
                       "git"  = 有 .git 目录（git clone 装的，可 git pull 更新）
                       "cnr"  = 无 .git 但有 pyproject.toml（CNR registry 发布版，如 Manager 装的）
                       "local"= 都没有（纯本地脚本，无法更新）
                     （历史 is_git 字段保留 = (kind == "git")，向后兼容）
        - version:   优先 pyproject.toml 的 version（如 "1.1.10"，人读友好）；
                     无 pyproject 时回退 git commit 短哈希；都没有为空串。
        - remote_url: git origin URL 或 pyproject 的 Repository URL；都没有为空串。
        - local_date: git 插件的 HEAD commit 日期(YYYY-MM-DD)；非 git 为空串。
                       （CNR 插件的版本走 version 字段，不靠日期。）

        供 UI 逐个勾选更新 / 卸载 / 启用禁用 用。
        """
        cn_dir = PATHS.plugins_dir(self._comfyui_dir())
        if not cn_dir.exists():
            return []
        # ---- 第一遍：纯文件系统探测（便宜，同步）----
        # 先把每个插件的基本信息收齐（name/dir_name/kind/enabled + pyproject 的 version/remote_url），
        # 记下哪些是 git 仓库需要第二遍跑 git 命令。结果按 dir_name 字典序（sorted iterdir 保证）。
        results: list[dict[str, Any]] = []
        pending_git: list[tuple[int, Path]] = []  # (results 下标, 插件目录) 第二遍并行处理

        # 扫描来源 = 顶层目录 + .disabled/ 子目录（B4：Manager 网页端禁用会把目录
        # 移进 custom_nodes/.disabled/<id>@<ver>，旧实现跳过 '.' 开头目录导致这些
        # 插件从启动器列表彻底消失、无法恢复）。dir_name 始终用「所在层的真实目录名」
        # （.disabled/ 条目含 @ver 尾巴），磁盘操作（uninstall/enable 兜底）据此定位。
        def _scan(scan_dir: Path, in_disabled_dir: bool):
            for entry in sorted(scan_dir.iterdir()):
                _check_cancelled(cancel_event)
                if not entry.is_dir():
                    continue
                dir_name = entry.name
                if dir_name.startswith("__") or dir_name.startswith("."):
                    continue
                # ComfyUI-Manager 禁用插件 = 给目录加 .disabled 后缀（顶层），
                # 或移进 .disabled/ 子目录（子目录内一律视为禁用）
                enabled = (not dir_name.endswith(".disabled")) and not in_disabled_dir
                if in_disabled_dir:
                    # Manager 命名 <node_id>@<ver_underscored>；展示名刻掉 @ 尾巴
                    name = dir_name.split("@", 1)[0] if "@" in dir_name else dir_name
                else:
                    name = dir_name[:-len(".disabled")] if not enabled else dir_name

                has_git = (entry / ".git").exists()
                py = self._read_pyproject(entry)
                # 三态分类：.git 优先 git；否则有 pyproject 是 cnr；都没有 local
                if has_git:
                    kind = "git"
                elif py:
                    kind = "cnr"
                else:
                    kind = "local"

                rec: dict[str, Any] = {
                    "name": name,
                    "dir_name": dir_name,
                    "kind": kind,
                    "is_git": kind == "git",  # 向后兼容（outdated_plugins 等仍用它判断能否 git 操作）
                    "enabled": enabled,
                    "in_disabled_dir": in_disabled_dir,
                    "version": "",
                    "remote_url": "",
                    "local_date": "",
                }
                # version/remote_url：优先 pyproject（CNR 和多数 git 插件都有），git 命令仅补缺失项
                if py:
                    rec["version"] = py.get("version", "")
                    rec["remote_url"] = py.get("repository", "")
                results.append(rec)
                if has_git:
                    pending_git.append((len(results) - 1, entry))

        _scan(cn_dir, in_disabled_dir=False)
        dd = cn_dir / ".disabled"
        if dd.is_dir():
            _scan(dd, in_disabled_dir=True)

        # ---- 第二遍：git 信息并行回填（贵：每个仓库最多 3 条 git 命令）----
        # 串行时 N 个仓库 ≈ N×3×0.5s；并行（4 worker）可压到约 1/4。失败回退串行，保契约不破。
        if include_git_info:
            self._fill_git_info(results, pending_git)
        return results

    def snapshot_versions(self, names=None):
        """更新前读磁盘版本，只为目标 Git 插件读取 HEAD，不依赖列表 TTL。"""
        root = PATHS.plugins_dir(self._comfyui_dir())
        targets = set(names) if names is not None else None
        rows = [p for p in self.list_installed(include_git_info=False)
                if (p["enabled"] if targets is None else p["dir_name"] in targets)]

        def read(row):
            name = row["dir_name"]
            folder = root / ".disabled" / name if row["in_disabled_dir"] else root / name
            head = self._git_short(folder) if row["is_git"] else ""
            return name, (row["version"] or head, head)

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            return dict(pool.map(read, rows))

    def _fill_git_info(
        self, results: list[dict[str, Any]], pending_git: list[tuple[int, Path]]
    ) -> None:
        """对 pending_git 里的每个 git 仓库并行跑 rev-parse/remote/log，回填到 results。

        P1-3 meta-review：加 5 分钟 per-plugin_dir TTL 缓存。命中缓存的直接回填，
        只对新增/过期的项跑 git 命令，避免「点一下更新全部」触发 250+ git 子进程的
        问题（过去每次进入页面或刷新一次就 250 个，10 秒就是好几千）。

        线程池并行（max_workers=4，与 core/version_service 同款）。任一仓库的 git 调用
        失败只影响该仓库（_git_out 返回空串，不抛）。线程池整体异常则回退串行保底。
        线程安全：每个 task 只写 results 自己的下标，无共享写。
        """
        if not pending_git:
            return

        now_ts = time.monotonic()
        cache = self._git_info_cache
        ttl = self._git_info_ttl
        cache_hit: list[tuple[int, Path, dict[str, Any]]] = []  # idx, d, info
        cache_miss: list[tuple[int, Path]] = []
        for idx, d in pending_git:
            key = str(d)
            entry = cache.get(key)
            if entry and (now_ts - entry.get("ts", 0.0)) < ttl:
                cache_hit.append((idx, d, entry))
            else:
                cache_miss.append((idx, d))

        # --- 命中缓存：直接回填 ---
        for idx, d, entry in cache_hit:
            rec = results[idx]
            rec["git_revision"] = entry.get("version", "") or ""
            if not rec["version"]:
                rec["version"] = entry.get("version", "") or ""
            if not rec["remote_url"]:
                rec["remote_url"] = entry.get("remote_url", "") or ""
            rec["local_date"] = entry.get("local_date", "") or ""

        # --- 未命中：并行跑 git 命令，回填并写缓存 ---
        if not cache_miss:
            return

        def _one(item: tuple[int, Path]) -> tuple[int, Path, str, str, str]:
            idx, d = item
            return idx, d, self._git_short(d), self._git_remote(d), self._git_date(d)

        just_computed: list[tuple[int, Path, str, str, str]] = []
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                for idx, d, ver, rem, date in ex.map(_one, cache_miss):
                    just_computed.append((idx, d, ver, rem, date))
        except Exception:
            # 并行调度整体失败（极罕见）→ 回退串行，保证返回结构完整
            for idx, d in cache_miss:
                just_computed.append((idx, d, self._git_short(d), self._git_remote(d),
                                       self._git_date(d)))

        now_write = time.monotonic()
        for idx, d, ver, rem, date in just_computed:
            rec = results[idx]
            rec["git_revision"] = ver
            if not rec["version"]:
                rec["version"] = ver
            if not rec["remote_url"]:
                rec["remote_url"] = rem
            rec["local_date"] = date
            # 写入 TTL 缓存
            try:
                cache[str(d)] = {
                    "ts": now_write,
                    "version": ver,
                    "remote_url": rem,
                    "local_date": date,
                }
            except Exception:
                pass

    def _read_pyproject(self, plugin_dir: Path) -> dict[str, str]:
        """读插件根目录的 pyproject.toml，取 version 和 project.urls.Repository。

        CNR 插件和多数现代 git 插件都有 pyproject.toml，是版本信息最可靠的来源
        （比 git commit 哈希更直观）。失败/不存在返回空 dict，不抛。
        用 tomllib（3.11+）解析，失败回退正则（兼容嵌入式 python 或格式异常）。
        """
        pp = plugin_dir / "pyproject.toml"
        if not pp.exists():
            return {}
        try:
            raw = pp.read_text(encoding="utf-8")
        except Exception:
            return {}
        # 优先 tomllib（标准库，3.11+）
        try:
            import tomllib
            data = tomllib.loads(raw)
            proj = data.get("project", {}) or {}
            result = {"version": str(proj.get("version", "") or "")}
            urls = proj.get("urls", {}) or {}
            result["repository"] = str(urls.get("Repository", "") or urls.get("Homepage", "") or "")
            return result
        except Exception:
            pass
        # 回退：正则取 version 和 Repository（行内 key = "value"）
        import re
        ver = ""
        repo = ""
        m = re.search(r'^\s*version\s*=\s*"([^"]*)"', raw, re.MULTILINE)
        if m:
            ver = m.group(1)
        m = re.search(r'Repository\s*=\s*"([^"]*)"', raw)
        if m:
            repo = m.group(1)
        out = {}
        if ver:
            out["version"] = ver
        if repo:
            out["repository"] = repo
        return out


    def _git_exec(self) -> str:
        return getattr(self.app, "git_path", None) or "git"

    def _git_short(self, plugin_dir: Path) -> str:
        return self._git_out(["rev-parse", "--short", "HEAD"], plugin_dir)

    def _git_remote(self, plugin_dir: Path) -> str:
        return self._git_out(["remote", "get-url", "origin"], plugin_dir)

    def _git_date(self, plugin_dir: Path) -> str:
        """HEAD commit 的提交日期，紧凑 YYYY-MM-DD（git log -1 --format=%cs）。

        本地操作无网络开销；供 UI 版本列展示「本地日期」用。
        """
        return self._git_out(["log", "-1", "--format=%cs"], plugin_dir)

    def _git_env(self) -> dict:
        """git 子进程的 env：透传启动器自己的 git 代理配置（GIT_CONFIG_GLOBAL）。

        关键（review H3）：代理原先只透给 cm-cli 子进程（_run_cmcli_script），
        启动器自己跑的 git（_git_out / _git_run：rev-parse、**ls-remote**、log）
        没带 env → 配置了 gh-proxy 的用户，「检查更新」的 ls-remote 直连 github
        失败 → _git_out 返回空串 → 判定「取不到远端 = 不落后」→ 误报
        「所有插件均为最新」。同一时刻「更新全部」走 cm-cli（有代理）却能成功。
        """
        env = os.environ.copy()
        try:
            self._apply_git_proxy_env(env)
        except Exception:
            pass
        return env

    def _git_out(self, args: list[str], cwd: Path, *, cancel_event=None) -> str:
        """跑一条 git 命令，成功返回 strip 后的 stdout，否则空串。"""
        try:
            check_options = {"cancel_event": cancel_event} if cancel_event is not None else {}
            r = run_hidden([self._git_exec(), *args], cwd=str(cwd),
                           capture_output=True, text=True, timeout=15,
                           env=self._git_env(), **check_options)
            if r.returncode == 0:
                return (r.stdout or "").strip()
        except concurrent.futures.CancelledError:
            raise
        except Exception:
            pass
        return ""

    def _git_run(self, args: list[str], cwd: Path, timeout: int = 120) -> dict[str, Any]:
        """跑一条 git 命令，返回 {rc, stdout, stderr}（保留退出码，供强制更新判断）。"""
        try:
            r = run_hidden([self._git_exec(), *args], cwd=str(cwd),
                           capture_output=True, text=True, timeout=timeout,
                           env=self._git_env())
            return {"rc": r.returncode, "stdout": r.stdout or "", "stderr": r.stderr or ""}
        except Exception as e:
            return {"rc": -1, "stdout": "", "stderr": str(e)}

    def _cnr_registry_map(self) -> dict[str, str]:
        """读 ComfyUI-Manager 的 CNR registry 缓存，建 {repo_url: latest_version} 映射。

        缓存文件：<comfyui>/user/__manager/cache/<hash>_nodes.json（hash 不固定，glob 找）。
        Manager 用它判断 CNR 插件是否有新版（本地 pyproject version < registry latest_version）。
        缓存不存在/解析失败返回空 dict，不抛（CNR 插件查不出更新，优雅降级）。

        匹配方式与 Manager 一致：用 repository URL 反查（本地 pyproject.Repository ↔ registry.repository）。
        """
        try:
            cache_dir = self._comfyui_dir() / "user" / "__manager" / "cache"
            if not cache_dir.exists():
                return {}
            # nodes.json 文件名带 hash，glob 找最新的
            candidates = sorted(cache_dir.glob("*_nodes.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not candidates:
                return {}
            import json
            data = json.loads(candidates[0].read_text(encoding="utf-8"))
            nodes = data.get("nodes", []) if isinstance(data, dict) else []
            mapping = {}
            for n in nodes:
                if not isinstance(n, dict):
                    continue
                repo = n.get("repository") or ""
                lv = n.get("latest_version")
                ver = ""
                if isinstance(lv, dict):
                    ver = str(lv.get("version", "") or "")
                if repo and ver:
                    mapping[repo.rstrip("/")] = ver
            return mapping
        except Exception:
            return {}

    # ---- 插件搜索（CNR registry 缓存 + legacy custom-node-list 刷新）----
    def list_registry_plugins(self) -> list[dict]:
        """读 CM 的 CNR registry 缓存（*_nodes.json），返回完整插件列表供搜索。

        P2-2 meta-review：加单条文件 mtime 缓存。同一文件（相同 path + mtime_ns）不重复解析，
        避免搜索（打字 N 次 / 搜索框每敲一个键）都重新读 2MB JSON。
        缓存不存在/解析失败返回 []（搜索降级到刷新的 custom-node-list 或空）。
        """
        try:
            cache_dir = self._comfyui_dir() / "user" / "__manager" / "cache"
            if not cache_dir.exists():
                return []
            candidates = sorted(cache_dir.glob("*_nodes.json"),
                                key=lambda p: p.stat().st_mtime, reverse=True)
            if not candidates:
                return []
            first_path = candidates[0]
            try:
                mtime_ns = first_path.stat().st_mtime_ns
            except Exception:
                mtime_ns = None
            # 命中缓存：文件没变（path + mtime_ns 均同）直接返回上次解析结果
            cached_path, cached_mtime, cached_result = self._reg_cache
            if (cached_path == str(first_path) and cached_mtime == mtime_ns
                    and cached_result is not None):
                return list(cached_result)
            import json
            data = json.loads(first_path.read_text(encoding="utf-8"))
            nodes = data.get("nodes", []) if isinstance(data, dict) else []
            result = []
            for n in nodes:
                if not isinstance(n, dict):
                    continue
                repo = (n.get("repository") or "").strip()
                if not repo:
                    continue
                # author 兜底：CNR 部分老数据 author 字段为空，但 repository 一定是
                # GitHub URL，从中抽 username（https://github.com/xxx/yyy → xxx）
                author = (n.get("author") or "").strip()
                if not author:
                    try:
                        parts = [seg for seg in repo.replace("\\", "/").split("/") if seg]
                        if len(parts) >= 2:
                            # http(s)://github.com/<username>/<repo>[/...]
                            # <username> 在 parts 倒数第二（域名后第一段）；git@github.com:xxx/yyy
                            # 也按 split("/") 拆，倒数第二是 xxx（域名那部分会包含 ":xxx"，
                            # 再用 rsplit 取最后一段）
                            second_last = parts[-2]
                            candidate = (second_last.rsplit(":", 1)[-1] if ":" in second_last
                                         else second_last)
                            # 排除以 .git 结尾（一般不会在这层）和明显的域名
                            if candidate and not candidate.endswith(".git") \
                                    and "." not in candidate:
                                author = candidate
                    except Exception:
                        pass
                latest = n.get("latest_version")
                version = latest.get("version") if isinstance(latest, dict) else latest
                result.append({
                    "id": n.get("id") or "",
                    "latest_version": str(version or "").strip(),
                    "name": n.get("name") or repo.rstrip("/").split("/")[-1],
                    "description": n.get("description") or "",
                    "author": author,
                    "repository": repo,
                    "category": n.get("category") or "",
                    "tags": n.get("tags") or [],
                    "downloads": n.get("downloads") or 0,
                    "stars": n.get("github_stars") or 0,
                    "source": "cnr",
                })
            self._reg_cache = (str(first_path), mtime_ns, list(result))
            return result
        except Exception:
            return []

    @staticmethod
    def _normalize_repo(url: str) -> str:
        """归一化 git url 用于去重：去空白/去 .git 后缀/去尾部 //小写。"""
        u = (url or "").strip().lower()
        if u.endswith(".git"):
            u = u[:-4]
        return u.rstrip("/")

    def _plugin_cache_path(self) -> Path:
        """启动器自己的插件索引缓存：launcher/plugins/cache/custom-node-list.json（不入 git）。"""
        return Path("launcher/plugins/cache/custom-node-list.json")

    def _load_refreshed_custom_list(self) -> list[dict]:
        """首次使用便携版时可直接搜索 Manager 随包附带的 Git 插件列表。"""
        try:
            p = self._plugin_cache_path()
            bundled = not p.is_file()
            if bundled:
                cm = self._cm_cli_path()
                if not self._module_cli(cm):
                    return []
                p = cm.parent.parent / "comfyui_manager" / "custom-node-list.json"
                if not p.is_file():
                    return []
            import json
            data = json.loads(p.read_text(encoding="utf-8"))
            items = data.get("custom_nodes", []) if isinstance(data, dict) else []
            result = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                # A bundled reference can be a documentation link, not a repository.
                if bundled:
                    files = it.get("files")
                    if (it.get("install_type") != "git-clone" or not isinstance(files, list)
                            or len(files) != 1 or not str(files[0]).startswith("https://")):
                        continue
                    ref = files[0]
                else:
                    ref = it.get("reference") or it.get("reference_git") or ""
                if isinstance(ref, list):
                    ref = ref[0] if ref else ""
                ref = str(ref).strip()
                if not ref:
                    continue
                title = it.get("title") or it.get("name") or ref.rstrip("/").split("/")[-1]
                # author 兜底：custom-node-list 老数据很多 author 为空但 reference 一定是
                # GitHub URL，从中抽 username（http(s)://github.com/xxx/yyy → xxx；
                # git@github.com:xxx/yyy.git → xxx）
                author = (it.get("author") or "").strip()
                if not author:
                    try:
                        parts = [seg for seg in ref.replace("\\", "/").split("/") if seg]
                        if len(parts) >= 2:
                            second_last = parts[-2]
                            candidate = (second_last.rsplit(":", 1)[-1] if ":" in second_last
                                         else second_last)
                            if candidate and not candidate.endswith(".git") \
                                    and "." not in candidate:
                                author = candidate
                    except Exception:
                        pass
                result.append({
                    "id": "",  # legacy 列表没有 CNR id
                    "name": title,
                    "description": it.get("description") or "",
                    "author": author,
                    "repository": ref,
                    "category": it.get("category") or "",
                    "tags": [],
                    "downloads": 0,
                    "stars": 0,
                    "source": "legacy",
                })
            return result
        except Exception:
            return []

    def search_plugins(self, keyword: str, limit: int = 60) -> list[dict]:
        """搜索可安装插件（合并 CNR 缓存 + 刷新的 legacy 列表，按 repository 去重）。

        空关键字 → 按 downloads/stars 排序的热门列表。
        有关键字 → 大小写不敏感匹配 name/id/author/tags/description，按命中率打分排序。
        返回统一结构（每项含 name/description/author/repository/id/source）。
        """
        # 合并：CNR 主源优先，legacy 补充
        merged = {}
        for p in self.list_registry_plugins():
            key = self._normalize_repo(p["repository"])
            if key and key not in merged:
                merged[key] = p
        for p in self._load_refreshed_custom_list():
            key = self._normalize_repo(p["repository"])
            if key and key not in merged:
                merged[key] = p
        plugins = list(merged.values())

        kw = (keyword or "").strip().lower()
        if not kw:
            # B9 CR：原 deep-review P2-1 明确「同分按 downloads+stars 大的在前」，上次改成了
            # name 升序，和 review 建议相悖。改回：
            # 主序：-(downloads+stars)（热门在前）
            # 二级 tie-break：仍然 name/repo 升序，保证确定性（完全同分不乱跳）
            plugins.sort(key=lambda p: (
                -(p.get("downloads", 0) + p.get("stars", 0)),
                (p.get("name") or "").lower(),
                self._normalize_repo(p.get("repository", "")),
            ))
            return plugins[:limit]

        def _score(p):
            name = (p.get("name") or "").lower()
            pid = (p.get("id") or "").lower()
            author = (p.get("author") or "").lower()
            tags = " ".join(p.get("tags") or []).lower()
            desc = (p.get("description") or "").lower()
            s = 0
            if kw == name:
                s += 500
            elif name.startswith(kw):
                s += 200
            elif kw in name:
                s += 100
            if kw in pid:
                s += 150
            if kw in author:
                s += 40
            if kw in tags:
                s += 30
            if kw in desc:
                s += 10
            return s

        scored = [(p, _score(p)) for p in plugins]
        scored = [(p, s) for p, s in scored if s > 0]
        # B9 CR：和空关键字模式对齐 —— score 降序 → downloads+stars 降序 → name/repo 升序。
        # 同 score 时热门插件优先，和 deep-review P2-1 的验证 checklist 一致。
        scored.sort(key=lambda x: (
            -x[1],
            -(x[0].get("downloads", 0) + x[0].get("stars", 0)),
            (x[0].get("name") or "").lower(),
            self._normalize_repo(x[0].get("repository", "")),
        ))
        return [p for p, _ in scored[:limit]]

    def refresh_registry_index(self) -> dict:
        """远程拉 ComfyUI-Manager 的 custom-node-list.json，存启动器缓存。

        URL 套 config.proxy_settings 的 gh-proxy（国内访问）。返回 {ok, error, count}。
        失败（网络/解析）不抛，返回 ok=False + error（UI 给友好提示）。
        """
        import urllib.request
        from utils import net as NET
        base = "https://raw.githubusercontent.com/ltdrdata/ComfyUI-Manager/main/custom-node-list.json"
        try:
            proxy_settings = (getattr(self.app, "config", None) or {}).get("proxy_settings", {})
            url = NET.apply_git_proxy_to_url(base, proxy_settings)
            cache_path = self._plugin_cache_path()
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": "ComfyUI-Launcher"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            text = data.decode("utf-8-sig", errors="replace")
            import json
            parsed = json.loads(text)  # 校验是合法 JSON
            count = len(parsed.get("custom_nodes", []) if isinstance(parsed, dict) else [])
            cache_path.write_text(text, encoding="utf-8")
            return {"ok": True, "error": None, "count": count}
        except Exception as e:
            return {"ok": False, "error": str(e), "count": 0}

    def outdated_plugins(self, names: list[str], on_progress=None,
                         unreachable: list | None = None, *, cancel_event=None) -> list[str]:
        """返回 names 中「有可用更新」的子集，支持 git 和 CNR 两类插件。

        - git 插件：本地 HEAD != origin HEAD（git ls-remote 比对）。dirty 树/无网则不当落后。
        - CNR 插件：本地 pyproject version < registry latest_version（语义版本比较）。
          registry 缓存读不到则跳过（无法判断，不当落后）。
        local 插件：无更新源，跳过。

        正常更新后仍落后 = 该插件没被更新成功（如 dirty 树被 cm-cli 拒），
        也可作为「更新选中」后的失败检测。

        并发：git 检测每插件一次 `ls-remote` 网络往返（实测 ~1.5s），串行 60 个
        插件要 ~50s。改为线程池并发（_OUTDATED_MAX_WORKERS，默认 8，IO 等待型
        翻倍不增加 CPU 压力），31 个 git 插件实测 50s → ~7s。CNR/local 检测是
        纯本地文件读，留在主线程顺带做。on_progress 语义不变（完成计数）。

        on_progress(current, total, name)：每查完一个插件调一次，供 UI 显示
        逐插件进度（如「正在查询第 3/60 个...」）。None 则不回调。

        unreachable（可选 list）：跑完后把「git 仓库存在但连不上远端」的 dir_name
        追加进去。取不到远端时不能静默当「没有更新」——代理/网络故障会让用户误以为
        所有插件都最新（review H3 的可观测性补齐）。
        """
        _check_cancelled(cancel_event)
        check_options = {"cancel_event": cancel_event} if cancel_event is not None else {}
        cn_dir = PATHS.plugins_dir(self._comfyui_dir())
        total = len(names)
        # CNR 检测依赖 registry 缓存，按需加载一次（git 检测不需要）
        cnr_map = None  # 懒加载

        # 第一遍（纯文件系统，便宜）：把 names 分成 git（要联网，并发查）和
        # 非 git（本地读，主线程查）。顺序照旧以保持 result 的稳定顺序。
        # 用 _resolve_plugin_dir 解析真实路径：.disabled/ 下的插件裸目录名拼
        # cn_dir/name 会指向不存在的路径，静默被判成「local 无更新源」
        # （review L4 / H2 同源问题）。
        git_names: list[str] = []
        cnr_names: list[str] = []
        dir_cache: dict[str, Path] = {}
        for name in names:
            _check_cancelled(cancel_event)
            d = self._resolve_plugin_dir(name)
            if d is None:
                continue  # 目录已被外部删掉/改名：不属于「无更新」，直接跳过
            dir_cache[name] = d
            if (d / ".git").exists():
                git_names.append(name)
            else:
                cnr_names.append(name)

        done = 0

        def _tick(name: str):
            """完成一个插件的检测后推进进度（UI 只读完成数，异常吞掉）。"""
            nonlocal done
            done += 1
            if on_progress:
                try:
                    on_progress(done, total, name)
                except Exception:
                    pass

        # --- git 插件：并发跑 rev-parse + ls-remote ---
        def _check_git(name: str) -> tuple[str | None, bool]:
            """返回 (落后的 name 或 None, 是否连不上远端)。

            连不上远端时**不能**当成「不落后」：代理/网络故障会让用户以为所有插件
            都最新（review H3）。这里如实回报 unreachable，交给调用方提示。
            """
            _check_cancelled(cancel_event)
            d = dir_cache.get(name) or (cn_dir / name)
            local = self._git_out(["rev-parse", "HEAD"], d, **check_options)
            _check_cancelled(cancel_event)
            remote = self._git_remote_head(d, **check_options)
            if not remote:
                # 取不到远端：git 仓库存在但网络/代理/无 origin 都落这里
                return (None, True)
            if local and remote != local:
                return (name, False)
            return (None, False)

        git_outdated: dict[str, bool] = {}
        unreachable_hits: list[str] = []
        if git_names:
            try:
                with concurrent.futures.ThreadPoolExecutor(
                        max_workers=_OUTDATED_MAX_WORKERS) as ex:
                    futs = {ex.submit(_check_git, n): n for n in git_names}
                    for fut in concurrent.futures.as_completed(futs):
                        if cancel_event is not None and cancel_event.is_set():
                            for pending in futs:
                                pending.cancel()
                            raise concurrent.futures.CancelledError
                        n = futs[fut]
                        try:
                            hit, un = fut.result()
                        except Exception:
                            hit, un = (None, False)  # 单个插件异常不影响整体
                        if hit:
                            git_outdated[n] = True
                        if un:
                            unreachable_hits.append(n)
                        _tick(n)
            except concurrent.futures.CancelledError:
                raise
            except Exception:
                # 并发调度整体失败（极罕见）→ 回退串行，保证结果完整
                for n in git_names:
                    _check_cancelled(cancel_event)
                    try:
                        hit, un = self._check_git(n)
                        if hit:
                            git_outdated[n] = True
                        if un:
                            unreachable_hits.append(n)
                    except concurrent.futures.CancelledError:
                        raise
                    except Exception:
                        pass
                    _tick(n)
        if unreachable is not None and unreachable_hits:
            unreachable.extend(unreachable_hits)

        # --- CNR / local 插件：纯本地判定，主线程顺带做 ---
        for name in cnr_names:
            _check_cancelled(cancel_event)
            hit = False
            d = dir_cache.get(name) or (cn_dir / name)
            py = self._read_pyproject(d)
            if py and py.get("version"):
                if cnr_map is None:
                    cnr_map = self._cnr_registry_map()
                if cnr_map:
                    repo_url = (py.get("repository") or "").rstrip("/")
                    latest = cnr_map.get(repo_url)
                    if latest and _parse_version(latest) > _parse_version(py["version"]):
                        # issue #107：重装后版本仍不动的插件不再重复标记
                        # （见 _cnr_nomove 注释）。版本或 registry latest 任一
                        # 变化（真升级 / 出了更高版）即自动解除。
                        if self._cnr_nomove.get(str(d)) != (py["version"], latest):
                            hit = True
            if hit:
                git_outdated[name] = True
            _tick(name)

        # 按 names 原顺序返回（并发完成顺序不固定，这里重排保证 UI 展示稳定）
        _check_cancelled(cancel_event)
        return [n for n in names if git_outdated.get(n)]

    def _git_remote_head(self, plugin_dir: Path, **check_options) -> str:
        """git ls-remote origin HEAD → 远端 HEAD sha（取不到返回空串）。"""
        out = self._git_out(["ls-remote", "origin", "HEAD"], plugin_dir, **check_options)
        parts = out.split()
        return parts[0] if parts else ""

    def remote_dates(self, names: list[str], include_all_git: bool = False, *,
                     cancel_event=None) -> dict[str, str]:
        """取这些插件远端 HEAD 的 commit 日期，{dir_name: "YYYY-MM-DD"}。

        用 git log -1 --format=%cs origin/HEAD —— 依赖本地已 fetch 过 origin/HEAD ref
        （ComfyUI 插件通常都有）。取不到（未 fetch / 无网）的插件不进结果 dict，
        delegate 对缺失项不画远端日期列。默认只查 names 里传入的那些（控制 IO 成本）。

        include_all_git=True（UI「检查更新」默认走这条）：额外把**所有**已装 git 插件
        的远端日期也带上，让列表的「远端日期」列对整表可见，而不是只有落后插件才有值
        ——用户反馈「更新完之后整列全是 —，看不出各插件远端停在哪天」。git log 读的是
        本地已有的 origin/HEAD ref，**不联网**，62 个插件约 2-3s（实测），只在点
        「检查更新」时跑一次。CNR 插件没有远端 commit，仍只在 names 里（即 outdated
        的那些）才给 registry 最新版本号。
        """
        _check_cancelled(cancel_event)
        check_options = {"cancel_event": cancel_event} if cancel_event is not None else {}
        cn_dir = PATHS.plugins_dir(self._comfyui_dir())
        result: dict[str, str] = {}
        cnr_map = None
        if include_all_git:
            # 保持 names 在前的顺序：已有结果优先（CNR 的版本号不会被后面覆盖）。
            installed = (self.list_installed(include_git_info=False, **check_options)
                         if check_options else self.list_installed())
            extra = [str(p.get("dir_name") or "") for p in installed
                     if p.get("kind") == "git"]
            seen = set(names)
            names = list(names) + [n for n in extra if n and n not in seen]
        for name in names:
            _check_cancelled(cancel_event)
            d = self._resolve_plugin_dir(name)
            if d is None:
                continue  # 目录已不存在
            if (d / ".git").exists():
                # git 插件：远端 commit 日期
                date = self._git_out(["log", "-1", "--format=%cs", "origin/HEAD"], d, **check_options)
                if date:
                    result[name] = date
                continue
            # CNR 插件：远端 = registry 最新版本号（如 "1.2.0"）
            py = self._read_pyproject(d)
            if not py.get("repository"):
                continue
            if cnr_map is None:
                cnr_map = self._cnr_registry_map()
            latest = cnr_map.get((py["repository"]).rstrip("/"))
            if latest:
                result[name] = latest
        return result

    def check_updates(self, on_progress=None, unreachable: list | None = None, *,
                      cancel_event=None) -> list[str]:
        """检查全部已装插件是否有更新（批量 git ls-remote 比对）。

        复用 outdated_plugins：把 list_installed() 的 dir_name 全传过去，
        返回落后于 origin 的 dir_name 子集。供 UI「检查更新」按钮和
        CLI `plugins check-updates` 共用，避免两处重复拼 names。
        ls-remote 取不到（无网/代理故障）的插件不当成落后，离线友好，但会填进
        unreachable（可选 list）供 UI 提示「N 个未能检查」，避免用户误以为全最新。

        on_progress(current, total, name)：透传给 outdated_plugins，供 UI 逐插件进度。
        """
        _check_cancelled(cancel_event)
        check_options = {"cancel_event": cancel_event} if cancel_event is not None else {}
        installed = (self.list_installed(include_git_info=False, **check_options)
                     if check_options else self.list_installed())
        names = [p["dir_name"] for p in installed]
        return self.outdated_plugins(names, on_progress=on_progress,
                                     unreachable=unreachable, **check_options)

    # ---- cm_fast 包装器物化 ----
    def _cm_fast_source(self) -> Optional[Path]:
        """定位随启动器分发的 cm_fast.py 源文件。

        打包态：Nuitka --include-data-file 放在 exe 旁（dev tester / dist 目录
        里是真文件）；开发态：services/_runner_scripts/ 下。都没有 → None。
        注意 EVB 封包单 exe 场景下 exe 旁的 cm_fast.py 在 EVB 虚拟文件系统里，
        只有本进程读得到（环境 python 看不到）——所以调用方必须先物化再执行。
        """
        try:
            cands = [
                Path(sys.executable).resolve().parent / "cm_fast.py",
                Path(__file__).resolve().parent / "_runner_scripts" / "cm_fast.py",
            ]
            for c in cands:
                if c.is_file():
                    return c
        except Exception:
            logger.exception("cm_fast: 源文件定位失败")
        return None

    def _materialize_cm_fast(self) -> Optional[Path]:
        """把 cm_fast.py 物化到真实磁盘（环境 python 可执行）并返回路径。

        写入 launcher/plugins/cm_fast.py，内容 hash 相同则跳过重写；
        目录只读/权限异常时退 %TEMP%；再失败返回 None（调用方用原生 cm-cli）。
        """
        import hashlib
        import tempfile

        src = self._cm_fast_source()
        if src is None:
            return None
        try:
            content = src.read_bytes()
        except Exception:
            logger.exception("cm_fast: 读源文件失败 %s", src)
            return None
        digest = hashlib.sha256(content).hexdigest()

        def _same(p: Path) -> bool:
            try:
                return hashlib.sha256(p.read_bytes()).hexdigest() == digest
            except Exception:
                return False

        targets = [
            # dev=仓库根（config.json 所在 launcher/），Nuitka 打包=dist 根（exe 旁
            # launcher/），都取 __file__ 上两级优先——stable_project_root 在无
            # ComfyUI/main.py marker 时会退到 exe 目录（dev 的系统 python 目录）
            Path(__file__).resolve().parent.parent / "launcher" / "plugins" / "cm_fast.py",
            PATHS.stable_project_root() / "launcher" / "plugins" / "cm_fast.py",
            Path(tempfile.gettempdir()) / "cm_fast.py",
        ]
        for t in targets:
            try:
                t.parent.mkdir(parents=True, exist_ok=True)
                if t.exists() and _same(t):
                    return t
                t.write_bytes(content)
                if _same(t):
                    return t
            except Exception:
                logger.warning("cm_fast: 物化到 %s 失败", t, exc_info=True)
                continue
        return None

    # ---- git proxy gitconfig 物化（透给 cm-cli 子进程）----
    # 把 config.proxy_settings.git_proxy_mode 转成一份 gitconfig（用 url.*.insteadOf
    # 规则改写 github/gitlab URL 到镜像站），通过 GIT_CONFIG_GLOBAL env 透给 cm-cli。
    # 只影响 cm-cli 子进程里的 git 调用（env 透传），不污染用户 ~/.gitconfig。
    # proxy_mode == none 或未知 -> 返回 None（不设 env，走用户默认 git 配置）。
    _GIT_PROXY_FILENAME = "gitconfig.proxy"
    _GIT_PROXY_ORIG_PREFIXES = (
        "https://github.com/",
        "https://gitlab.com/",
    )

    def _git_proxy_config_path(self):
        """物化 git proxy gitconfig 并返回路径。返回 None 表示不启用。"""
        try:
            ps = (getattr(self.app, "config", None) or {}).get("proxy_settings") or {}
            mode = str(ps.get("git_proxy_mode") or "none").strip()
            if mode == "none":
                return None
            if mode == "gh-proxy":
                prefix = "https://gh-proxy.com/"
            elif mode == "custom":
                url = str(ps.get("git_proxy_url") or "").strip().rstrip("/") + "/"
                if not url or url == "/":
                    return None
                prefix = url
            else:
                return None

            rules_lines = []
            for orig in self._GIT_PROXY_ORIG_PREFIXES:
                rules_lines.append('[url "' + prefix + orig + '"]')
                rules_lines.append("\tinsteadOf = " + orig)
            content = ("; launcher-managed git proxy (auto-generated, do not edit)\n" + "\n".join(rules_lines) + "\n")

            cfg_dir = PATHS.stable_project_root() / "launcher"
            cfg_path = cfg_dir / self._GIT_PROXY_FILENAME

            # 内容未变就跳过重写（hot path：每次 install 都调，proxy_settings 极少改）
            try:
                if cfg_path.is_file():
                    existing = cfg_path.read_text(encoding="utf-8", errors="ignore")
                    if existing == content:
                        return cfg_path
            except Exception:
                pass
            try:
                cfg_dir.mkdir(parents=True, exist_ok=True)
                cfg_path.write_text(content, encoding="utf-8")
                return cfg_path
            except Exception:
                logger.warning("git_proxy_config: 写 %s 失败", cfg_path, exc_info=True)
                return None
        except Exception:
            logger.warning("git_proxy_config: 物化失败", exc_info=True)
            return None

    def _apply_git_proxy_env(self, env):
        """把 _git_proxy_config_path 的结果写进 env（设 GIT_CONFIG_GLOBAL）。

        调用方只需在 env = os.environ.copy() + COMFYUI_PATH/CM_FAST_MANAGER_DIR
        之后调一次。proxy_mode == "none" 时 helper 返 None，env 保持原样（用户
        自己的 ~/.gitconfig / 系统 / 用户自设 HTTPS_PROXY 都不被覆盖）。
        """
        cfg = self._git_proxy_config_path()
        if cfg is not None:
            env["GIT_CONFIG_GLOBAL"] = str(cfg)

    def _apply_git_exec_env(self, env):
        """把启动器解析出来的 git 可执行文件告诉 cm-cli 子进程。

        issue #111 真根因：整合包自带 PortableGit（``app.git_path``），**不在系统
        PATH 里**。ComfyUI 子进程有注入（``core/launcher_cmd.py``），cm-cli 子进程
        原本没有 → cm-cli 里 ``import git``（GitPython）在**导入阶段**就
        ``ImportError: Bad git executable.`` → cm-cli 直接退出码 1，插件更新/安装
        全挂，启动器只报一句「cm-cli update 退出码 1」。

        与 ComfyUI 子进程用同一个 helper（``utils.net.apply_git_exec_env``），
        两边必须一致。
        """
        try:
            from utils.net import apply_git_exec_env
            apply_git_exec_env(env, self._git_exec())
        except Exception:
            logger.debug("cmcli: 注入 git 可执行文件失败", exc_info=True)

    # ---- 通用 cm-cli 执行器 ----
    def _run_cmcli(self, args: list[str], timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
        """跑一个 cm-cli 子命令（优先 cm_fast 包装器）。返回 {returncode, stdout, stderr, error}。"""
        py = self._python_exec()
        cm = self._cm_cli_path()
        if not py or not cm or not Path(py).exists():
            return {"returncode": -1, "stdout": "", "stderr": "",
                    "error": tr("plugin.comfyui_manager_missing_cm_cli_py")}
        if self._module_cli(cm):
            return self._run_cmcli_script(py, cm, cm, args, timeout=timeout)
        wrapper = self._materialize_cm_fast()
        if wrapper is not None:
            res = self._run_cmcli_script(py, cm, wrapper, args, timeout=timeout)
            if res.get("returncode") != _CM_FAST_EXIT_CACHE_MISSING:
                return res
            logger.info("cmcli: 包装器 exit 3（CNR 缓存缺失）→ 原生 cm-cli 兜底建缓存 args=%r", args)
        else:
            # B6：静默退原生 = 每次 ~5.5 分钟 registry 全量拉取，必须留痕可检索
            # （用户日志包里发生过 wrapper 缺失且无任何痕迹的事故）
            logger.warning("cm_fast: 包装器源缺失，退原生 cm-cli（慢，~5.5 分钟）args=%r", args)
        return self._run_cmcli_script(py, cm, cm, args, timeout=timeout)

    def _run_cmcli_script(self, py: str, cm: Path, script: Path,
                          args: list[str], timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
        """跑单个脚本（cm_fast 包装器或原生 cm-cli）。"""
        cmd, env, cwd = self._cmcli_invocation(py, cm, script, args)
        try:
            r = run_hidden(
                cmd,
                env=env,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            return {"returncode": r.returncode, "stdout": r.stdout or "",
                    "stderr": r.stderr or "", "error": None}
        except Exception as e:
            return {"returncode": -1, "stdout": "", "stderr": "", "error": str(e)}

    # ---- 进程树 kill（P1-1 meta-review）----
    # Windows 上 Popen.kill() = TerminateProcess，只杀直接子进程（cm-cli 的 python.exe），
    # 它拉起的 git.exe / pip.exe（另一个 python.exe）孙进程不会被清理。这里用 taskkill /PID <pid> /T /F
    # B3 CR：杀整棵进程树。非 Windows 分支原先 killpg 会杀启动器自己（Popen 没开 start_new_session），
    # 修：只杀目标 pid（SIGTERM → 超时 SIGKILL），不波及进程组；Windows 继续 taskkill /PID /T /F（带 /T 含孙进程）。
    @staticmethod
    def _tree_kill_pid(pid: int):
        try:
            if pid <= 0:
                return
            if sys.platform.startswith("win"):
                import subprocess as _sp
                si = _sp.STARTUPINFO()
                si.dwFlags |= _sp.STARTF_USESHOWWINDOW
                _sp.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True, timeout=8,
                    startupinfo=si, creationflags=_sp.CREATE_NO_WINDOW,
                )
            else:
                import os as _os
                import signal as _sig
                import time as _t
                # 先 SIGTERM 给 1.2s 优雅退出；还在跑就 SIGKILL 硬杀。
                try:
                    _os.kill(pid, _sig.SIGTERM)
                except (ProcessLookupError, PermissionError):
                    return
                deadline = _t.monotonic() + 1.2
                while _t.monotonic() < deadline:
                    try:
                        _os.kill(pid, 0)
                    except ProcessLookupError:
                        return
                    except PermissionError:
                        return
                    _t.sleep(0.08)
                try:
                    _os.kill(pid, _sig.SIGKILL)
                except Exception:
                    pass
        except Exception:
            pass

    def _run_cmcli_streaming(self, args: list[str], on_output=None,
                             cancel_event=None, timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
        """跑一个 cm-cli 子命令（优先 cm_fast 包装器），逐行流式回调输出。

        返回 {returncode, stdout, stderr, error}，与 _run_cmcli 同契约，但用
        Popen + stderr 合并到 stdout 单流逐行读，每行调 on_output(line)（实时
        反馈给 UI）。合并单流避免双流死锁。整体超时用读线程 + join(timeout)
        保证（cm-cli 卡死不输出时也能兜底 kill）。cancel_event（threading.Event）：
        若外部 set，读循环检测到后 tree-kill 整棵 cm-cli 进程并立即返回
        （error="用户取消"）。
        为了避免「readline 阻塞期间 cancel_event.set() 不生效」，上层应在 set_event
        之后立刻再次调用 _tree_kill_pid(proc.pid)（见 install_streaming 的
        cancel_wrapper），不等 readline 下一行返回。

        cm_fast 包装器与 cm-cli 参数/输出行完全一致；exit 3（install(CNR) 且
        registry 缓存缺失）时转原生 cm-cli 重跑一次。
        """
        py = self._python_exec()
        cm = self._cm_cli_path()
        if not py or not cm or not Path(py).exists():
            return {"returncode": -1, "stdout": "", "stderr": "",
                    "error": tr("plugin.comfyui_manager_missing_cm_cli_py")}
        if self._module_cli(cm):
            return self._run_script_streaming(py, cm, cm, args, on_output=on_output,
                                              cancel_event=cancel_event, timeout=timeout)
        wrapper = self._materialize_cm_fast()
        if wrapper is not None:
            res = self._run_script_streaming(py, cm, wrapper, args,
                                             on_output=on_output,
                                             cancel_event=cancel_event,
                                             timeout=timeout)
            if res.get("returncode") != _CM_FAST_EXIT_CACHE_MISSING:
                return res
            logger.info("cmcli_stream: 包装器 exit 3（CNR 缓存缺失）→ 原生 cm-cli 兜底建缓存 args=%r", args)
        else:
            # B6：同 _run_cmcli，wrapper 缺失退原生必须留痕
            logger.warning("cm_fast: 包装器源缺失，退原生 cm-cli（慢，~5.5 分钟）args=%r", args)
        return self._run_script_streaming(py, cm, cm, args,
                                          on_output=on_output,
                                          cancel_event=cancel_event,
                                          timeout=timeout)

    def _run_script_streaming(self, py: str, cm: Path, script: Path, args: list[str],
                              on_output=None, cancel_event=None,
                              timeout: int = _DEFAULT_TIMEOUT) -> dict[str, Any]:
        """流式跑单个脚本（cm_fast 包装器或原生 cm-cli）。"""
        cmd, env, cwd = self._cmcli_invocation(py, cm, script, args)
        # 强制 cm-cli（python 子进程）stdout 无缓冲：默认非 tty(PIPE) 下 Python 是
        # 块缓冲，print 会积压到进程结束才 flush，导致流式阶段进度读不到（全程无更新）。
        env["PYTHONUNBUFFERED"] = "1"

        popen_kwargs = {
            "env": env, "cwd": cwd,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,  # 合并到 stdout，单流逐行读（git 在 stderr）
            "text": True, "encoding": "utf-8", "errors": "replace",
            "bufsize": 1,  # 行缓冲（text 模式生效），保证逐行拿到
        }
        if sys.platform.startswith("win"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            popen_kwargs["startupinfo"] = si
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        else:
            # B3 CR：POSIX 上开新 session，避免未来改回 killpg 时误杀父进程组（当前不用 killpg，
            # 这里只做保险，避免子进程自 fork 回启动器进程组的 corner case）。
            popen_kwargs["start_new_session"] = True

        cmd_id = next(_stream_counter)
        logger.info("cmcli_stream[%s]: start args=%r", cmd_id, args)
        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as e:
            return {"returncode": -1, "stdout": "", "stderr": "", "error": str(e)}

        # B2 CR：注册到活跃映射 + 按 cancel_event.id() 归属，避免 install_streaming wrapper
        #  杀错（后台安装 A + 前台安装 B，取消 B 不该误杀 A）。
        if not hasattr(self, "_active_streaming_procs"):
            self._active_streaming_procs: dict[Any, Any] = {}
        self._active_streaming_procs[cmd_id] = proc
        if cancel_event is not None:
            if not hasattr(self, "_stream_owner_map"):
                self._stream_owner_map: dict[int, set[Any]] = {}
            self._stream_owner_map.setdefault(id(cancel_event), set()).add(cmd_id)

        out_parts: list[str] = []
        user_cancelled = False

        def _reader():
            nonlocal user_cancelled
            try:
                assert proc.stdout is not None
                for line in proc.stdout:
                    out_parts.append(line)
                    # 记录 cm-cli 的每一行原始输出（便于在 launcher.log 核对 cm-cli
                    # 实际打印了什么，调整 _cmcli_install_stage 的匹配）
                    logger.info("cmcli_stream[%s]: %r", cmd_id, line.rstrip("\r\n"))
                    if on_output:
                        try:
                            on_output(line.rstrip("\r\n"))
                        except Exception:
                            pass
                    # 用户取消 → kill 整棵 cm-cli 进程树（含 git/pip 孙进程）
                    if cancel_event is not None and cancel_event.is_set():
                        user_cancelled = True
                        PluginService._tree_kill_pid(proc.pid)
                        break
            except Exception:
                logger.exception("cmcli_stream[%s]: reader error", cmd_id)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout)
        if t.is_alive():
            # 读线程仍在跑 = 超时：tree-kill 进程树，给 reader 一点时间收尾
            PluginService._tree_kill_pid(proc.pid)
            t.join(timeout=5)
            self._active_streaming_procs.pop(cmd_id, None)
            return {"returncode": -1, "stdout": "".join(out_parts), "stderr": "",
                    "error": tr("plugin.cm_cli_timed_out_s", timeout=timeout)}
        try:
            proc.wait(timeout=10)
        except Exception:
            pass
        # reader 内如果已经判断过 cancel，再确认一下外层状态。
        if (cancel_event is not None and cancel_event.is_set()) or user_cancelled:
            # 保险：如果 reader 命中 cancel 但 kill 还没成功，再 tree-kill 一次
            if proc.poll() is None:
                PluginService._tree_kill_pid(proc.pid)
            self._active_streaming_procs.pop(cmd_id, None)
            return {"returncode": -1, "stdout": "".join(out_parts), "stderr": "",
                    "error": tr("common.canceled_by_user")}
        self._active_streaming_procs.pop(cmd_id, None)
        return {"returncode": proc.returncode, "stdout": "".join(out_parts),
                # 契约说明：stderr 并入 stdout 流式返回，这里返回空串。所有文本都能在 stdout 拿到。
                "stderr": "", "error": None}

    # ---- Manager HTTP 队列 API（ComfyUI 在跑时的快路径，与网页版同一代码路径）----
    # 路由挂在 ComfyUI server 的 aiohttp 上（manager_server.py 注册到 PromptServer.routes），
    # 无鉴权（install/uninstall 系列要求 security_level ∈ {weak, normal, normal-}，本包 weak 通过）。
    # API 免子进程冷启动（服务端内存里 cnr_map 全热，安装速度=网页版）；要求 ComfyUI 在跑。
    # 分发规则：API 前置失败（没跑/Manager 缺/队列忙/构造不出 payload）→ 返回 None，
    # 调用方降级 cm_fast 包装器；POST 已成功后不降级（避免重复执行同一操作）。

    def _manager_port(self) -> Optional[int]:
        try:
            port = (self.app.custom_port.get() or "8188").strip()
            return int(port)
        except Exception:
            return None

    def _http_json(self, method: str, path: str, body=None, timeout: float = 5.0):
        """对 127.0.0.1:<port> 发 JSON 请求。返回 (status, data, err)；status=0=连不上。"""
        import urllib.request
        import urllib.error
        port = self._manager_port()
        if port is None:
            return 0, None, tr("plugin.invalid_port")
        url = f"http://127.0.0.1:{port}{path}"
        headers = {"Accept": "application/json", "User-Agent": "ComfyUI-Launcher"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                try:
                    parsed = json.loads(raw.decode("utf-8")) if raw else None
                except Exception:
                    parsed = raw.decode("utf-8", "replace")
                return resp.status, parsed, None
        except urllib.error.HTTPError as e:
            try:
                txt = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                txt = ""
            return e.code, txt, None
        except Exception as e:
            return 0, None, str(e)

    def _manager_api_available(self) -> bool:
        """ComfyUI 在跑且 Manager queue API 在（GET /manager/version 2xx）。

        结果缓存 (port, _API_PROBE_TTL)；失败也缓存，避免每次操作白等超时。
        Manager 被禁用/版本过旧 → 404 → False；ComfyUI 停了 → 连接失败 → False。
        """
        port = self._manager_port()
        if port is None:
            return False
        p, ts, ok = self._api_probe_cache
        if p == port and (time.time() - ts) < _API_PROBE_TTL:
            return ok
        status, _, err = self._http_json("GET", "/manager/version", timeout=2.0)
        ok = 200 <= status < 300
        if not ok:
            logger.debug("manager-api 探测失败: status=%s err=%s", status, err)
        self._api_probe_cache = (port, time.time(), ok)
        return ok

    def _api_queue_idle(self) -> bool:
        """GET /manager/queue/status：队列空闲才走 API。

        队列忙 = 用户正在网页端批量操作 → 不 reset 不等待，调用方降级包装器，
        绝不干扰网页端队列（reset 会清掉对方未处理的项）。
        """
        status, data, _ = self._http_json("GET", "/manager/queue/status", timeout=3.0)
        if not (200 <= status < 300) or not isinstance(data, dict):
            return False
        return not data.get("is_processing", False)

    def _api_run_queue(self, posts, on_progress=None, cancel_event=None,
                       timeout: float = float(_DEFAULT_TIMEOUT)) -> Optional[dict[str, Any]]:
        """提交一组 queue 操作并等队列跑完（镜像网页前端流程）。

        posts: [(path, body)]。流程：探测+队列空闲检查 → 逐项 POST（任一非 2xx →
        返回 None 降级，此时尚未 start，服务端不会跑）→ POST /manager/queue/start
        （201=已在跑也当成功）→ 轮询 /manager/queue/status 至 is_processing=false。
        POST 全部成功后不再降级（重跑同一操作有副作用），轮询超时/取消按错误返回。

        返回：None=前置失败（调用方降级包装器）；{ok, log, error}=API 路径已执行。
        逐项结果只在 websocket 事件里（HTTP 拿不到）——装没装上由上层 rescan
        （plugins_page 的 finally _populate_from_service）呈现。
        """
        if not posts:
            return None
        if not self._manager_api_available() or not self._api_queue_idle():
            return None
        for path, body in posts:
            status, data, _ = self._http_json("POST", path, body=body)
            if not (200 <= status < 300):
                logger.info("manager-api: POST %s -> %s（降级包装器）data=%s", path, status, data)
                return None
        # queue/start 在 Manager 3.39.2 是 GET-only 路由（@routes.get），POST 必 405
        # （曾致 ComfyUI 在跑时所有 API 操作失败）。GET 优先；GET 405/404 时回退
        # POST 一次，兼容未来改 POST-only 的版本。201 = 已在跑，同样算启动成功。
        status, _, _ = self._http_json("GET", "/manager/queue/start", timeout=3.0)
        if status in (404, 405):
            status, _, _ = self._http_json("POST", "/manager/queue/start", timeout=3.0)
        if not (200 <= status < 300):
            # POST 已成功但 start 失败：条目还挂在队列里，不降级避免重跑，按错误返回
            return {"ok": False, "log": "", "error": tr("plugin.manager_api_queue_start_status", status=status)}
        deadline = time.monotonic() + timeout
        last_done = -1
        while time.monotonic() < deadline:
            time.sleep(_API_POLL_INTERVAL)
            if cancel_event is not None and cancel_event.is_set():
                return {"ok": False, "log": "", "error": tr("plugin.canceled_the_server_queue_may_still")}
            status, data, _ = self._http_json("GET", "/manager/queue/status", timeout=3.0)
            if not (200 <= status < 300) or not isinstance(data, dict):
                continue  # 瞬时网络抖动：继续轮询
            if not data.get("is_processing", False):
                return {"ok": True, "log": tr("plugin.manager_api_queue_complete_items", value1=len(posts)), "error": None}
            done = data.get("done_count")
            if isinstance(done, int) and done != last_done:
                last_done = done
                if on_progress:
                    try:
                        on_progress(done, data.get("total_count") or len(posts))
                    except Exception:
                        pass
        return {"ok": False, "log": "", "error": tr("plugin.manager_api_queue_timed_out_s", value1=int(timeout))}

    def _cnr_lookup(self, key: str) -> Optional[dict[str, str]]:
        """按 CNR id 或 repository url 查 registry 条目 → {id, version, repository}。

        数据源同 _cnr_registry_map（user/__manager/cache/*_nodes.json，mtime 缓存）。
        version 取 latest_version.version——与网页版默认「装 CNR 最新版」一致。
        """
        key = (key or "").strip()
        if not key:
            return None
        try:
            cache_dir = self._comfyui_dir() / "user" / "__manager" / "cache"
            if not cache_dir.exists():
                return None
            candidates = sorted(cache_dir.glob("*_nodes.json"),
                                key=lambda p: p.stat().st_mtime, reverse=True)
            if not candidates:
                return None
            path = candidates[0]
            try:
                mtime_ns = path.stat().st_mtime_ns
            except Exception:
                mtime_ns = None
            cached_path, cached_mtime, cached = self._reg_index_cache
            if (cached_path == str(path) and cached_mtime == mtime_ns
                    and cached is not None):
                by_id, by_repo = cached
            else:
                data = json.loads(path.read_text(encoding="utf-8"))
                by_id: dict[str, dict] = {}
                by_repo: dict[str, dict] = {}
                for n in data.get("nodes", []):
                    if not isinstance(n, dict):
                        continue
                    nid = (n.get("id") or "").strip()
                    repo = (n.get("repository") or "").strip().rstrip("/")
                    lv = n.get("latest_version")
                    ver = str(lv.get("version", "") or "") if isinstance(lv, dict) else ""
                    entry = {"id": nid, "version": ver, "repository": repo}
                    if nid:
                        by_id[nid] = entry
                    if repo:
                        by_repo[repo] = entry
                self._reg_index_cache = (str(path), mtime_ns, (by_id, by_repo))
            norm = key.rstrip("/")
            if norm.endswith(".git"):
                norm = norm[:-4]
            hit = by_id.get(key) or by_repo.get(norm)
            return hit or None
        except Exception:
            logger.debug("cnr_lookup(%r) 失败", key, exc_info=True)
            return None

    @staticmethod
    def _plugin_git_url(plugin_dir: Path) -> Optional[str]:
        """读 <plugin>/.git/config 第一个 remote url（无子进程，Manager git_url 同款）。"""
        cfg = plugin_dir / ".git" / "config"
        if not cfg.is_file():
            return None  # .git 是文件（worktree/submodule）或无 .git → None（降级）
        try:
            import configparser
            cp = configparser.ConfigParser(strict=False)
            cp.read(cfg, encoding="utf-8")
            for sec in cp.sections():
                if sec.lower().startswith("remote ") and cp.has_option(sec, "url"):
                    return cp.get(sec, "url").strip()
        except Exception:
            return None
        return None

    @staticmethod
    def _pyproject_version(plugin_dir: Path) -> Optional[str]:
        """读 pyproject.toml [project] 段的 version（逐行扫描，避免 toml 依赖）。"""
        try:
            text = (plugin_dir / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
        except Exception:
            return None
        cur = None
        for line in text.splitlines():
            s = line.strip()
            if s.startswith("[") and s.endswith("]"):
                cur = s[1:-1].strip().lower()
            elif cur == "project":
                m = re.match(r'version\s*=\s*["\']([^"\']+)', s)
                if m:
                    return m.group(1).strip()
        return None

    def _plugin_queue_identity(self, name: str) -> Optional[dict[str, Any]]:
        """为已安装插件构造 queue API 身份 payload（分类与 Manager 自身一致：
        InstalledNodePackage.from_fullpath → resolve_from_path）。

        - .tracking + pyproject.toml   → CNR 固定版：{id, version=semver}
        - .git url 命中 registry      → nightly：{id, version='nightly'}
        - 其他 .git                    → unknown：{version='unknown', files=[url]}
        - 都凑不出（无 git / worktree）→ None（调用方降级包装器，cm-cli 原生鲁棒）

        issue #107：CNR 分支原先是坏的，两个叠加缺陷导致所有 CNR 插件
        （multigpu / rgthree / impact-pack …）拿不到身份 → update_selected 因
        「任一身份构造失败 → 整批降级」而放弃 API 路径 → 什么都没升 → 反复提示
        强制更新：
        1. `.tracking` 用 is_dir() 判断，但 Manager 写的是**文件**（prestartup_script
           的 `open(tracking_info_file, "w")` 记文件清单用于清理垃圾），永远为假。
        2. cnr_id 只从 `.git/.cnr-id` 读，而 CNR 插件根本不是 git 仓库（无 .git），
           恒为 None → 分支内直接落空。
        修法：.tracking 存在即可；cnr_id 依次取 .git/.cnr-id → pyproject 的
        repository 反查 registry → 目录名刻 @ 版本尾巴（Manager 的 <id>@<ver> 命名）。
        """
        try:
            # 用 _resolve_plugin_dir 而非 cn_dir/name：list_installed 的扫描源含
            # .disabled/ 子目录，dir_name 是裸目录名（10s-nodes@1_0_0），直接
            # cn_dir/name 指向不存在的顶层路径 → identity 恒 None → 禁用插件的
            # API 快路径全线失效（review H2）。
            plugin_dir = self._resolve_plugin_dir(str(name))
            if plugin_dir is None or not plugin_dir.is_dir():
                return None
            cnr_id = self._read_cnr_id(plugin_dir)
            # Manager 把 .tracking 写成**文件**（文件清单），不是目录——用 exists()。
            if (plugin_dir / ".tracking").exists() and (plugin_dir / "pyproject.toml").is_file():
                ver = self._pyproject_version(plugin_dir)
                if ver:
                    if not cnr_id:
                        # CNR 插件无 .git/.cnr-id → 用 pyproject 的 repository 反查
                        # registry 拿真实 CNR id（与 _cnr_registry_map 同源数据）。
                        repo = (self._read_pyproject(plugin_dir).get("repository") or "").rstrip("/")
                        entry = self._cnr_lookup(repo) if repo else None
                        cnr_id = (entry or {}).get("id") or None
                    if not cnr_id:
                        # 兜底：Manager 禁用目录用 <id>@<ver> 命名，刻掉尾巴当 id 候选
                        cnr_id = str(name).split("@", 1)[0] or None
                    if cnr_id:
                        return {"id": cnr_id, "version": ver}
            url = self._plugin_git_url(plugin_dir)
            if url:
                entry = self._cnr_lookup(url)
                nid = cnr_id or (entry or {}).get("id") or ""
                if nid:
                    return {"id": nid, "version": "nightly"}
                return {"version": "unknown", "files": [url]}
            return None
        except Exception:
            logger.debug("plugin identity 构造失败: %s", name, exc_info=True)
            return None

    def _api_try_lifecycle(self, op: str, target) -> Optional[dict[str, Any]]:
        """uninstall/disable/enable 的 API 快路径。"""
        ident = self._plugin_queue_identity(str(target))
        if ident is None:
            return None
        body: dict[str, Any] = dict(ident)
        body.update({"channel": "default", "mode": "cache"})
        if op == "enable":
            # enable 复用 install 接口 + skip_post_install：已禁用的 CNR/nightly 节点
            # 走服务端同步快路径（manager_server.py:1439-1462）；unknown 禁用节点走
            # unknown 分支由 install_by_id 返回 enable action。
            body["skip_post_install"] = True
            if body.get("version") != "unknown":
                body["selected_version"] = body["version"]
        path = {"uninstall": "/manager/queue/uninstall",
                "disable": "/manager/queue/disable"}.get(op, "/manager/queue/install")
        logger.info("manager-api: %s %s（与网页版同路径）", op, body.get("id") or target)
        res = self._api_run_queue([(path, body)])
        if res is not None and res.get("ok"):
            try:
                self._evict_git_info_cache(str(target))
            except Exception:
                pass
        return res

    # ---- 更新操作 ----
    # 2026-10 策略调整（曾致 ComfyUI 被静默关闭，见下）：install/update 不再走
    # Manager 队列 API，一律直接 cm_fast/cm-cli。队列在「运行中的 ComfyUI 进程内」
    # 执行，任务完成后 Manager 网页前端会弹「Apply/重启」提示——用户在浏览器里
    # 点了就产生 os.execv 换 PID 的重启，启动器 pidfile/进程句柄完全跟踪不到；
    # 且更新写入的插件依赖会被 Manager「预约」到启动脚本列表，下次启动 prestartup
    # 消费后再触发一次「Restarting to reapply dependency installation」（其
    # Windows 下双引号 execv 命令不可靠），重启链断裂后 ComfyUI 直接没了。
    # 启动器的语义是「重启 ComfyUI 后生效」——重启时机由启动器/用户掌握。
    # uninstall/disable/enable 保留 API（纯目录操作，无依赖 reapply 重启链）。
    @staticmethod
    def _read_cnr_id(plugin_dir: Path) -> Optional[str]:
        try:
            return (plugin_dir / ".git" / ".cnr-id").read_text(encoding="utf-8-sig").strip() or None
        except (OSError, UnicodeError):
            return None

    def _update_node_id(self, name: str) -> str:
        """Manager.reload 会把 active_nodes 换成区分大小写的 dict。只在调用边界换用登记 ID。"""
        if name.lower() in {"all", "comfy", "comfyui"} or "@" in name or Path(name).name != name:
            return name
        node_id = self._read_cnr_id(PATHS.plugins_dir(self._comfyui_dir()) / name)
        # 目录内的标记不能变成选项、更新全部或更新内核的特殊参数。
        if (node_id and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", node_id)
                and node_id.lower() not in {"all", "comfy", "comfyui"}):
            return node_id
        return name

    def update_all(self, on_progress=None) -> dict[str, Any]:
        """更新全部插件（含 pip 依赖修复；不走 Manager 队列 API）。

        on_progress(done, total, name)：可选，逐插件进度回调（流式管道）。
        返回契约（对齐 services.update_service）：{updated, up_to_date, log, error, error_detail}
        error_detail = cm-cli 输出尾部（含 traceback），失败时供 UI 弹窗展示。
        """
        if self._module_cli(self._cm_cli_path()):
            # Package Manager 4.7 also updates ComfyUI itself for "update all".
            # Only send explicit installed plugin IDs, never core commands.
            names = [row["dir_name"] for row in self.list_installed(include_git_info=False)
                     if row["enabled"] and row["kind"] in ("git", "cnr")
                     and row["dir_name"].lower() not in {"comfyui", "comfy", "all"}
                     and not row["dir_name"].startswith("-")]
            if not names:
                return {"updated": False, "up_to_date": True, "log": "", "error": None,
                        "error_detail": ""}
            return self._do_update(names, on_progress=on_progress)
        return self._do_update(["all"], on_progress=on_progress)

    def update_selected(self, nodes: list[str], on_progress=None) -> dict[str, Any]:
        """更新指定插件（cm-cli update <node>...；不走 Manager 队列 API）。

        on_progress(done, total, name)：可选，逐插件进度回调（流式管道）。
        返回契约同 update_all：{updated, up_to_date, log, error, error_detail}。"""
        if not nodes:
            return {"updated": False, "up_to_date": False, "log": "",
                    "error": tr("plugin.no_nodes_selected_for_update"), "error_detail": ""}
        return self._do_update([str(n) for n in nodes], on_progress=on_progress)

    def uninstall(self, target):
        """卸载插件（Manager API → 启动器磁盘直连，见 _lifecycle）。"""
        return self._lifecycle("uninstall", target)

    def disable(self, target):
        """禁用插件（Manager API → 启动器磁盘直连，见 _lifecycle）。"""
        return self._lifecycle("disable", target)

    def enable(self, target):
        """启用插件（Manager API → 启动器磁盘直连，见 _lifecycle）。"""
        return self._lifecycle("enable", target)

    @classmethod
    def _install_repo_key(cls, url: str) -> str:
        # GitHub 镜像可能在 origin 前保留一层代理地址，也可能是 SSH clone。
        repo = cls._normalize_repo(url.rstrip("/"))
        match = re.search(r"(?:^|/|@)github\.com[:/]([^/]+/[^/]+)$", repo)
        return "https://github.com/" + match[1] if match else repo

    def _install_effect_error(self, node_spec: str, root: Path) -> Optional[str]:
        """按插件身份核实当前环境的文件，不以插件总数变化或任意新目录为依据。"""
        if self._comfyui_dir() != root:
            return tr("plugin.environment_changed_during_installation_could_not")
        spec = re.sub(r"@[^/]+$", "", node_spec.strip().rstrip("/"))
        is_url = "://" in spec or spec.startswith("git@")
        channel = "" if is_url else node_spec.partition("@")[2].lower()
        entry = self._cnr_lookup(spec) or {}
        repo = self._install_repo_key(spec if is_url else entry.get("repository", ""))
        cnr_id = (entry.get("id", "") if is_url else spec).lower()
        names = {cnr_id, repo.rsplit("/", 1)[-1]} - {""}
        custom_nodes = PATHS.plugins_dir(root)
        error = tr("plugin.node_not_found_in_check_installation", custom_nodes=custom_nodes)
        for row in self.list_installed(include_git_info=False):
            parent = custom_nodes / ".disabled" if row["in_disabled_dir"] else custom_nodes
            path = parent / row["dir_name"]
            origin = self._plugin_git_url(path) if row["is_git"] else None
            if repo and origin:
                # 同名仓库可能属于不同作者，已知 Git 来源时不能只比目录名。
                matches = self._install_repo_key(origin) == repo
            else:
                matches = (row["name"].lower() in names
                           or (repo and self._install_repo_key(row["remote_url"]) == repo)
                           or (cnr_id and (self._read_cnr_id(path) or "").lower() == cnr_id))
            if not matches:
                continue
            if not row["enabled"]:
                error = tr("plugin.is_disabled_enable_it_on_the", value1=row['name'])
                continue
            if not (path / "__init__.py").is_file():
                error = tr("plugin.comfyui_cannot_load_this_folder_because", path=path)
                continue
            # 切换失败时可能仍留有同名的旧版，不能只凭入口文件判断成功。
            if channel == "nightly" and not row["is_git"]:
                error = tr("plugin.nightly_was_not_detected_check_installation")
                continue
            if channel == "latest" and (row["is_git"] or not (path / ".tracking").exists()):
                error = tr("plugin.latest_was_not_detected_check_installation")
                continue
            return None
        return error

    def _install_result(self, node_spec, root, res):
        """cm-cli 默认未开 exit_on_fail，失败、跳过和成功都可能返回 0。"""
        output = _cmcli_output(res)
        error = res["error"]
        if not error and res["returncode"] != 0:
            error = tr("plugin.cm_cli_install_exit_code", value1=res['returncode'])
        if not error:
            self._evict_git_info_cache(None)
            if re.search(r"Failed to clone|Install\(git-clone\).*error", output, re.I):
                error = tr("plugin.git_clone_failed_check_installation_output")
            elif re.search(r"install script failed:|ERROR: (?:Could not install packages|"
                           r"No matching distribution found|Could not find a version that satisfies)", output, re.I):
                error = tr("plugin.dependencies_or_installation_script_failed_check")
            elif "Already exists (disabled):" in output:
                error = tr("plugin.enable_the_node_on_the_disabled")
            elif "Already exists:" in output:
                error = tr("plugin.folder_already_exists_reinstallation_skipped_check")
            elif re.search(r"An error occurred while installing|Available version of '|"
                           r"ERROR: [^\n]+\s+Traceback \(most recent call last\)", output, re.I):
                error = tr("plugin.comfyui_manager_reported_installation_failure_check")
            else:
                try:
                    error = self._install_effect_error(str(node_spec), root)
                except OSError as exc:
                    error = tr("plugin.cannot_verify_node_folder", exc=exc)
        result = {"ok": not error, "log": _truncate(output), "error": error,
                  "error_detail": _tail(output) if error else ""}
        if not error and re.search(r"\[\s*SKIP\s*\].*?=>\s*Already installed", output, re.I | re.S):
            result["already_installed"] = True
        return result

    def install(self, node_spec):
        """安装插件（cm-cli install <CNR id | git url>；不走 Manager 队列 API，见上方
        2026-10 策略调整注释）。

        返回契约：{ok, log, error, error_detail}（error_detail = cm-cli 输出尾部，
        含 traceback，失败时供 UI 弹窗展示）。"""
        # install 需要 git clone + pip 依赖安装，无法本地替代 → 保留 cm-cli 路径
        root = self._comfyui_dir()
        res = self._run_cmcli(["install", str(node_spec)])
        return self._install_result(node_spec, root, res)

    def install_streaming(self, node_spec, on_stage=None, cancel_event=None) -> dict[str, Any]:
        """安装插件（流式）：cm-cli install <spec>，逐阶段回调。

        与 install 同返回契约 {ok, log, error, error_detail}，但内部用 _run_cmcli_streaming
        实时读 cm-cli（git clone + pip install）输出，用 _cmcli_install_stage 映射成
        阶段文案，非 None 时回调 on_stage(stage)（供 UI 更新进度文字）。cancel_event
        透传给 _run_cmcli_streaming，用户取消时 kill cm-cli 进程。CLI 路径继续用
        install（_lifecycle，非流式）。

        B2 CR：取消按 cancel_event id() 归属，不误杀其它并行安装（后台挂 A + 前台开 B，
        取消 B 只杀 B 的流，不杀 A 的）。先从 owner_map 找到本 event 的所有 cmd_ids
        再对应杀；若 owner_map 还没注册（极端时序 race），兜底只杀自己 cmd_id 注册到
        _active_streaming_procs 的最后一个（避免空扫）。
        """
        # 2026-10 策略调整：install 不再走 Manager 队列 API（队列完成会在网页端弹
        # 「Apply/重启」，用户点击产生启动器跟踪不到的 os.execv 重启链）——直接包装器。
        # cancel_event 包装：set 时立刻 tree-kill 自己 event 归属的 cmd_id 对应 proc，不等 readline
        if cancel_event is not None:
            _orig_set = cancel_event.set

            def _cancel_and_kill():
                try:
                    owner_map = getattr(self, "_stream_owner_map", None)
                    procs = getattr(self, "_active_streaming_procs", {})
                    target_ids: set[Any] = set()
                    eid = id(cancel_event)
                    if isinstance(owner_map, dict):
                        s = owner_map.get(eid)
                        if isinstance(s, set):
                            target_ids.update(s)
                    # B2：逐个 cmd_id 取 proc，不遍历 procs.values()（那会把其它 event 的
                    # 安装也杀掉）。
                    for cid in target_ids:
                        try:
                            p = procs.get(cid)
                            if p and p.poll() is None:
                                PluginService._tree_kill_pid(p.pid)
                        except Exception:
                            pass
                except Exception:
                    pass
                _orig_set()

            cancel_event.set = _cancel_and_kill

        def _on_output(raw):
            if on_stage:
                stage = _cmcli_install_stage(raw)
                if stage:
                    try:
                        on_stage(stage)
                    except Exception:
                        pass

        root = self._comfyui_dir()
        res = self._run_cmcli_streaming(["install", str(node_spec)],
                                        on_output=_on_output, cancel_event=cancel_event)
        return self._install_result(node_spec, root, res)

    # ---- B2：lifecycle 终态核实 + target 规范化 ----
    # cm-cli 对「Manager 内部名（cnr id / url basename）≠ 目录名」的插件输出
    # SKIPPED: Not installed / Not found 但退出码 0，旧实现只看退出码 → 假成功。
    # 修复：uninstall/disable/enable 完成后核实磁盘终态，未达成即失败（B3 再兜底）。
    @staticmethod
    def _lifecycle_base_name(target: str) -> str:
        """刻掉 .disabled 后缀（Manager 字典 key 不含后缀；enable 的期望目录名同此）。"""
        t = str(target)
        suf = ".disabled"
        return t[:-len(suf)] if t.endswith(suf) else t

    def _lifecycle_effect_ok(self, op: str, target: str) -> bool:
        """核实 op 的磁盘终态是否达成（API / cm-cli 两路径统一适用）。

        - uninstall: 启用目录、.disabled 后缀目录、.disabled/ 子目录条目（含
          Manager 的 <id>@<ver> 命名）全部不存在。
        - disable:   启用态目录不存在（无论被改成后缀还是移进 .disabled/ 子目录）。
        - enable:    启用态目录存在（.disabled/ 子目录形态的还原名 = @ 前段）。
        """
        try:
            cn_dir = PATHS.plugins_dir(self._comfyui_dir())
            base = self._lifecycle_base_name(target)
            if op == "uninstall":
                if (cn_dir / base).exists() or (cn_dir / f"{base}.disabled").exists():
                    return False
                # 精确匹配（base 本身 + base@ver），不用 base* 前缀 glob：
                # 同前缀的无关插件（FooBar）存在不该让本次卸载被判「没达成终态」
                if self._disabled_dir_candidates(cn_dir, base):
                    return False
                return True
            if op == "disable":
                # 顶层启用态目录必须消失（改名成 .disabled 或搬进 .disabled/ 都算达成）
                if (cn_dir / str(target)).exists():
                    return False
                # 终态里应该留下某种禁用痕迹：顶层 <base>.disabled 或 .disabled/<base>@*。
                # 都不在说明 disable 其实没生效（review M8）。
                if (cn_dir / f"{base}.disabled").exists():
                    return True
                return bool(self._disabled_dir_candidates(cn_dir, base))
            if op == "enable":
                if (cn_dir / base).exists():
                    return True
                # Manager 移进 .disabled/ 的条目名是 <id>@<ver_underscored>，
                # enable 成功后还原为 @ 前段名
                return "@" in base and (cn_dir / base.split("@")[0]).exists()
            return True
        except Exception:
            logger.debug("lifecycle_effect_ok(%s, %s) 检查失败", op, target, exc_info=True)
            return False

    # ---- B3：磁盘兜底 ----
    @staticmethod
    def _rmtree_force(p: Path) -> None:
        """rmtree，遇到只读文件（git pack 的 Windows 常态）先 chmod 再删。"""
        import shutil
        import stat

        def _onexc(f, path, exc):
            try:
                os.chmod(path, stat.S_IWRITE)
                f(path)
            except Exception:
                raise
        shutil.rmtree(p, onexc=_onexc)

    @staticmethod
    def _disabled_dir_candidates(cn_dir: Path, base: str) -> list[Path]:
        """`.disabled/` 子目录下属于 base 的目录（精确语义，不做前缀 glob）。

        Manager 的禁用目录命名是 `<id>@<ver>`（如 `ComfyUI-Impact-Pack@8.1`），同名的
        历史版本目录也该一起删。**绝不能用 `glob(f"{base}*")`**：那会把同前缀的
        无辜插件（卸载 Foo 连带删掉 FooBar / FooControl）误删——review 发现的数据
        丢失级 bug。`_lifecycle_effect_ok` 的终态核实同样必须用这个。
        """
        dd = cn_dir / ".disabled"
        out: list[Path] = []
        if not dd.is_dir():
            return out
        try:
            for e in dd.iterdir():
                if e.is_dir() and (e.name == base or e.name.startswith(base + "@")):
                    out.append(e)
        except OSError:
            pass
        return sorted(out)

    def _resolve_plugin_dir(self, name: str) -> Optional[Path]:
        """dir_name（list_installed 返回的裸目录名）→ 磁盘上的真实目录。

        list_installed 的扫描源包含 `.disabled/` 子目录，dir_name 是**裸目录名**
        （如 `10s-comfy-nodes@1_0_0`），直接 `cn_dir / name` 会指向不存在的顶层目录。
        依次尝试：顶层同名 / 顶层 <name>.disabled / .disabled/<name> / .disabled/<base>@*。
        找不到返回 None（调用方应明确报「找不到」而不是静默当「无更新」）。
        """
        cn_dir = PATHS.plugins_dir(self._comfyui_dir())
        for cand in (cn_dir / str(name), cn_dir / f"{name}.disabled"):
            if cand.is_dir():
                return cand
        dd = cn_dir / ".disabled"
        if dd.is_dir():
            ent = dd / str(name)
            if ent.is_dir():
                return ent
            base = self._lifecycle_base_name(name)
            for e in sorted(dd.glob(f"{base}@*")):
                if e.is_dir():
                    return e
        return None

    def _disk_lifecycle(self, op: str, target: str) -> tuple[bool, str]:
        """B3/B5：uninstall/disable/enable 的磁盘直连执行（主路径，不经 cm-cli）。

        与 Manager 行为等价：unified_uninstall 本就只 rmtree（不 pip 卸载）；
        .disabled 后缀是 ComfyUI 原生禁用机制、Manager from_fullpath 同样识别；
        enable 从 .disabled/ 子目录按「@ 前段」还原（Manager 的 <id>@<ver> 命名）。
        另处理 Manager try_rmtree 删不动的只读 git pack（WinError 5 → 它只能标
        「重启后删除」，这里 chmod 后直接删干净）。

        返回 (成功?, 说明文案)。任何异常不抛（返回 False + 原因）。
        """
        try:
            cn_dir = PATHS.plugins_dir(self._comfyui_dir())
            base = self._lifecycle_base_name(target)
            if op == "uninstall":
                removed = []
                for cand in [cn_dir / base, cn_dir / f"{base}.disabled",
                             *self._disabled_dir_candidates(cn_dir, base)]:
                    if cand.exists():
                        self._rmtree_force(cand)
                        removed.append(cand.name)
                if not removed:
                    return False, tr("plugin.no_node_folder_to_remove")
                return True, tr("plugin.launcher_removed_node_folder", value1=', '.join(removed))
            if op == "disable":
                src = cn_dir / str(target)
                if not src.exists():
                    return False, tr("plugin.node_folder_not_found")
                dst = cn_dir / f"{base}.disabled"
                if dst.exists():
                    # 同名禁用目录已存在：删源目录即可达成「启用态消失」终态
                    self._rmtree_force(src)
                    return True, tr("plugin.launcher_removed_the_node_folder_because")
                src.rename(dst)
                return True, tr("plugin.disabled_by_renaming_disabled", base=base, value3=base)
            if op == "enable":
                src = cn_dir / str(target)
                if src.exists():
                    dst = cn_dir / base
                    if dst.exists():
                        return True, tr("plugin.node_already_enabled")
                    src.rename(dst)
                    return True, tr("plugin.enabled_by_renaming", target=target, base=base)
                dd = cn_dir / ".disabled"
                entry = dd / str(target)
                if not entry.exists():
                    return False, tr("plugin.node_not_found_in_active_or")
                restore = base.split("@")[0]
                dst = cn_dir / restore
                if dst.exists():
                    return True, tr("plugin.node_already_enabled")
                entry.rename(dst)
                return True, tr("plugin.enabled_by_moving_custom_nodes", target=target, restore=restore)
            return False, tr("plugin.unknown_action", op=op)
        except Exception as e:
            logger.warning("disk_lifecycle(%s, %s) 失败", op, target, exc_info=True)
            return False, tr("plugin.file_operation_failed", e=e)

    def _lifecycle(self, op: str, target) -> dict[str, Any]:
        """uninstall/disable/enable 共用：Manager API → 启动器磁盘直连（B5）。

        为什么不再走 cm-cli：Manager 的 unified_uninstall/unified_disable 语义就是
        rmtree / 移动目录（无 pip 卸载），cm-cli 子进程除了多付一次 CNR registry
        全量拉取（Windows 上 ~5.5 分钟）外没有增量价值，且它的 try_rmtree 对只读
        git pack 会 WinError 5 → 标「重启后删除」半途而废。磁盘直连毫秒级完成同样
        的终态，并顺带处理只读文件。

        API（ComfyUI 在跑时秒级）先行保留：服务端执行能同步更新其内存字典。
        报 ok 但终态未达成（skip 假成功）→ 磁盘执行补刀；lifecycle 操作幂等
        （对已达成的终态重复执行 = 无害 skip），队列里的僵尸条目将来执行无副作用。
        install 不在此列（需要 git clone + pip），见 install()/install_streaming()。
        """
        target = str(target)
        api = self._api_try_lifecycle(op, target)
        if api is not None and api.get("ok") and self._lifecycle_effect_ok(op, target):
            return api
        if api is not None:
            logger.info("lifecycle: API 路径未达成终态（op=%s target=%s api_ok=%s）→ 启动器磁盘执行",
                        op, target, api.get("ok"))
        fell, note = self._disk_lifecycle(op, target)
        if fell and self._lifecycle_effect_ok(op, target):
            logger.info("lifecycle: %s %s 由启动器磁盘直连完成", op, target)
            try:
                self._evict_git_info_cache(str(target))
            except Exception:
                pass
            return {"ok": True, "log": note, "error": None}
        # 未达成：磁盘说明（目录不存在/权限）是最接近根因的报错
        return {"ok": False, "log": note,
                "error": note or tr("plugin.did_not_take_effect", op=op, target=target)}

    def force_update_selected(self, names: list[str]) -> list[dict[str, Any]]:
        """强制更新选中的插件：git 插件 stash + git pull --ff-only；CNR 插件重装。

        git 插件绕过 cm-cli（dirty 树会被它拒），直接 stash 本地改动后强拉。
        CNR（非 git 有 pyproject）插件经 install()（Manager API 优先，降级
        cm_fast 包装器 / 原生 cm-cli）重装 registry 最新版；重装后版本没动的
        记入 _cnr_nomove，outdated_plugins 不再重复标记（issue #107 死循环）。
        返回每插件结果 [{name, ok, skipped, detail}]。
        """
        results = [self._force_update_one(str(n)) for n in names]
        # P1-3：统一 evict 被跑过强制更新的插件（无论成败，HEAD/stash 可能已变）
        try:
            self._evict_git_info_cache([r["name"] for r in results])
        except Exception:
            pass
        return results

    def _force_update_one(self, name: str) -> dict[str, Any]:
        # _resolve_plugin_dir 而非 cn_dir/name：.disabled/ 下的插件裸目录名拼
        # cn_dir/name 指向不存在路径 → 永远「目录不存在」skipped（review H2）。
        plugin_dir = self._resolve_plugin_dir(name)
        if plugin_dir is None:
            return {"name": name, "ok": False, "skipped": True, "detail": tr("plugin.folder_not_found")}
        if (plugin_dir / ".git").exists():
            return self._force_update_git_one(name, plugin_dir)
        py = self._read_pyproject(plugin_dir)
        if py.get("version") or py.get("repository"):
            return self._force_update_cnr_one(name, plugin_dir, py)
        return {"name": name, "ok": False, "skipped": True,
                "detail": tr("plugin.local_node_with_no_git_or")}

    @staticmethod
    def _is_network_error(err: str) -> bool:
        low = (err or "").lower()
        return any(m in low for m in _GIT_NET_ERR_MARKERS)

    def _force_update_git_one(self, name: str, plugin_dir: Path) -> dict[str, Any]:
        # B6 CR：pull 失败也 pop stash，避免反复强制更新堆 10+ 个 entry。
        # --ff-only 是全有或全无：pull 失败后工作树一定是干净的（没应用任何提交），pop 是安全的，
        # 还能还原用户改动；pop 若冲突 → 仍然 drop 栈避免泄漏，detail 写告警并保留冲突标记。
        stash_info = self._git_run(["stash"], plugin_dir)
        did_stash = (stash_info["rc"] == 0 and not stash_info["stdout"].lower().startswith("no local changes")
                     and "no local changes" not in (stash_info["stdout"] or "").lower())
        warnings: list[str] = []
        pull = self._git_run(["pull", "--ff-only"], plugin_dir)
        if pull["rc"] == 0:
            detail = (pull["stdout"] or tr("common.up_to_date")).strip()
            if did_stash:
                pop = self._git_run(["stash", "pop"], plugin_dir)
                if pop["rc"] != 0:
                    try:
                        self._git_run(["stash", "drop"], plugin_dir)
                    except Exception:
                        pass
                    warnings.append(
                        tr("plugin.conflicts_applying_the_stash_after_force")
                    )
            if warnings:
                detail = (detail + "\n" + "\n".join(tr("plugin.warning") + w for w in warnings))[:400]
            return {"name": name, "ok": True, "skipped": False, "detail": detail[:400]}
        # pull 失败路径（rc != 0）。B6 CR：did_stash 时仍 pop stash（还原用户改动），
        # 防止「反复强制更新堆 10+ 个 stash entry」的老问题重现。
        err = (pull["stderr"] or pull["stdout"] or "").strip()
        detail = tr("plugin.pull_failed_rc", value1=pull['rc'], value3=err[:300])
        if self._is_network_error(err):
            warnings.append(
                tr("plugin.cannot_connect_to_the_remote_or")
            )
        if did_stash:
            pop = self._git_run(["stash", "pop"], plugin_dir)
            if pop["rc"] != 0:
                try:
                    self._git_run(["stash", "drop"], plugin_dir)
                except Exception:
                    pass
                warnings.append(
                    tr("plugin.conflicts_restoring_changes_after_a_failed")
                )
            else:
                warnings.append(tr("plugin.pull_failed_local_changes_restored_with"))
        if warnings:
            detail = (detail + "\n" + "\n".join(tr("plugin.warning") + w for w in warnings))[:400]
        return {"name": name, "ok": False, "skipped": False, "detail": detail[:400]}

    def _force_update_cnr_one(self, name: str, plugin_dir: Path,
                              py: dict[str, str]) -> dict[str, Any]:
        """CNR（非 git）插件的强制更新：install() 重装 registry 最新版。

        install() 内部 Manager API（ComfyUI 在跑，秒级）优先，降级 cm_fast 包装器 /
        原生 cm-cli（CNR 缓存缺失时 exit 3 → 原生兜底建一次缓存，见 _run_cmcli）。
        重装后核对包内 pyproject version：动了 → 真更新；没动 → 上游 registry 元数据
        与包内 pyproject 不一致（或 Manager 判定已最新），重装也无解，记入 _cnr_nomove
        让 outdated_plugins 停止重复标记，否则「建议强制更新 → 跳过/空转」永久循环。
        """
        repo = (py.get("repository") or "").rstrip("/")
        entry = self._cnr_lookup(repo) if repo else None
        if not entry or not entry.get("id"):
            entry = self._cnr_lookup(name)
        if not entry or not entry.get("id"):
            return {"name": name, "ok": False, "skipped": True,
                    "detail": tr("plugin.cannot_reinstall_cnr_node_no_registry")}
        cnr_id = entry["id"]
        ver_before = py.get("version") or ""
        res = self.install(cnr_id)
        if res.get("error"):
            return {"name": name, "ok": False, "skipped": False,
                    "detail": tr("plugin.cnr_reinstall_failed", value1=res.get('error'))[:400]}
        ver_after = self._pyproject_version(plugin_dir) or ""
        if ver_after and ver_after != ver_before:
            detail = tr("plugin.cnr_reinstall_complete", value1=ver_before or '?', ver_after=ver_after, cnr_id=cnr_id)
            return {"name": name, "ok": True, "skipped": False, "detail": detail[:400]}
        latest = self._cnr_registry_map().get(repo) if repo else None
        self._cnr_nomove[str(plugin_dir)] = (ver_after or ver_before, latest)
        detail = (tr("plugin.cnr_reinstall_finished_but_the_version", value1=ver_after or ver_before or '?', cnr_id=cnr_id))
        return {"name": name, "ok": True, "skipped": False, "detail": detail[:400]}

    def _do_update(self, nodes: list[str], on_progress=None) -> dict[str, Any]:
        """跑 cm-cli update。on_progress(done, total, name) 提供时走流式管道，
        把 cm-cli 的逐插件进度行（"k/N [ STATUS ]: name => ..."，见
        _cmcli_update_progress）实时回调给 UI 驱动 k/N 进度条；否则保持原来的
        整体捕获行为。

        返回契约：{updated, up_to_date, log, error, error_detail}
        - log：cm-cli 输出**头部**截断（人类可读的进度文本）
        - error_detail：cm-cli 输出**尾部**（含 traceback），失败时供 UI 弹窗展示
          （issue #111：失败原因原本只体现为「退出码 1」，用户无从判断）
        """
        if not self.is_available():
            return {"updated": False, "up_to_date": False, "log": "",
                    "error": tr("plugin.comfyui_manager_missing_cm_cli_py"),
                    "error_detail": ""}
        ids = [self._update_node_id(name) for name in nodes]
        if any(name.lower() in {"all", "comfy", "comfyui"} or name.startswith("-")
               for name in ids) and self._module_cli(self._cm_cli_path()):
            return {"updated": False, "up_to_date": False, "log": "",
                    "error": tr("plugin.invalid_update_target"), "error_detail": ""}
        directory = dict(zip(ids, nodes))
        args = ["update", *ids]
        if on_progress is not None:
            def _tap(raw):
                hit = _cmcli_update_progress(raw)
                if hit:
                    try:
                        done, total, name = hit
                        on_progress(done, total, directory.get(name, name))
                    except Exception:
                        pass
            res = self._run_cmcli_streaming(args, on_output=_tap)
        else:
            res = self._run_cmcli(args)
        combined = _cmcli_output(res)
        if res["error"]:
            return {"updated": False, "up_to_date": False, "log": "",
                    "error": res["error"], "error_detail": _tail(combined)}
        rc = res["returncode"]
        log = _truncate(combined)
        detail = _tail(combined)
        if rc != 0:
            # rc != 0：cm-cli 进程异常退出（update 分支正常跑完只会 rc=0），
            # 真正的报错在 stderr 尾部 —— error_detail 带着它。
            return {"updated": False, "up_to_date": False, "log": log,
                    "error": tr("plugin.cm_cli_update_exit_code", rc=rc), "error_detail": detail}
        # P1-3：写操作后 evict。all → 全部清；指定名 → 只 evict 那几个
        try:
            if "all" in nodes:
                self._evict_git_info_cache(None)
            else:
                self._evict_git_info_cache(list(nodes))
        except Exception:
            pass
        # Manager 找不到插件仍退出 0。扫描完整输出，避免长日志截掉中间的失败行。
        skipped = {}
        for line in combined.splitlines():
            match = _UPDATE_SKIP.match(line)
            if match:
                name = match.group(1)
                skipped[directory.get(name, name)] = line
        # Manager 4.7 reports per-node failures in the output even on exit 0.
        if re.search(r"^\s*ERROR: (?:An error occurred while updating |"
                     r"[^\n]+\s+Traceback \(most recent call last\))", combined, re.I | re.M):
            return {"updated": False, "up_to_date": False, "log": log,
                    "error": tr("plugin.manager_update_failed"), "error_detail": detail}
        if skipped:
            summary = "、".join(list(skipped)[:3])
            return {"updated": False, "up_to_date": False, "log": log,
                    "error": tr("plugin.manager_skipped_unknown_or_disabled_nodes", value1=len(skipped), summary=summary),
                    "error_detail": _tail("\n".join(skipped.values())), "skipped": list(skipped)}
        # cm-cli update 成功（rc=0）。其输出是人类文本，难以可靠区分「真更新了」与「本就最新」，
        # 保守按「跑过更新流程」报 updated=True；细节见 log。
        return {"updated": True, "up_to_date": False, "log": log, "error": None,
                "error_detail": ""}
