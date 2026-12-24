"""openjutsu 伴生服务的 runtime: 路径、启动、安装与更新。

包内布局 (2026-10-31 包侧重烘后, 见 C:/XX/启动器伴生服务-包侧回传-2026-10-31.md):
  <包根>/node/node.exe                      ← Node v22.23.4 (npm 在 node/node_modules/npm)
  <包根>/python_embeded/python.exe          ← 3.13.14, proxy 复用此解释器
  <包根>/openjutsu/.proxy-site/             ← comfy-api-proxy 0.1.6 (已 patch, 纯文件可移植)
  <包根>/openjutsu/node_modules|.next|.env.local

关键调用约定:
  - npm 永远 `node.exe <包根>/node/node_modules/npm/bin/npm-cli.js <cmd>` 直调,
    不走 npm.cmd (.cmd shim 在 CreateProcess 下有引号坑, 进程树也脏).
  - proxy 永远 python_embeded -c "sys.path 注入 .proxy-site" 方式起, 不调
    comfy-api-proxy.exe (pip console shim 内嵌创建时的绝对路径, 不可移植).
  - app 的 COMFY_BASE_URL 指向 **proxy** (不是 ComfyUI! 命名陷阱, .env.local 实测);
    COMFYUI_URL 才是 app 模型选择器用的真 ComfyUI 地址. 两者的端口都由我们注入
    (Next.js 进程 env 优先于 .env.local).
"""
from __future__ import annotations

from core.i18n import tr
import hashlib
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Dict, Optional, Tuple
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

from utils.common import run_hidden
from utils.net import listen_all_enabled, mirror_env, resolve_git_endpoint

OPENJUTSU_PROXY_VERSION = "0.1.6"
"""proxy 的钉版 (与 patch_proxy.py 的适配对象一致, 升版要连带验证 patch 仍命中)."""

OPENJUTSU_BRANCH = "main"
"""出货分支 (2026-10-31 重烘后 zh 已并入 main 血统, 交接资料的 "zh" 作废)."""

OPENJUTSU_UPSTREAM = "https://github.com/MieMieeeee/openjutsu.git"
_NODE_VERSION = "22.23.5"
_NODE_DIST = f"node-v{_NODE_VERSION}-win-x64"
# https://nodejs.org/download/release/v22.23.5/SHASUMS256.txt
_NODE_SHA256 = "4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3"
_INCOMPLETE_SETUP = ".launcher-setup-incomplete"
_INSTALL_MARKERS = ("package.json", "package-lock.json", "patch_proxy.py")


def resolve_paths(app: Any, env_id: Optional[str] = None) -> Dict[str, Any]:
    """解析 openjutsu 运行所需的全部路径.

    返 {pkg_root, root, node_exe, npm_cli, py, proxy_site, env_id};
    comfyui_root 解析失败抛 RuntimeError (调用方按未安装处理).
    包根锚定统一走 registry.resolve_pkg_root (多候选, 与 availability 一致).
    """
    from config.migrations import resolve_paths_for_env, resolve_active_paths, find_env
    from core.companion.registry import resolve_pkg_root

    cfg = getattr(app, "config", None)
    cfg = cfg if isinstance(cfg, dict) else {}
    if env_id:
        paths = resolve_paths_for_env(cfg, env_id)
    else:
        paths = resolve_active_paths(cfg)

    pkg_root = resolve_pkg_root(cfg, env_id=env_id)
    if pkg_root is None:
        raise RuntimeError(tr("h3_runtime.cannot_resolve_comfyui_root_check_the"))

    # env_id 一致化: --env 命中用它; 未命中回落激活环境 (与 webui pidfile 写法同语义)
    env_id_eff = None
    if env_id and find_env(cfg, env_id) is not None:
        env_id_eff = env_id
    if env_id_eff is None:
        env_id_eff = cfg.get("active_env_id")

    srv_root = pkg_root / "openjutsu"
    bundled_python = pkg_root / "python_embeded" / "python.exe"
    configured = (paths or {}).get("python_path")
    python = pkg_root / configured if configured else bundled_python
    return {
        "pkg_root": pkg_root,
        "root": srv_root,
        "node_exe": pkg_root / "node" / "node.exe",
        "npm_cli": pkg_root / "node" / "node_modules" / "npm" / "bin" / "npm-cli.js",
        "py": python if python.is_file() else bundled_python,
        "proxy_site": srv_root / ".proxy-site",
        "env_id": env_id_eff,
        "mirror_env": mirror_env(app),
        "listen_all": listen_all_enabled(app),
    }


def owns_comfyui_pid(paths: Dict[str, Any], pid: int) -> bool:
    """识别本包通过启动器或包根批处理启动的 ComfyUI。"""
    from core.probe import owns_comfyui_pid as owns_package_process

    return owns_package_process(paths["pkg_root"], pid)


def comfyui_port(app: Any, paths: Optional[Dict[str, Any]] = None) -> int:
    """优先使用所选包正在运行的 ComfyUI 端口，再回落启动配置。"""
    from core.cli import pidfile

    if paths is not None and getattr(app, "_cwd", None):
        recorded = pidfile.read(pidfile.default_path(app._cwd))
        if (recorded and recorded.get("env_id") in (None, paths["env_id"])
                and isinstance(recorded.get("port"), int)
                and owns_comfyui_pid(paths, recorded["pid"])):
            return recorded["port"]
    try:
        if app is not None and hasattr(app, "custom_port"):
            v = app.custom_port.get()
            if v:
                return int(str(v).strip() or 8188)
    except Exception:
        pass
    try:
        cfg = getattr(app, "config", None)
        if isinstance(cfg, dict):
            v = (cfg.get("launch_options") or {}).get("default_port")
            if v:
                return int(v)
    except Exception:
        pass
    return 8188


def _base_env(paths: Dict[str, Any]) -> Dict[str, str]:
    """子进程公共 env: 系统 env + PATH 前置包内 node 目录.

    基底取 os.environ.copy() —— 本地代理 (issue #109) 与 NO_PROXY 排除项自动继承,
    与 ComfyUI / webui 子进程同一待遇. PATH 是**前置**不是替换: npm spawn 的
    next 子进程靠 PATH 找 node, 前置保证找到的是包内那份.
    """
    env = os.environ.copy()
    env.update(paths.get("mirror_env", {}))
    node_dir = str(paths["node_exe"].parent)
    env["PATH"] = node_dir + os.pathsep + env.get("PATH", "")
    env["NEXT_TELEMETRY_DISABLED"] = "1"
    return env


def build_step_cmd(paths: Dict[str, Any]) -> Tuple[list, Dict[str, str], str]:
    """`npm run build` 步骤 (一次性 run, 每次 start 都跑: 增量几秒, 保证代码与产物一致)."""
    cmd = [str(paths["node_exe"]), str(paths["npm_cli"]), "run", "build"]
    return cmd, _base_env(paths), str(paths["root"])


def build_proxy_cmd(paths: Dict[str, Any], proxy_port: int,
                    comfy_port: int) -> Tuple[list, Dict[str, str], str]:
    """proxy 长驻进程命令 (python_embeded -c sys.path 注入 + comfy_api_proxy.cli:main)."""
    inner = (
        "import sys;"
        "sys.path.insert(0, " + repr(str(paths["proxy_site"])) + ");"
        "from comfy_api_proxy.cli import main;"
        "main()"
    )
    cmd = [str(paths["py"]), "-c", inner,
           "run", "--host", "127.0.0.1", "--port", str(proxy_port),
           "--comfyui", _comfyui_url(comfy_port),
           "--max-upload-mb", "500"]
    env = _base_env(paths)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return cmd, env, str(paths["root"])


def build_app_cmd(paths: Dict[str, Any], app_port: int, proxy_port: int,
                  comfy_port: int) -> Tuple[list, Dict[str, str], str]:
    """app 长驻进程命令 (node npm-cli.js run start → next start).

    env 注入 (见模块 docstring 的命名陷阱):
      PORT              app 监听端口 (Next.js 标准)
      NEXT_TELEMETRY_DISABLED  关遥测
      COMFY_BASE_URL    app 找 **proxy** 的地址 (改 proxy 端口时必须同步)
      COMFYUI_URL       app 模型选择器找真 ComfyUI 的地址 (用户改过 ComfyUI 端口时救命)
    """
    env = _base_env(paths)
    host = "0.0.0.0" if paths.get("listen_all") and _lan_password_configured(paths, env) else "127.0.0.1"
    cmd = [str(paths["node_exe"]), str(paths["npm_cli"]), "run", "start", "--", "--hostname", host]
    env["PORT"] = str(app_port)
    env["COMFY_BASE_URL"] = f"http://127.0.0.1:{int(proxy_port)}"
    env["COMFYUI_URL"] = _comfyui_url(comfy_port)
    return cmd, env, str(paths["root"])


def _lan_password_configured(paths: Dict[str, Any], env: Dict[str, str]) -> bool:
    # 用 Next 的加载规则处理 .env.local、生产环境配置及用户进程环境。
    # 使用退出状态，避免依赖 Node 的输出格式。密码不进入命令参数或日志。
    source = (
        'const mod = require.resolve("@next/env", {paths: [process.cwd()]});\n'
        'require(mod).loadEnvConfig(process.cwd(), false, {info(){}, error(){}});\n'
        'const n = (process.env.OPENJUTSU_PASSWORD || "").length;\n'
        'process.exitCode = n === 0 ? 21 : n < 12 ? 22 : 0;\n'
    )
    with TemporaryDirectory(prefix="openjutsu-lan-check-") as temp:
        probe = Path(temp).resolve() / "check-password.cjs"
        probe.write_text(source, encoding="utf-8")
        result = _run_logged([str(paths["node_exe"]), str(probe)], env, str(paths["root"]), 8)
    code = result.get("returncode")
    if code == 22:
        raise RuntimeError(tr("openjutsu_runtime.openjutsu_password_must_be_at_least"))
    if code == 21:
        return False
    if code == 0:
        return True
    winerror = result.get("winerror")
    if code is not None:
        reason = tr("openjutsu_runtime.node_exit_code", code=code)
    elif winerror is not None:
        reason = tr("openjutsu_runtime.windows_error", winerror=winerror)
    elif result.get("timed_out"):
        reason = tr("openjutsu_runtime.read_timed_out")
    else:
        reason = tr("openjutsu_runtime.child_process_failed")
    raise RuntimeError(tr("openjutsu_runtime.cannot_read_openjutsu_lan_settings", reason=reason))


def _comfyui_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


# ---------------- 依赖闸门 (start 前置, 退出码 8) ----------------

def check_deps(paths: Dict[str, Any], *, timeout: int = 8,
               check_install_state: bool = True) -> Dict[str, Any]:
    """检查 openjutsu 运行依赖. 返 {ok, missing, available} (label 为人类可读名).

    missing 任一非空 → start 拒绝 (exit 8). 三项:
      node        <包根>/node/node.exe (缺 = 包烘焙缺陷)
      proxy       .proxy-site 可导入 (python_embeded -c import 探测, 复刻
                  webui_dependencies._probe_one 的手法)
      next        node_modules/next 存在 (npm start 的本体)
    """
    missing: list = []
    available: list = []

    if _node_ready(paths):
        available.append("node")
    else:
        missing.append(f"Node/npm ({paths['node_exe'].parent})")

    if paths["proxy_site"].exists():
        if _probe_import(paths["py"], paths["proxy_site"], timeout=timeout):
            available.append("proxy")
        else:
            missing.append(tr("openjutsu_runtime.proxy_proxy_site_import_failed", value1=paths['proxy_site']))
    else:
        missing.append(tr("openjutsu_runtime.proxy_proxy_site_missing", value1=paths['proxy_site']))

    if (paths["root"] / "node_modules" / "next").exists():
        available.append("next")
    else:
        missing.append(f"next ({paths['root'] / 'node_modules' / 'next'})")

    if check_install_state and (paths["root"] / _INCOMPLETE_SETUP).exists():
        missing.append(tr("openjutsu_runtime.runtime_installation_incomplete"))

    return {"ok": not missing, "missing": missing, "available": available}


def _probe_import(py: Path, proxy_site: Path, *, timeout: int = 8) -> bool:
    inner = ("import sys; sys.path.insert(0, " + repr(str(proxy_site)) +
             "); from comfy_api_proxy.cli import main")
    try:
        r = run_hidden([str(py), "-c", inner], capture_output=True, timeout=timeout)
        return r.returncode == 0
    except Exception:
        return False


def _node_ready(paths: Dict[str, Any]) -> bool:
    return paths["node_exe"].is_file() and paths["npm_cli"].is_file()


def _progress(callback, message: str, percent: Optional[int]) -> None:
    if callback:
        try:
            callback(message, percent)
        except Exception:
            pass


def _ensure_portable_node(paths: Dict[str, Any]) -> dict:
    if _node_ready(paths):
        return {"ok": True, "log": tr("openjutsu_runtime.using_bundled_node_npm"), "error": None}

    target = paths["node_exe"].parent
    if target.is_symlink() or (target.exists() and
                              (not target.is_dir() or any(target.iterdir()))):
        return {"ok": False, "error": tr("openjutsu_runtime.node_npm_folder_incomplete_check_it", target=target)}

    url = f"https://nodejs.org/dist/v{_NODE_VERSION}/{_NODE_DIST}.zip"
    try:
        with TemporaryDirectory(prefix=".openjutsu-node-", dir=paths["pkg_root"]) as temp:
            staging = Path(temp)
            archive = staging / f"{_NODE_DIST}.zip"
            digest = hashlib.sha256()
            with urlopen(url, timeout=30) as response, archive.open("wb") as output:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    digest.update(chunk)
                    output.write(chunk)
            if digest.hexdigest() != _NODE_SHA256:
                return {"ok": False, "error": tr("openjutsu_runtime.official_node_npm_zip_failed_sha")}

            with ZipFile(archive) as bundle:
                bundle.extractall(staging)
            source = staging / _NODE_DIST
            if not (source / "node.exe").is_file() or not (
                    source / "node_modules/npm/bin/npm-cli.js").is_file():
                return {"ok": False, "error": tr("openjutsu_runtime.official_node_npm_zip_missing_executable")}
            if target.is_dir():
                target.rmdir()  # 仅允许移走空目录。
            source.rename(target)
    except (OSError, BadZipFile) as exc:
        return {"ok": False, "error": tr("openjutsu_runtime.cannot_prepare_portable_node_npm", exc=exc)}
    return {"ok": True, "log": tr("openjutsu_runtime.installed_portable_node_and_npm", _NODE_VERSION=_NODE_VERSION), "error": None}


def install_environment_error(paths: Dict[str, Any]) -> Optional[str]:
    if not (paths["pkg_root"] / "ComfyUI/main.py").is_file():
        return tr("openjutsu_runtime.comfyui_main_py_missing_check_the")
    if not paths["py"].is_file():
        return tr("openjutsu_runtime.python_unavailable_in_this_environment", value1=paths['py'])
    return None


def install(app: Any, paths: Dict[str, Any], on_progress=None, repo_url=None) -> dict:
    """安装到目标环境。先在包内临时目录构建，完成后移动到正式位置。"""
    from core.companion.installer import clone_service

    error = install_environment_error(paths)
    if error:
        return {"ok": False, "exit_code": 7, "error": error}
    target = paths["root"]
    if all((target / name).is_file() for name in _INSTALL_MARKERS):
        if check_deps(paths)["ok"] and (target / ".next/BUILD_ID").is_file():
            return {"ok": True, "already_exists": True, "error": None}
        return setup(app, paths, on_progress=on_progress)
    if target.is_symlink() or (target.exists() and
                              (not target.is_dir() or any(target.iterdir()))):
        return {"ok": False, "error": tr("openjutsu_runtime.existing_folder_does_not_contain_recognizable", target=target)}

    with TemporaryDirectory(prefix=".openjutsu-install-", dir=paths["pkg_root"]) as temp:
        root = Path(temp) / "openjutsu"

        def clone_progress(message, percent):
            _progress(on_progress, message, None if percent is None else int(percent * 0.15))

        cloned = clone_service(
            app, root, repo_url=repo_url or OPENJUTSU_UPSTREAM, entry_markers=_INSTALL_MARKERS,
            on_progress=clone_progress, logger=getattr(app, "logger", None),
            progress_prefix="[OpenJutsu]",
        )
        if not cloned["ok"]:
            return cloned
        prepared = setup(app, {**paths, "root": root, "proxy_site": root / ".proxy-site"},
                         on_progress=on_progress)
        if not prepared["ok"]:
            return prepared
        if target.is_dir():
            target.rmdir()  # 并发出现的非空目录由 rmdir 拒绝，保留其内容。
        root.rename(target)
    return {**prepared, "cloned": True, "already_exists": False}


def setup(app: Any, paths: Dict[str, Any], on_progress=None) -> dict:
    """为现有 OpenJutsu 源码准备便携运行依赖。"""
    root = paths["root"]
    error = install_environment_error(paths)
    if error:
        return {"ok": False, "exit_code": 7, "error": error}
    missing = [name for name in _INSTALL_MARKERS if not (root / name).is_file()]
    if missing:
        return {"ok": False, "exit_code": 7, "error": tr("openjutsu_runtime.openjutsu_source_missing") + ", ".join(missing)}
    return _prepare_runtime(app, paths, on_progress)


def _prepare_runtime(app: Any, paths: Dict[str, Any], on_progress=None) -> dict:
    root = paths["root"]
    marker = root / _INCOMPLETE_SETUP
    marker.touch()
    env_example = root / ".env.example"
    if env_example.is_file():
        try:
            with (root / ".env.local").open("xb") as output:
                output.write(env_example.read_bytes())
        except FileExistsError:
            pass

    steps = (
        (tr("openjutsu_runtime.prepare_portable_node_npm"), 18, lambda: _ensure_portable_node(paths)),
        (tr("openjutsu_runtime.install_web_dependencies"), 30, lambda: _npm(paths, "ci", "--include=dev", "--no-fund",
                                         timeout=900)),
        (tr("openjutsu_runtime.build_web_app"), 53, lambda: _npm_run(paths, "build", timeout=600)),
        (tr("openjutsu_runtime.install_comfy_api_proxy"), 72, lambda: _pip_target_upgrade(app, paths)),
        (tr("openjutsu_runtime.apply_proxy_patch"), 90, lambda: _rerun_patch(paths)),
    )
    logs = []
    for name, percent, run in steps:
        _progress(on_progress, f"[OpenJutsu] {name}…", percent)
        result = run()
        logs.append(f"{name}\n{result.get('log') or result.get('error') or ''}")
        if not result["ok"]:
            error = result.get("error") or tr("common.unknown_error")
            if name == tr("openjutsu_runtime.build_web_app") and "SecurityFatalError" in (result.get("log") or ""):
                error = tr("openjutsu_runtime.next_js_safety_check_stopped_the")
            return {"ok": False, "error": tr("common.failed_2", action=name, error=error), "log": "\n\n".join(logs)}

    deps = check_deps(paths, check_install_state=False)
    if not (root / ".next/BUILD_ID").is_file():
        deps["missing"].append(tr("openjutsu_runtime.build_output_next_build_id"))
    if deps["missing"]:
        return {"ok": False, "exit_code": 8, "log": "\n\n".join(logs),
                "error": tr("openjutsu_runtime.dependency_verification_failed") + "、".join(deps["missing"])}
    marker.unlink()
    _progress(on_progress, tr("openjutsu_runtime.openjutsu_runtime_ready"), 100)
    return {"ok": True, "log": "\n\n".join(logs), "error": None}


# ---------------- 更新链 (service update openjutsu) ----------------

def update(app: Any, paths: Dict[str, Any],
           on_progress: Optional[Callable[[str, int], None]] = None) -> Dict[str, Any]:
    """openjutsu 更新链. 顺序与包侧回传 §2.2 逐字一致:

      1. git fetch --depth 1 + reset --hard (fetch-by-URL, 同 pull_webui 手法)
      2. npm ci
      3. npm run build
      4. pip install --target .proxy-site --upgrade comfy-api-proxy==钉版
      5. patch_proxy.py 重跑 (find_spec 定位 + 自带幂等)

    on_progress(text, percent) 兼容 utils.pip 的回调签名 (GUI 进度对话框直接可用).
    """
    _progress(on_progress, tr("openjutsu_runtime.openjutsu_fetching_latest_code"), 5)
    git_res = _git_fetch_reset(app, paths["root"])
    if not git_res["ok"]:
        return git_res
    result = setup(app, paths, on_progress=on_progress)
    return {**result, "updated": git_res["updated"],
            "log": "\n".join((git_res["log"], result.get("log") or ""))}


def _git_fetch_reset(app: Any, root: Path) -> Dict[str, Any]:
    """fetch-by-URL + reset --hard FETCH_HEAD (不走 git pull, 规避 divergent fatal).

    updated 判定用前后 HEAD 对比 (比 pull_webui 的输出文本匹配可靠).
    代理规则与 webui 侧一致: 仅 github.com URL 套 gh-proxy 前缀, 已套过不重复.
    """
    if not (root / ".git").exists():
        return {"ok": False, "updated": False, "log": "", "error": tr("openjutsu_runtime.not_a_git_repository", root=root)}

    from core.companion.installer import _resolve_git_executable

    git = _resolve_git_executable(app) or "git"

    def _g(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
        # git 是可执行文件路径 (PATH 的 "git" 或绝对路径), 统一走同一构造
        return run_hidden([git, "-C", str(root), *args],
                          capture_output=True, text=True, errors="ignore", timeout=timeout)

    r_head0 = _g("rev-parse", "HEAD", timeout=15)
    head0 = (r_head0.stdout or "").strip()

    r_remote = _g("remote", "get-url", "origin", timeout=15)
    url = (r_remote.stdout or "").strip() or OPENJUTSU_UPSTREAM
    fetch_url = resolve_git_endpoint(app, url)

    r_fetch = _g("fetch", fetch_url, "--depth", "1", OPENJUTSU_BRANCH)
    if r_fetch.returncode != 0:
        return {"ok": False, "updated": False,
                "log": (r_fetch.stdout or "") + (r_fetch.stderr or ""),
                "error": tr("openjutsu_runtime.git_fetch_failed") + ((r_fetch.stderr or "").strip()[:400] or tr("common.unknown"))}
    r_reset = _g("reset", "--hard", "FETCH_HEAD")
    if r_reset.returncode != 0:
        return {"ok": False, "updated": False,
                "log": (r_reset.stdout or "") + (r_reset.stderr or ""),
                "error": tr("openjutsu_runtime.git_reset_failed") + ((r_reset.stderr or "").strip()[:400] or tr("common.unknown"))}

    r_head1 = _g("rev-parse", "HEAD", timeout=15)
    head1 = (r_head1.stdout or "").strip()
    return {"ok": True, "updated": bool(head0) and head0 != head1,
            "log": (r_fetch.stdout or "") + (r_reset.stdout or ""), "error": None}


def _npm(paths: Dict[str, Any], *args: str, timeout: int) -> Dict[str, Any]:
    cmd = [str(paths["node_exe"]), str(paths["npm_cli"]), *args]
    return _run_logged(cmd, _base_env(paths), str(paths["root"]), timeout)


def _npm_run(paths: Dict[str, Any], script: str, timeout: int) -> Dict[str, Any]:
    cmd = [str(paths["node_exe"]), str(paths["npm_cli"]), "run", script]
    return _run_logged(cmd, _base_env(paths), str(paths["root"]), timeout)


def _pip_target_upgrade(app: Any, paths: Dict[str, Any]) -> Dict[str, Any]:
    cmd = [str(paths["py"]), "-m", "pip", "install", "--target", str(paths["proxy_site"]),
           "--upgrade", f"comfy-api-proxy=={OPENJUTSU_PROXY_VERSION}",
           "--disable-pip-version-check", "-q"]
    env = _base_env(paths)
    env.update(mirror_env(app))
    return _run_logged(cmd, env, str(paths["root"]), timeout=600)


def _rerun_patch(paths: Dict[str, Any]) -> Dict[str, Any]:
    inner = (
        "import sys;"
        "sys.path.insert(0, " + repr(str(paths["proxy_site"])) + ");"
        "import runpy;"
        "runpy.run_path(" + repr(str(paths["root"] / "patch_proxy.py")) + ", run_name='__main__')"
    )
    cmd = [str(paths["py"]), "-c", inner]
    return _run_logged(cmd, _base_env(paths), str(paths["root"]), timeout=120)


def _run_logged(cmd: list, env: Dict[str, str], cwd: str, timeout: int) -> Dict[str, Any]:
    """运行一次性命令并返回状态、退出码与最多 8 KB 的输出。"""
    try:
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        # GUI 没有可继承的控制台 stdin。捕获 stdout/stderr 时必须提供有效的输入句柄。
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           errors="replace", cwd=cwd, env=env, timeout=timeout,
                           close_fds=True, creationflags=creationflags)
        log = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        return {"ok": r.returncode == 0, "returncode": r.returncode, "log": log[-8192:],
                "error": None if r.returncode == 0 else ((r.stderr or "").strip()[:400] or f"exit {r.returncode}")}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "log": "", "error": tr("manager.timed_out_s_alt", timeout=timeout),
                "timed_out": True}
    except OSError as e:
        return {"ok": False, "returncode": None, "log": "", "error": str(e),
                "winerror": getattr(e, "winerror", None)}
    except Exception as e:
        return {"ok": False, "returncode": None, "log": "", "error": str(e)}
