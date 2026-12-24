from core.i18n import tr
import re
import sys
import time
import json
import threading
import subprocess
from urllib.request import urlopen, Request
from pathlib import Path
from typing import Dict, Any, Optional, Tuple, List, Callable
from services.interfaces import IVersionService
from utils.common import run_hidden
from utils import net as NETUTILS


class VersionService(IVersionService):
    def __init__(self, app):
        self.app = app
        self._api_failed = False  # 标记 API 是否已失败，避免重复尝试
        self._api_failed_time = 0.0  # 上次 API 失败的时间戳，用于冷却恢复
        self._cancel_event = threading.Event()
        self._current_process = None  # subprocess.Popen 句柄，用于取消时终止
        self._process_lock = threading.Lock()
        self._git_network_lock = threading.Lock()

    def refresh(self, scope: str = "all") -> None:
        from core.version_service import refresh_version_info

        refresh_version_info(self.app, scope)

    def is_stable_version(self, tag: str, use_api: bool = True) -> bool:
        """判断是否为稳定版本

        Args:
            tag: 版本标签
            use_api: 是否尝试使用 GitHub API（如果 API 已失败则跳过）
        """
        if not tag:
            return False

        # 如果 API 已失败，直接使用语义化版本规则
        if use_api and not self._api_failed:
            try:
                releases = self._get_releases()
                for rel in releases:
                    if str(rel.get("tag_name", "")).strip() == tag:
                        return bool(not rel.get("prerelease", False))
            except Exception:
                pass

        # 回退到语义化版本规则
        t = tag.strip().lower()
        if t.startswith("v"):
            t = t[1:]
        if any(x in t for x in ["-alpha", "-beta", "-rc", "dev", "-pre"]):
            return False
        return bool(re.match(r"^\d+\.\d+\.\d+(?:[+][\w.-]+)?$", t))

    def _proxy_cmd_args(self) -> list:
        """按 config.proxy_settings 生成要插进 git 命令的 ``-c insteadOf`` 参数.

        内核更新的 fetch/pull 没有可改写的 URL 参数, 只能靠 git 的 insteadOf 前缀匹配走代理;
        这些命令以前硬直连 origin, 导致配了 gh-proxy 的用户「更新内核」必然失败
        （详见 docs/core_update_git_proxy.md）。未启用代理时返回空列表 = 不注入。
        """
        try:
            cfg = getattr(self.app, "config", None)
            ps = (cfg.get("proxy_settings") or {}) if isinstance(cfg, dict) else {}
            return NETUTILS.git_insteadof_args(ps)
        except Exception:
            return []

    def _apply_git_path_and_proxy(self, cmd: list) -> list:
        """把 git 可执行文件路径与代理参数套到 cmd 上, 返回**新列表**。

        必须复制: 调用方（``run_git_network`` 之外的 version_page 等）持有原 list,
        原地改会污染它, 且同一 list 被二次传入时 ``-c`` 会重复叠加。
        """
        try:
            if not isinstance(cmd, list) or not cmd:
                return cmd
            new_cmd = list(cmd)
            # 先换 git 可执行文件, 再按新列表判子命令 —— version_page 传的 cmd[0]
            # 已经是绝对路径, 上面的替换是 no-op, 所以子命令只能看 cmd[1:]。
            if str(new_cmd[0]).lower() == "git":
                gp = getattr(self.app, "git_path", None)
                if gp:
                    new_cmd[0] = gp
            if NETUTILS.git_cmd_needs_proxy(new_cmd):
                args = self._proxy_cmd_args()
                if args:
                    # 插在可执行文件之后、子命令之前
                    new_cmd = [new_cmd[0], *args, *new_cmd[1:]]
            return new_cmd
        except Exception:
            return cmd

    def _run_git(self, cmd: list, **kwargs):
        # 包装 run_hidden 以处理 git ownership 问题
        cwd = kwargs.get("cwd")
        cmd = self._apply_git_path_and_proxy(cmd)
        r = run_hidden(cmd, **kwargs)
        if r.returncode != 0 and "dubious ownership" in (
            getattr(r, "stderr", "") or ""
        ):
            try:
                target_cwd = cwd or self._repo_root()
                if getattr(self.app, "services", None) and getattr(
                    self.app.services, "git", None
                ):
                    self.app.services.git.fix_unsafe_repo(target_cwd)
                    return run_hidden(cmd, **kwargs)
            except Exception:
                pass
        return r

    # ── 取消控制 ──

    def request_cancel(self):
        """请求取消当前更新操作，终止正在运行的 git 进程。"""
        self._cancel_event.set()
        with self._process_lock:
            proc = self._current_process
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.kill()
            except Exception:
                pass

    def reset_cancel(self):
        """开始新更新前重置取消状态。"""
        self._cancel_event.clear()
        with self._process_lock:
            self._current_process = None

    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run_git_network(
        self,
        cmd: list,
        *,
        blocking: bool = True,
        cancellable: bool = False,
        busy_message: str = "git network operation skipped: busy",
        **kwargs,
    ):
        """串行执行 git 网络操作，避免并发 fetch/pull 导致 refs 竞态。

        Args:
            cmd: git 命令参数
            blocking: True=等待锁，False=忙时立即返回
            cancellable: True=使用可取消执行器
            busy_message: 非阻塞模式下未获取到锁时的错误信息
        """
        cmd_copy = list(cmd) if isinstance(cmd, list) else cmd
        acquired = self._git_network_lock.acquire(blocking=blocking)
        if not acquired:
            return subprocess.CompletedProcess(
                args=cmd_copy,
                returncode=2,
                stdout="",
                stderr=busy_message,
            )
        try:
            runner = self._run_git_cancellable if cancellable else self._run_git
            return runner(cmd_copy, **kwargs)
        finally:
            try:
                self._git_network_lock.release()
            except Exception:
                pass

    def _run_git_cancellable(self, cmd: list, timeout: int = 60, **kwargs):
        """带取消支持的 git 命令执行，使用 Popen 代替 subprocess.run。

        可通过 request_cancel() 终止正在运行的进程。
        """
        cwd = kwargs.get("cwd", self._repo_root())
        # 替换 git 路径 + 注入代理参数（与 _run_git 相同逻辑）
        # 代理只能走 argv: 这条路径自己 Popen 且不传 env, 环境变量加不上
        cmd = self._apply_git_path_and_proxy(cmd)

        # 构建 Windows 隐藏窗口参数（与 run_hidden 一致）
        popen_kwargs = {}
        if sys.platform.startswith("win"):
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            popen_kwargs["startupinfo"] = si
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

        # Popen with stdout/stderr=PIPE must set stdin=DEVNULL explicitly,
        # otherwise subprocess._get_handles() inherits a stale stdin handle
        # from the GUI process and raises WinError 6. run_hidden already
        # covers the subprocess.run path; this Popen path was missing it.
        popen_kwargs["stdin"] = subprocess.DEVNULL
        popen_kwargs["stdout"] = subprocess.PIPE
        popen_kwargs["stderr"] = subprocess.PIPE
        popen_kwargs["cwd"] = cwd

        proc = subprocess.Popen(cmd, **popen_kwargs)
        with self._process_lock:
            self._current_process = proc

        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout, stderr = proc.communicate()
            return subprocess.CompletedProcess(
                args=cmd, returncode=-1,
                stdout=stdout or b"", stderr=b"timeout expired",
            )
        finally:
            with self._process_lock:
                self._current_process = None

        if isinstance(stdout, bytes):
            stdout_str = stdout.decode("utf-8", errors="replace")
        else:
            stdout_str = stdout or ""
        if isinstance(stderr, bytes):
            stderr_str = stderr.decode("utf-8", errors="replace")
        else:
            stderr_str = stderr or ""

        result = subprocess.CompletedProcess(
            args=cmd, returncode=proc.returncode,
            stdout=stdout_str, stderr=stderr_str,
        )

        # 处理 dubious ownership（与 _run_git 相同逻辑）
        if result.returncode != 0 and "dubious ownership" in stderr_str:
            try:
                target_cwd = cwd or self._repo_root()
                if getattr(self.app, "services", None) and getattr(
                    self.app.services, "git", None
                ):
                    self.app.services.git.fix_unsafe_repo(target_cwd)
                    proc2 = subprocess.Popen(cmd, **popen_kwargs)
                    with self._process_lock:
                        self._current_process = proc2
                    try:
                        stdout2, stderr2 = proc2.communicate(timeout=timeout)
                    except subprocess.TimeoutExpired:
                        proc2.kill()
                        stdout2, stderr2 = proc2.communicate()
                    finally:
                        with self._process_lock:
                            self._current_process = None
                    if isinstance(stdout2, bytes):
                        stdout2 = stdout2.decode("utf-8", errors="replace")
                    if isinstance(stderr2, bytes):
                        stderr2 = stderr2.decode("utf-8", errors="replace")
                    return subprocess.CompletedProcess(
                        args=cmd, returncode=proc2.returncode,
                        stdout=stdout2 or "", stderr=stderr2 or "",
                    )
            except Exception:
                pass

        return result

    def _list_tags(self) -> list:
        try:
            r = self._run_git(
                ["git", "tag", "--list"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            if r and r.returncode == 0:
                return [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
        except Exception:
            return []
        return []

    def _tag_commit(self, tag: str) -> Optional[str]:
        if not tag:
            return None
        try:
            r = self._run_git(
                ["git", "rev-list", "-n", "1", tag],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            if r and r.returncode == 0:
                return r.stdout.strip() or None
            # tag 不存在的情况：直接返回 None，避免在日志里继续尝试同一个失效 tag
            return None
        except Exception:
            return None

    def _repo_root(self) -> str:
        try:
            # 多环境支持：读激活环境的 comfyui_root
            paths = self.app.get_active_paths() if hasattr(self.app, "get_active_paths") \
                else self.app.config.get("paths", {})
            base = Path(paths.get("comfyui_root") or ".").resolve()
            return str((base / "ComfyUI").resolve())
        except Exception:
            return str(Path.cwd())

    def _origin_repo(self) -> Tuple[Optional[str], Optional[str]]:
        try:
            r = self._run_git(
                ["git", "remote", "get-url", "origin"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            if r and r.returncode == 0:
                url = (r.stdout or "").strip()
                if url.startswith("git@github.com:"):
                    path = url.split(":", 1)[1]
                    if path.endswith(".git"):
                        path = path[:-4]
                    parts = path.split("/")
                elif "github.com/" in url:
                    s = url.split("github.com/", 1)[1]
                    if s.endswith(".git"):
                        s = s[:-4]
                    parts = s.split("/")
                else:
                    return None, None
                if len(parts) >= 2:
                    return parts[0], parts[1]
        except Exception:
            return None, None
        return None, None

    def _apply_proxy_to_path(self, base: str) -> str:
        try:
            cfg = self.app.config.get("proxy_settings", {}) or {}
            mode = cfg.get("git_proxy_mode", "none")
            url = (cfg.get("git_proxy_url", "") or "").strip()
            if mode == "gh-proxy":
                return f"https://gh-proxy.com/{base}"
            if mode == "custom" and url:
                if not url.endswith("/"):
                    url += "/"
                return f"{url}{base}"
        except Exception:
            pass
        return base

    def _compute_api_url(self, owner: str, repo: str) -> str:
        base = f"https://api.github.com/repos/{owner}/{repo}/releases"
        return self._apply_proxy_to_path(base)

    def _compute_tag_ref_api_url(self, owner: str, repo: str, tag: str) -> str:
        base = f"https://api.github.com/repos/{owner}/{repo}/git/refs/tags/{tag}"
        return self._apply_proxy_to_path(base)

    def _get_tag_commit_via_api(self, tag: str) -> Optional[str]:
        logger = getattr(self.app, "logger", None)
        owner, repo = self._origin_repo()
        if not owner or not repo:
            if logger:
                logger.warning("[_get_tag_commit_via_api] 无法获取 owner/repo")
            return None

        url = self._compute_tag_ref_api_url(owner, repo, tag)
        if logger:
            logger.info("[_get_tag_commit_via_api] 请求 URL=%s", url)

        def _fetch():
            import socket

            socket.setdefaulttimeout(10)
            try:
                req = Request(
                    url,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "ComfyUI-Launcher",
                    },
                )
                with urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return data
            except Exception as e:
                if logger:
                    logger.warning("[_get_tag_commit_via_api._fetch] 失败: %s", str(e))
                return None
            finally:
                try:
                    socket.setdefaulttimeout(None)
                except Exception:
                    pass

        try:
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(_fetch)
                try:
                    data = future.result(timeout=15)
                    if data and isinstance(data, dict):
                        obj = data.get("object", {})
                        sha = obj.get("sha")
                        if sha:
                            if logger:
                                logger.info(
                                    "[_get_tag_commit_via_api] 成功: tag=%s commit=%s",
                                    tag,
                                    sha[:8],
                                )
                            return sha
                        if logger:
                            logger.warning(
                                "[_get_tag_commit_via_api] 返回数据格式异常: %s",
                                str(data),
                            )
                    elif data:
                        if logger:
                            logger.warning(
                                "[_get_tag_commit_via_api] 返回数据为空或格式错误"
                            )
                except concurrent.futures.TimeoutError:
                    if logger:
                        logger.warning("[_get_tag_commit_via_api] 超时（15秒）")
        except Exception as e:
            if logger:
                logger.error("[_get_tag_commit_via_api] 异常: %s", str(e))
        return None

    def _get_releases(
        self, force_refresh: bool = False, mark_failed: bool = True
    ) -> List[Dict[str, Any]]:
        """获取 GitHub Releases

        Args:
            force_refresh: 是否强制刷新缓存
            mark_failed: 失败时是否标记 API 已失败（避免后续重复尝试）
        """
        logger = getattr(self.app, "logger", None)
        if logger:
            logger.info("[_get_releases] 开始, force_refresh=%s", force_refresh)

        cache = getattr(self.app, "_releases_cache", None)
        if cache and (not force_refresh):
            if logger:
                logger.info("[_get_releases] 使用缓存, 返回 %d 条", len(cache))
            return cache

        # 如果之前已失败且不强制刷新，检查冷却时间
        if self._api_failed and not force_refresh:
            elapsed = time.time() - self._api_failed_time
            if elapsed < 60:
                if logger:
                    logger.info(
                        "[_get_releases] API 之前已失败，冷却中 (%.0f/60s)", elapsed
                    )
                return []
            # 冷却已过，允许重试
            if logger:
                logger.info("[_get_releases] API 冷却已过 (%.0fs)，允许重试", elapsed)
            self._api_failed = False

        owner, repo = self._origin_repo()
        if not owner or not repo:
            if logger:
                logger.warning("[_get_releases] 无法获取 owner/repo")
            return []

        url = self._compute_api_url(owner, repo)
        if logger:
            logger.info("[_get_releases] 请求 URL=%s", url)

        def _fetch():
            import socket

            socket.setdefaulttimeout(10)
            try:
                req = Request(
                    url,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "User-Agent": "ComfyUI-Launcher",
                    },
                )
                with urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return data if isinstance(data, list) else None
            except Exception as e:
                if logger:
                    logger.warning("[_get_releases._fetch] 失败: %s", str(e))
                return None
            finally:
                try:
                    socket.setdefaulttimeout(None)
                except Exception:
                    pass

        try:
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(_fetch)
                try:
                    data = future.result(timeout=15)  # 15秒总超时
                    if data:
                        setattr(self.app, "_releases_cache", data)
                        self._api_failed = False  # 成功则重置失败标记
                        if logger:
                            logger.info(
                                "[_get_releases] 成功, 获取 %d 条 releases", len(data)
                            )
                        return data
                    else:
                        if logger:
                            logger.warning("[_get_releases] 返回数据为空")
                except concurrent.futures.TimeoutError:
                    if logger:
                        logger.warning("[_get_releases] 超时（15秒）")
        except Exception as e:
            if logger:
                logger.error("[_get_releases] 异常: %s", str(e))

        # 标记 API 失败，避免后续重复尝试
        if mark_failed:
            self._api_failed = True
            self._api_failed_time = time.time()
            if logger:
                logger.info("[_get_releases] 标记 API 失败，后续将使用 git 方案")

        if logger:
            logger.info("[_get_releases] 结束, 返回空列表")
        return []

    def get_latest_stable_kernel(
        self, force_refresh: bool = False, on_progress: Callable[[str], None] = None
    ) -> Dict[str, Any]:
        """获取最新稳定内核版本

        Args:
            force_refresh: 是否强制刷新缓存
            on_progress: 进度回调函数，接收状态字符串
        """
        logger = getattr(self.app, "logger", None)
        if logger:
            logger.info(
                "[get_latest_stable_kernel] 开始, force_refresh=%s", force_refresh
            )

        def report(status: str):
            if on_progress:
                try:
                    on_progress(status)
                except Exception:
                    pass
            if logger:
                logger.info("[get_latest_stable_kernel] %s", status)

        cache = getattr(self.app, "_stable_kernel_cache", None)
        if cache and (not force_refresh):
            if logger:
                logger.info(
                    "[get_latest_stable_kernel] 使用缓存: tag=%s", cache.get("tag")
                )
            return cache

        # 1. 尝试从 GitHub API 获取最新稳定 Release
        report(tr("version.getting_version_from_github_api"))
        releases = self._get_releases(force_refresh=True, mark_failed=True)
        latest_tag = None
        for rel in releases:
            if not rel.get("prerelease", False):
                latest_tag = rel.get("tag_name")
                report(tr("version.latest_stable_release_from_api", latest_tag=latest_tag))
                break

        # 2. 如果 API 获取失败，尝试从 git tags 获取
        if not latest_tag:
            report(tr("version.api_unavailable_trying_git"))
            try:
                # 先 fetch tags
                report(tr("version.fetching_remote_tags"))
                self.run_git_network(
                    ["git", "fetch", "--tags"], cwd=self._repo_root(), timeout=30
                )

                # 列出所有 tags
                report(tr("version.reading_local_tags"))
                tags = self._list_tags()
                if logger:
                    logger.info(
                        "[get_latest_stable_kernel] 获取到 %d 个 tags", len(tags)
                    )

                # 过滤稳定版并排序（使用语义化版本规则，不调用 API）
                report(tr("version.finding_stable_releases"))
                stable_tags = [
                    t for t in tags if self.is_stable_version(t, use_api=False)
                ]
                if logger:
                    logger.info(
                        "[get_latest_stable_kernel] 过滤后 %d 个稳定版 tags",
                        len(stable_tags),
                    )

                if stable_tags:
                    try:
                        stable_tags.sort(
                            key=lambda x: (
                                [int(p) for p in re.findall(r"\d+", x)]
                                if re.findall(r"\d+", x)
                                else [0]
                            )
                        )
                    except:
                        pass
                    latest_tag = stable_tags[-1]
                    report(tr("version.latest_stable_git_tag", latest_tag=latest_tag))
            except Exception as e:
                if logger:
                    logger.warning(
                        "[get_latest_stable_kernel] git 方案失败: %s", str(e)
                    )
                report(tr("version.git_failed", value1=str(e)[:50]))

        if not latest_tag:
            report(tr("version.no_stable_release_found"))
            return {
                "tag": None,
                "commit": None,
                "timestamp": int(time.time()),
                "success": False,
                "error": "No stable tag found",
            }

        # 3. 获取 tag 对应的 commit
        report(tr("version.getting_commit_for", latest_tag=latest_tag))
        commit = self._get_tag_commit_via_api(latest_tag)
        if commit:
            report(tr("version.commit_from_api", value1=commit[:8] if commit else None))
        else:
            report(tr("version.api_failed_trying_git_fetch"))
            try:
                self.run_git_network(
                    ["git", "fetch", "origin", "tag", latest_tag],
                    cwd=self._repo_root(),
                    timeout=60,
                )
            except Exception as e:
                if logger:
                    logger.warning(
                        "[get_latest_stable_kernel] fetch tag 失败: %s", str(e)
                    )
            commit = self._tag_commit(latest_tag)
            report(tr("version.commit_from_git", value1=commit[:8] if commit else None))

        data = {
            "tag": latest_tag,
            "commit": commit,
            "timestamp": int(time.time()),
            "success": bool(latest_tag and commit),
        }
        if logger:
            logger.info(
                "[get_latest_stable_kernel] 结束: tag=%s, commit=%s, success=%s",
                latest_tag,
                commit,
                data.get("success"),
            )
        try:
            setattr(self.app, "_stable_kernel_cache", data)
        except Exception:
            pass
        return data

    def get_current_kernel_version(self) -> Dict[str, Any]:
        try:
            r = self._run_git(
                ["git", "describe", "--tags", "--abbrev=0"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            tag = r.stdout.strip() if r and r.returncode == 0 else None
        except Exception:
            tag = None
        try:
            r2 = self._run_git(
                ["git", "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            commit = r2.stdout.strip() if r2 and r2.returncode == 0 else None
        except Exception:
            commit = None

        # 检测 HEAD 是否精确在 tag 上
        exact_tag = None
        try:
            r3 = self._run_git(
                ["git", "describe", "--tags", "--exact-match", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            if r3 and r3.returncode == 0:
                exact_tag = r3.stdout.strip()
        except Exception:
            pass

        # 获取日期
        date_str = None
        try:
            r4 = self._run_git(
                ["git", "log", "-1", "--format=%cs", "HEAD"],
                capture_output=True,
                text=True,
                timeout=10,
                cwd=self._repo_root(),
            )
            if r4 and r4.returncode == 0:
                date_str = r4.stdout.strip() or None
        except Exception:
            pass

        is_stable = exact_tag is not None
        if is_stable:
            display = f"{exact_tag} ({date_str})" if date_str else exact_tag
        else:
            display = f"{commit} ({date_str})" if commit and date_str else (commit or tr("common.unknown"))

        return {
            "tag": exact_tag or tag,
            "commit": commit,
            "date": date_str,
            "is_stable": is_stable,
            "display_version": display,
        }

    def get_stable_version_map(self, force_refresh: bool = False) -> Dict[str, str]:
        """获取稳定版本的 commit -> tag 映射"""
        cache = getattr(self.app, "_stable_version_map_cache", None)
        if cache and (not force_refresh):
            return cache

        result = {}
        try:
            releases = self._get_releases(force_refresh=force_refresh)
            for rel in releases:
                if rel.get("prerelease", False):
                    continue  # 跳过预发布版本
                tag = str(rel.get("tag_name", "")).strip()
                if not tag:
                    continue
                # 获取 tag 对应的 commit
                commit = self._tag_commit(tag)
                if commit:
                    # 存储完整哈希
                    result[commit] = tag
        except Exception:
            pass

        try:
            setattr(self.app, "_stable_version_map_cache", result)
        except Exception:
            pass
        return result

    def upgrade_latest(
        self, stable_only: bool = True, on_progress: Callable[[str], None] = None
    ) -> Dict[str, Any]:
        """升级到最新版本

        Args:
            stable_only: 是否只升级到稳定版
            on_progress: 进度回调函数
        """

        def report(status: str):
            if on_progress:
                try:
                    on_progress(status)
                except Exception:
                    pass

        if stable_only:
            if self.is_cancelled():
                return {"component": "core", "error": tr("common.canceled_by_user")}
            report(tr("version.finding_latest_stable_release"))
            info = self.get_latest_stable_kernel(
                force_refresh=True, on_progress=on_progress
            )
            if not info.get("success"):
                return {
                    "component": "core",
                    "error_code": "NO_STABLE",
                    "error": "no stable tag",
                }
            report(tr("version.switching_to", value1=info.get('tag')))
            # 不做 porcelain 脏树预检：正常使用痕迹（input/ 上传图、output/ 清理、
            # *.bak、插件产物）会被误拦。真冲突由 git checkout 自身拒绝，再经
            # _make_checkout_error 分类成 LOCAL_MODIFICATIONS 弹强制更新。
            tag = info.get("tag")
            if tag:
                res = self._checkout_tag(tag)
                # 本地修改冲突换 commit 重试也必然失败，直接把分类结果交给
                # 上层弹强制更新（stash）。
                if (
                    res.get("error")
                    and info.get("commit")
                    and res.get("error_code") != "LOCAL_MODIFICATIONS"
                ):
                    res = self._checkout_commit(info["commit"])
            else:
                res = self._checkout_commit(info["commit"])
            try:
                res.update({"tag": info.get("tag"), "commit": info.get("commit")})
            except Exception:
                pass
            if res.get("updated"):
                report(tr("version.switched_to", value1=info.get('tag')))
            return res
        else:
            try:
                repo = self._repo_root()
                report(tr("version.getting_current_version"))
                try:
                    before = self._run_git(
                        ["git", "rev-parse", "HEAD"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        cwd=repo,
                    )
                    before_hash = (
                        (before.stdout or "").strip()
                        if before and before.returncode == 0
                        else ""
                    )
                except Exception:
                    before_hash = ""

                if self.is_cancelled():
                    return {"component": "core", "error": tr("common.canceled_by_user")}

                report(tr("version.fetching_updates"))
                fetch = self.run_git_network(
                    ["git", "fetch", "--prune"],
                    timeout=30,
                    cwd=repo,
                    cancellable=True,
                )
                if not fetch or fetch.returncode != 0:
                    msg = (
                        (fetch.stderr or fetch.stdout or "git fetch failed")
                        if fetch
                        else "git fetch failed"
                    )
                    if self.is_cancelled():
                        return {"component": "core", "error": tr("common.canceled_by_user")}
                    return {"component": "core", "error": msg}

                if self.is_cancelled():
                    return {"component": "core", "error": tr("common.canceled_by_user")}

                br = ""
                try:
                    rbr = self._run_git(
                        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        cwd=repo,
                    )
                    br = (
                        (rbr.stdout or "").strip()
                        if rbr and rbr.returncode == 0
                        else ""
                    )
                except Exception:
                    br = ""

                if (not br) or br == "HEAD":
                    try:
                        rdef = self._run_git(
                            ["git", "symbolic-ref", "-q", "refs/remotes/origin/HEAD"],
                            capture_output=True,
                            text=True,
                            timeout=10,
                            cwd=repo,
                        )
                        ref = (
                            (rdef.stdout or "").strip()
                            if rdef and rdef.returncode == 0
                            else ""
                        )
                        if ref.startswith("refs/remotes/origin/"):
                            br = ref.split("/")[-1]
                    except Exception:
                        pass
                    if not br:
                        br = "master"
                    report(tr("version.switching_to_branch", br=br))
                    rco = self._run_git(
                        ["git", "checkout", br],
                        capture_output=True,
                        text=True,
                        timeout=20,
                        cwd=repo,
                    )
                    if not rco or rco.returncode != 0:
                        msg = (
                            (rco.stderr or rco.stdout or "git checkout failed")
                            if rco
                            else "git checkout failed"
                        )
                        return {"component": "core", "error": msg, "branch": br}

                if self.is_cancelled():
                    return {"component": "core", "error": tr("common.canceled_by_user")}

                report(tr("version.pulling_branch", br=br))
                pull = self.run_git_network(
                    ["git", "pull", "--ff-only"],
                    timeout=60,
                    cwd=repo,
                    cancellable=True,
                )
                if not pull or pull.returncode != 0:
                    if self.is_cancelled():
                        return {"component": "core", "error": tr("common.canceled_by_user")}
                    # ff-only 失败，尝试 rebase 作为安全 fallback（避免创建 merge commit）
                    ff_err = (pull.stderr or pull.stdout or "") if pull else ""
                    report(tr("version.fast_forward_failed_trying_rebase"))
                    pull2 = self.run_git_network(
                        ["git", "pull", "--rebase"],
                        timeout=120,
                        cwd=repo,
                        cancellable=True,
                    )
                    if not pull2 or pull2.returncode != 0:
                        if self.is_cancelled():
                            return {"component": "core", "error": tr("common.canceled_by_user")}
                        rebase_err = (pull2.stderr or pull2.stdout or "") if pull2 else ""
                        msg = rebase_err or ff_err or "git pull failed"
                        return {
                            "component": "core",
                            "error": tr("version.update_failed_due_to_conflicting_local", value1=msg[:200]),
                            "branch": br,
                            "error_code": "LOCAL_MODIFICATIONS",
                            "hint": tr("version.back_up_your_work_before_resetting"),
                        }

                try:
                    after = self._run_git(
                        ["git", "rev-parse", "HEAD"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                        cwd=repo,
                    )
                    after_hash = (
                        (after.stdout or "").strip()
                        if after and after.returncode == 0
                        else ""
                    )
                except Exception:
                    after_hash = ""

                updated = bool(before_hash and after_hash and before_hash != after_hash)
                return {"component": "core", "updated": updated, "branch": br}
            except Exception as e:
                return {"component": "core", "error": str(e)}

    def upgrade_to_commit(
        self, commit: str, stable_only: bool = False
    ) -> Dict[str, Any]:
        if stable_only:
            # 检查该提交是否对应稳定标签
            tags = self._list_tags()
            stable_hashes = set(
                filter(
                    None,
                    (self._tag_commit(t) for t in tags if self.is_stable_version(t)),
                )
            )
            if commit not in stable_hashes:
                return {
                    "component": "core",
                    "error_code": "NON_STABLE",
                    "error": "commit not stable",
                }
        return self._checkout_commit(commit)

    # ------------------------------------------------------------------
    # PackageUpdateService 统一入口（v1.1.0 新增，plan §3.2）
    # ------------------------------------------------------------------

    def list_releases(self, refresh: bool = False) -> List[Dict[str, Any]]:
        """公开包装 ``_get_releases``，给 GUI「可选版本」下拉 / PackageUpdateService 用。

        与私有 ``_get_releases(force_refresh, mark_failed)`` 的区别：
        - ``mark_failed=False``：失败不设 ``_api_failed`` 冷却（公开查询不应影响内部
          版本检查流程的状态机）
        - 失败时返空 list（不抛），调用方自己判空

        返回 GitHub releases API 的原生 list[dict]（每项含 ``tag_name`` / ``prerelease``
        等字段）。**未过滤 stable** —— 调用方用 :meth:`is_stable_version` 自行判。
        """
        return self._get_releases(force_refresh=refresh, mark_failed=False)

    def checkout_ref(self, mode: str, ref: str) -> Dict[str, Any]:
        """按 manifest core item 的 ``selection.{mode, ref}`` 统一切到目标版本。

        四种 mode：

        - ``exact``：切到 ``ref`` 指定的 tag（无则报错）
        - ``commit``：切到 ``ref`` 指定的 commit hash
        - ``min``：找 ``>= ref`` 的最新 **stable** tag（**必须走 ``_get_releases`` 全量
          过滤**，不能用 ``get_latest_stable_kernel`` —— 后者只返最新一个 stable，拿不到
          「>= ref 的候选集」；无候选 → 返 ``skipped`` 标记，调用方据 ``reason`` 标 status）
        - ``channel``：走 stable / master 二态（保留现有 :meth:`upgrade_latest` 行为）

        返回结构与现有 ``_checkout_tag`` / ``_checkout_commit`` / ``upgrade_latest``
        一致：``{"component": "core", "updated": bool, [tag], [commit], [error], ...}``。
        ``min`` 模式无候选时返 ``{"component": "core", "skipped": True, "reason": ...}``
        （不抛），由 PackageUpdateService 据此把 item 标 ``skipped`` + reason=``no_version_ge_ref``。

        版本比较用 :func:`core.package_manifest.parse_version`（不依赖 packaging 库，
        与仓库现有 ``_parse_version`` 元组比较思路一致；剥 ``v`` 前缀）。
        """
        if mode == "exact":
            return self._checkout_tag(ref)
        if mode == "commit":
            return self._checkout_commit(ref)
        if mode == "channel":
            return self.upgrade_latest(stable_only=(ref == "stable"))
        if mode == "min":
            return self._checkout_min(ref)
        return {
            "component": "core",
            "error": f"unknown selection mode: {mode!r} "
                     f"(allowed: exact/min/channel/commit)",
        }

    def _checkout_min(self, ref: str) -> Dict[str, Any]:
        """``mode=min`` 的实现：找 ``>= ref`` 的最新 stable tag 并切过去。

        ⚠️ 不能用 ``get_latest_stable_kernel``（只返最新一个 stable，拿不到候选集），
        必须走 ``_get_releases`` 拿全量再过滤。找不到候选 → 返 skipped 标记（不抛）。
        """
        from core.package_manifest import parse_version as _pv  # 避免循环 import

        target_ver = _pv(ref)
        releases = self._get_releases(force_refresh=True)
        # 过滤 stable 且 tag 版本 >= ref
        candidates: list[tuple] = []  # (parsed_ver, tag_name)
        for rel in releases:
            tag = rel.get("tag_name")
            if not tag or rel.get("prerelease"):
                continue
            if not self.is_stable_version(tag):
                continue
            pv = _pv(tag)
            if pv >= target_ver:
                candidates.append((pv, tag))
        if not candidates:
            return {
                "component": "core",
                "skipped": True,
                "reason": "no_version_ge_ref",
                "error": f"no stable version >= {ref}",
            }
        # 取版本号最大的（元组比较）
        candidates.sort(key=lambda x: x[0])
        chosen_tag = candidates[-1][1]
        return self._checkout_tag(chosen_tag)


    def _checkout_commit(self, commit: str) -> Dict[str, Any]:
        try:
            r = self._run_git(
                ["git", "checkout", commit],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=self._repo_root(),
            )
            if r and r.returncode == 0:
                return {"component": "core", "updated": True}
            return self._make_checkout_error(r, "checkout failed")
        except Exception as e:
            return {"component": "core", "error": str(e)}

    def _checkout_tag(self, tag: str) -> Dict[str, Any]:
        """通过 tag 名称 checkout，比 commit SHA 更优（git describe 能显示 tag 名）。"""
        try:
            r = self._run_git(
                ["git", "checkout", f"tags/{tag}"],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=self._repo_root(),
            )
            if r and r.returncode == 0:
                return {"component": "core", "updated": True}
            # Tag 不在本地，fetch 单个 tag 后重试
            try:
                self.run_git_network(
                    ["git", "fetch", "origin", "tag", tag],
                    timeout=60,
                    cwd=self._repo_root(),
                )
                r = self._run_git(
                    ["git", "checkout", f"tags/{tag}"],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    cwd=self._repo_root(),
                )
                if r and r.returncode == 0:
                    return {"component": "core", "updated": True}
            except Exception:
                pass
            return self._make_checkout_error(r, "checkout tag failed")
        except Exception as e:
            return {"component": "core", "error": str(e)}

    # --- 本地修改冲突 / 强制更新 ---

    @staticmethod
    def _is_local_modifications_error(r) -> bool:
        """Classify whether a git checkout/merge failure is caused by local
        uncommitted changes that would be overwritten.

        Used by ``_checkout_tag`` / ``_checkout_commit`` / ``git pull`` error
        paths. When True, the caller should also set ``error_code`` to
        ``LOCAL_MODIFICATIONS`` so the GUI surfaces the "force update (stash)"
        dialog (see ``ui_qt.qt_app._offer_force_update``).

        Note: Git error wording varies across versions; we OR-match on a few
        stable markers rather than relying on exact line numbers or filename
        formats.
        """
        try:
            stderr = getattr(r, "stderr", "") or ""
            stdout = getattr(r, "stdout", "") or ""
            text = stderr + stdout
        except Exception:
            return False
        if not text:
            return False
        markers = (
            "Your local changes to the following files would be overwritten by checkout",
            "Please commit your changes or stash them before you switch branches",
            "would be overwritten by merge",
        )
        return any(m in text for m in markers)

    def _make_checkout_error(self, r, default_msg: str) -> Dict[str, Any]:
        """Build an error response for a failed git checkout.

        Classifies the failure via :meth:`_is_local_modifications_error` and,
        when local modifications are to blame, sets ``error_code`` to
        ``LOCAL_MODIFICATIONS`` plus a hint so the GUI can surface the
        force-update (stash) dialog instead of the bare git error.
        """
        err = (r.stderr if r else None) or default_msg
        res = {"component": "core", "error": err}
        if r and self._is_local_modifications_error(r):
            res["error_code"] = "LOCAL_MODIFICATIONS"
            res["hint"] = 'Detected uncommitted changes that would be overwritten. Please use the GUI force-update (stash) option, or run git stash / git reset --hard in the ComfyUI directory, then retry.'
        return res

    def is_rebase_in_progress(self) -> bool:
        """检查当前仓库是否处于 rebase 进行中状态。"""
        try:
            repo = self._repo_root()
            for marker in ("rebase-merge", "rebase-apply"):
                if (Path(repo) / ".git" / marker).exists():
                    return True
        except Exception:
            pass
        return False

    def abort_rebase(self) -> Dict[str, Any]:
        """中断进行中的 rebase。失败时返回 error 字段。"""
        if not self.is_rebase_in_progress():
            return {"component": "core", "aborted": False, "noop": True}
        try:
            r = self._run_git(
                ["git", "rebase", "--abort"],
                capture_output=True,
                text=True,
                timeout=15,
                cwd=self._repo_root(),
            )
            if r and r.returncode == 0:
                return {"component": "core", "aborted": True}
            return {
                "component": "core",
                "error": (r.stderr or r.stdout or "git rebase --abort failed").strip(),
            }
        except Exception as e:
            return {"component": "core", "error": str(e)}

    def stash_local_changes(self, message: str = "") -> Dict[str, Any]:
        """将本地未提交的修改（含未跟踪文件）保存到 stash。"""
        try:
            repo = self._repo_root()
            try:
                rs = self._run_git(
                    ["git", "status", "--porcelain"],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    cwd=repo,
                )
                if rs and rs.returncode == 0 and not (rs.stdout or "").strip():
                    return {"component": "core", "stashed": False, "noop": True}
            except Exception:
                pass
            msg = (message or "Auto-stash before force update").strip()
            r = self._run_git(
                ["git", "stash", "push", "-u", "-m", msg],
                capture_output=True,
                text=True,
                timeout=30,
                cwd=repo,
            )
            if r and r.returncode == 0:
                return {"component": "core", "stashed": True, "ref": "stash@{0}"}
            return {
                "component": "core",
                "error": (r.stderr or r.stdout or "git stash failed").strip(),
            }
        except Exception as e:
            return {"component": "core", "error": str(e)}

    def pop_stash(self, ref: str = "stash@{0}") -> Dict[str, Any]:
        """恢复 stash 中的内容。失败时返回 error，便于上层提示用户手动处理。"""
        try:
            repo = self._repo_root()
            r = self._run_git(
                ["git", "stash", "pop", ref],
                capture_output=True,
                text=True,
                timeout=30,
                cwd=repo,
            )
            if r and r.returncode == 0:
                return {"component": "core", "popped": True}
            return {
                "component": "core",
                "error": (r.stderr or r.stdout or "git stash pop failed").strip(),
            }
        except Exception as e:
            return {"component": "core", "error": str(e)}

    def force_upgrade_latest(
        self,
        stable_only: bool = True,
        on_progress: Callable[[str], None] = None,
    ) -> Dict[str, Any]:
        """强制更新：先中断 rebase，再 stash 本地修改，然后执行升级。

        不会自动 git stash pop。理由：pop 可能因为冲突失败（merge conflict、
        fast-forward 失败等），把用户拖进半合并的工作树状态；升级失败时尤其
        危险——工作树本身可能已经坏掉，再 pop 上去更乱。所以无论升级成功还是
        失败，都把修改保留在 stash 里，由用户自己决定什么时候、怎么恢复。
        调用方可以通过返回的 stash_ref 字段告诉用户去哪里取。
        """
        def report(status: str):
            if on_progress:
                try:
                    on_progress(status)
                except Exception:
                    pass
        # 1. 中断可能处于进行中的 rebase
        try:
            if self.is_rebase_in_progress():
                report(tr("version.unfinished_rebase_detected_aborting_rebase"))
                abort_res = self.abort_rebase()
                if abort_res.get("error"):
                    return {
                        "component": "core",
                        "error": tr("version.could_not_abort_rebase", value1=abort_res['error']),
                        "error_code": "REBASE_ABORT_FAILED",
                    }
        except Exception as e:
            return {
                "component": "core",
                "error": tr("version.could_not_check_rebase_status", e=e),
                "error_code": "REBASE_ABORT_FAILED",
            }
        # 2. stash 本地修改
        report(tr("version.saving_local_changes_git_stash"))
        stash_res = self.stash_local_changes()
        if stash_res.get("error"):
            return {
                "component": "core",
                "error": tr("version.could_not_save_local_changes", value1=stash_res['error']),
                "error_code": "STASH_FAILED",
            }
        stashed = bool(stash_res.get("stashed"))
        stash_ref = stash_res.get("ref") or "stash@{0}"
        # 3. 真正执行升级
        report(tr("version.retrying_update"))
        res = None
        try:
            res = self.upgrade_latest(stable_only=stable_only, on_progress=on_progress)
        except Exception as e:
            # 升级异常时，stash 保留不动（不让 pop_stash 把工作树搞得更乱）。
            res = {"component": "core", "error": str(e)}
        # 4. 任何分支都不再自动 pop。告诉调用方修改在哪里，让用户在合适的时机恢复。
        if stashed and isinstance(res, dict):
            res["stash_remaining"] = True
            res["stash_ref"] = stash_ref
        return res
