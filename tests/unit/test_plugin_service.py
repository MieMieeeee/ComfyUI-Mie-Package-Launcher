"""PluginService 单测：命令构造、env、cwd、结果映射、is_available。

不真跑 cm-cli（会动用户的 custom_nodes），mock run_hidden 验证调用形态。
"""
from pathlib import Path
from unittest.mock import patch, MagicMock

from services.plugin_service import PluginService, _cmcli_install_stage, _cmcli_update_progress


# ---- _cmcli_install_stage（cm-cli install 流式输出 → 阶段文案）----
# cm-cli 把 git/pip 子进程输出 capture（拿不到原始行），自己用 print 输出阶段文案；
# 这里锁住对 cm-cli 原生 print 的匹配（见 manager_core.gitclone_install）。

def test_cmcli_install_stage_cmcli_clone_prints():
    assert _cmcli_install_stage("Download: git clone 'https://github.com/x/y.git'") == "正在克隆 git 仓库..."
    assert _cmcli_install_stage("CLONE into 'custom_nodes/ComfyUI-Foo'") == "正在克隆 git 仓库..."


def test_cmcli_install_stage_clone_success_then_deps():
    assert _cmcli_install_stage("Installation was successful.") == "克隆完成，准备安装依赖..."
    assert _cmcli_install_stage("Install: pip packages") == "正在安装 Python 依赖..."


def test_cmcli_install_stage_install_start_url():
    # "Install: <url>" —— 开始（不能误匹配 "Install: pip packages"）
    assert _cmcli_install_stage("Install: https://github.com/x/y.git") == "开始安装..."


def test_cmcli_install_stage_fix_and_stash():
    assert _cmcli_install_stage("Try fixing: requirements.txt") == "正在修复依赖..."
    assert _cmcli_install_stage("Attempt to fixing 'requirements.txt' is done.") == "正在修复依赖..."
    assert _cmcli_install_stage("STASH: 'ComfyUI-Foo' is dirty.") == "正在处理本地改动..."


def test_cmcli_install_stage_git_pip_raw_output_not_matched():
    # git/pip 子进程的原始输出被 cm-cli capture（正常拿不到），即便漏过来也不该误匹配
    assert _cmcli_install_stage("Cloning into 'ComfyUI-Foo'...") is None
    assert _cmcli_install_stage("Collecting torch>=2.0") is None
    assert _cmcli_install_stage("Successfully installed torch") is None


def test_cmcli_install_stage_unrelated_and_empty():
    assert _cmcli_install_stage("some random cm-cli output") is None
    assert _cmcli_install_stage("") is None


def test_cmcli_install_stage_strips_crlf():
    assert _cmcli_install_stage("CLONE into 'X'\r\n") == "正在克隆 git 仓库..."



# ---- _cmcli_update_progress（cm-cli update 流式输出 → k/N 进度行）----
# cm-cli 每完成一个插件打一行 "{k}/{N} [ STATUS ]: name => result"（结果尾巴可能
# 折行）；锁住对真实输出的匹配（见用户 launcher.log 的 cm_fast update 输出）。

def test_cmcli_update_progress_matches_updated_line():
    assert _cmcli_update_progress("1/5 [  UPDATED ]: comfyui-enricos-nodes => done") ==         (1, 5, "comfyui-enricos-nodes")


def test_cmcli_update_progress_matches_skipped_with_wide_status():
    assert _cmcli_update_progress("1/1 [  SKIPPED  ]: ComfyUI-MiniMaxH3-Context-Loop => Not installed") ==         (1, 1, "ComfyUI-MiniMaxH3-Context-Loop")


def test_cmcli_update_progress_ignores_noise_lines():
    assert _cmcli_update_progress("FETCH DATA from: C:/x/custom-node-list.json [DONE]") is None
    assert _cmcli_update_progress("[ComfyUI-Manager] The ComfyRegistry cache update is still in progress.") is None
    assert _cmcli_update_progress("") is None
    assert _cmcli_update_progress("   ") is None


def test_cmcli_update_progress_rejects_invalid_counts():
    assert _cmcli_update_progress("0/5 [ UPDATED ]: foo => x") is None
    assert _cmcli_update_progress("6/5 [ UPDATED ]: foo => x") is None
    assert _cmcli_update_progress("abc/5 [ UPDATED ]: foo => x") is None


def test_cmcli_update_progress_name_without_result_tail():
    # 没带 => 结果尾巴的行也认（名字即整段）
    assert _cmcli_update_progress("2/4 [ UPDATED ]: RES4LYF") == (2, 4, "RES4LYF")


def _app():
    app = MagicMock()
    app.config = {"paths": {"comfyui_root": "E:/FF/ComfyUI_Mie",
                            "python_path": "python_embeded/python.exe"}}
    app.git_path = "git"
    return app


# ---- 搜索安装：list_registry_plugins / search_plugins / refresh_registry_index ----

def _svc_with_cnr_cache(tmp_path, nodes):
    """造 PluginService，_comfyui_dir 指向 tmp_path，里面放一个 *_nodes.json。"""
    import json as _json
    svc = PluginService(_app())
    cache = tmp_path / "user" / "__manager" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "881334633_nodes.json").write_text(_json.dumps({"nodes": nodes}), encoding="utf-8")
    svc._comfyui_dir = lambda: tmp_path
    return svc


def test_list_registry_plugins_reads_cnr_cache(tmp_path):
    nodes = [
        {"id": "comfyui-foo", "name": "ComfyUI-Foo", "repository": "https://github.com/a/foo",
         "description": "foo plugin", "author": "A", "downloads": 100, "github_stars": 10},
        {"id": "comfyui-bar", "name": "ComfyUI-Bar", "repository": "https://github.com/b/bar",
         "description": "", "author": "B"},
        {"id": "", "repository": ""},  # 无 repo，跳过
    ]
    plugins = _svc_with_cnr_cache(tmp_path, nodes).list_registry_plugins()
    assert len(plugins) == 2
    assert plugins[0]["name"] == "ComfyUI-Foo"
    assert plugins[0]["downloads"] == 100
    assert plugins[0]["source"] == "cnr"


def test_search_propagates_manager_version_metadata(tmp_path):
    svc = _svc_with_cnr_cache(tmp_path, [
        {"id": "a", "repository": "https://github.com/org/a", "latest_version": {"version": "1.3.2"}},
        {"id": "b", "repository": "https://github.com/org/b", "latest_version": {"version": "nightly"}},
        {"id": "c", "repository": "https://github.com/org/c"},
    ])
    with patch.object(svc, "_load_refreshed_custom_list", return_value=[]):
        results = svc.search_plugins("")
    assert {p["id"]: p["latest_version"] for p in results} == {"a": "1.3.2", "b": "nightly", "c": ""}


def test_streaming_install_checks_selected_channel_even_on_zero_exit(tmp_path):
    url = "https://github.com/org/Repo"
    svc = _svc_with_cnr_cache(tmp_path, [
        {"id": "my-node", "repository": url, "latest_version": {"version": "1.3.2"}},
    ])
    folder = tmp_path / "custom_nodes" / "my-node"
    folder.mkdir(parents=True)
    (folder / "__init__.py").touch()
    (folder / ".tracking").touch()
    with patch.object(svc, "_run_cmcli_streaming", return_value=_cmcli_ok()) as run:
        assert svc.install_streaming("my-node@latest")["ok"]
        assert run.call_args.args[0] == ["install", "my-node@latest"]
        assert "Nightly" in svc.install_streaming("my-node@nightly")["error"]
        (folder / ".tracking").unlink()
        (folder / ".git").mkdir()
        (folder / ".git" / "config").write_text('[remote "origin"]\nurl = ' + url)
        assert svc.install_streaming("my-node@nightly")["ok"]
        assert run.call_args.args[0] == ["install", "my-node@nightly"]
        assert "Latest" in svc.install_streaming("my-node@latest")["error"]


def test_search_plugins_empty_keyword_returns_popular(tmp_path):
    nodes = [
        {"id": "a", "name": "A", "repository": "https://github.com/x/a", "downloads": 5},
        {"id": "b", "name": "B", "repository": "https://github.com/x/b",
         "downloads": 100, "github_stars": 50},
    ]
    result = _svc_with_cnr_cache(tmp_path, nodes).search_plugins("", limit=10)
    assert result[0]["id"] == "b"   # downloads+stars 高的排前


def test_search_plugins_keyword_filter(tmp_path):
    nodes = [
        {"id": "comfyui-foo", "name": "ComfyUI-Foo", "repository": "https://github.com/a/foo",
         "description": "does foo things", "author": "Alice"},
        {"id": "comfyui-bar", "name": "ComfyUI-Bar", "repository": "https://github.com/b/bar",
         "description": "unrelated", "author": "Bob"},
    ]
    result = _svc_with_cnr_cache(tmp_path, nodes).search_plugins("foo", limit=10)
    assert len(result) == 1
    assert result[0]["id"] == "comfyui-foo"


def test_search_plugins_merge_dedup_cnr_priority(tmp_path):
    # CNR 与 legacy 同一 repository → 去重，CNR 优先
    svc = _svc_with_cnr_cache(tmp_path, [
        {"id": "cnr-foo", "name": "Foo-CNR", "repository": "https://github.com/x/foo.git"},
    ])
    svc._load_refreshed_custom_list = lambda: [{
        "id": "", "name": "Foo-Legacy", "repository": "https://github.com/x/foo",
        "description": "", "author": "", "source": "legacy",
    }]
    result = svc.search_plugins("foo", limit=10)
    assert len(result) == 1                # 去重（.git/尾部/ 大小写归一化）
    assert result[0]["id"] == "cnr-foo"    # CNR 优先


def test_normalize_repo():
    assert PluginService._normalize_repo("https://github.com/X/Foo.git") == "https://github.com/x/foo"
    assert PluginService._normalize_repo("https://github.com/X/Foo/") == "https://github.com/x/foo"
    assert PluginService._normalize_repo("") == ""


def test_refresh_registry_index_applies_ghproxy_and_writes_cache(tmp_path, monkeypatch):
    import urllib.request
    app = _app()
    app.config["proxy_settings"] = {"git_proxy_mode": "gh-proxy"}
    svc = PluginService(app)
    cache_path = tmp_path / "custom-node-list.json"
    svc._plugin_cache_path = lambda: cache_path

    captured = {}

    class _Resp:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def read(self): return b'{"custom_nodes": [{"title": "X", "reference": "https://github.com/a/x"}]}'

    def _fake_urlopen(req, timeout=30):
        captured["url"] = req.full_url
        return _Resp()

    monkeypatch.setattr(urllib.request, "urlopen", _fake_urlopen)
    res = svc.refresh_registry_index()
    assert res["ok"] is True
    assert res["count"] == 1
    assert captured["url"].startswith("https://gh-proxy.com/")   # 套了 gh-proxy
    assert cache_path.exists()                                   # 落缓存


# ---- is_available ----

def test_is_available_false_when_manager_missing():
    svc = PluginService(_app())
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch("pathlib.Path.exists", return_value=True), \
         patch.object(svc, "_cm_cli_path", return_value=None):
        assert svc.is_available() is False


def test_is_available_false_when_python_missing():
    svc = PluginService(_app())
    with patch.object(svc, "_python_exec", return_value=None), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/x/cm-cli.py")):
        assert svc.is_available() is False


def test_is_available_true_when_both_present():
    svc = PluginService(_app())
    with patch.object(svc, "_python_exec", return_value=str(Path(__file__))), \
         patch.object(svc, "_cm_cli_path", return_value=Path(__file__)):
        # Path(__file__) 真实存在，且 _python_exec 指向它 → exists() 通过
        assert svc.is_available() is True


# ---- 命令构造 / env / cwd ----

def test_run_cmcli_builds_command_with_comfyui_path_env_and_cwd():
    svc = PluginService(_app())
    captured = {}

    def fake_run_hidden(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        captured["cwd"] = kwargs.get("cwd")
        r = MagicMock()
        r.returncode = 0
        r.stdout = "done"
        r.stderr = ""
        return r

    comfy = Path("/comfy/ComfyUI")
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=comfy), \
         patch.object(svc, "_materialize_cm_fast", return_value=None), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        res = svc._run_cmcli(["update", "all"])

    assert res["returncode"] == 0 and res["error"] is None
    cmd = captured["cmd"]
    assert cmd[0] == "/py/python.exe"
    assert cmd[1].endswith("cm-cli.py")
    assert cmd[2:] == ["update", "all"]
    # COMFYUI_PATH 必须指向 ComfyUI 代码目录
    assert captured["env"]["COMFYUI_PATH"] == str(comfy)
    # cwd 必须是 cm-cli.py 所在的 Manager 目录
    assert captured["cwd"] == str(Path("/mgr/ComfyUI-Manager"))


def test_run_cmcli_prefers_wrapper_and_sets_manager_dir_env():
    """有物化包装器时：命令指向 cm_fast.py，env 带 CM_FAST_MANAGER_DIR。"""
    svc = PluginService(_app())
    captured = {}

    def fake_run_hidden(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        captured["cwd"] = kwargs.get("cwd")
        r = MagicMock()
        r.returncode = 0
        r.stdout = "done"
        r.stderr = ""
        return r

    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=Path("/out/cm_fast.py")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        res = svc._run_cmcli(["install", "foo"])

    assert res["returncode"] == 0
    assert captured["cmd"] == ["/py/python.exe", str(Path("/out/cm_fast.py")), "install", "foo"]
    assert captured["env"]["CM_FAST_MANAGER_DIR"] == str(Path("/mgr/ComfyUI-Manager"))
    assert captured["cwd"] == str(Path("/mgr/ComfyUI-Manager"))


def test_run_cmcli_exit3_falls_back_to_stock_cmcli():
    """包装器 exit 3（CNR 缓存缺失）→ 自动用原生 cm-cli 重跑一次。"""
    svc = PluginService(_app())
    calls = []

    def fake_run_hidden(cmd, **kwargs):
        calls.append(cmd[1])
        r = MagicMock()
        r.returncode = 3 if len(calls) == 1 else 0
        r.stdout = "done"
        r.stderr = ""
        return r

    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=Path("/out/cm_fast.py")), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        res = svc._run_cmcli(["install", "foo"])

    assert res["returncode"] == 0
    assert calls == [str(Path("/out/cm_fast.py")), str(Path("/mgr/ComfyUI-Manager/cm-cli.py"))]



# ---- git proxy gitconfig 物化 + 透传给 cm-cli 子进程 ----

def test_git_proxy_config_returns_none_when_mode_none(tmp_path, monkeypatch):
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "none"}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    assert svc._git_proxy_config_path() is None
    assert not (tmp_path / "launcher" / "gitconfig.proxy").exists()

def test_git_proxy_config_returns_none_for_unknown_mode(tmp_path, monkeypatch):
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "ssh-tunnel"}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    assert svc._git_proxy_config_path() is None

def test_git_proxy_config_ghproxy_mode_writes_insteadof_for_github_and_gitlab(tmp_path, monkeypatch):
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "gh-proxy"}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    cfg_path = svc._git_proxy_config_path()
    assert cfg_path is not None
    assert cfg_path == tmp_path / "launcher" / "gitconfig.proxy"
    content = cfg_path.read_text(encoding="utf-8")
    assert '[url "https://gh-proxy.com/https://github.com/"]' in content
    assert "insteadOf = https://github.com/" in content
    assert '[url "https://gh-proxy.com/https://gitlab.com/"]' in content
    assert "insteadOf = https://gitlab.com/" in content
    # SSH 形式不写（git insteadOf 不能链式 SSH→HTTPS→代理，写了反而让 SSH 用户从直连 SSH 退化成直连 HTTPS，少了代理）

def test_git_proxy_config_custom_mode_uses_user_url(tmp_path, monkeypatch):
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {
        "git_proxy_mode": "custom",
        "git_proxy_url": "https://my-proxy.example.com/proxy",
    }
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    cfg_path = svc._git_proxy_config_path()
    assert cfg_path is not None
    content = cfg_path.read_text(encoding="utf-8")
    assert '[url "https://my-proxy.example.com/proxy/https://github.com/"]' in content
    assert "https://my-proxy.example.com/proxyhttps://" not in content

def test_git_proxy_config_custom_mode_empty_url_returns_none(tmp_path, monkeypatch):
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "custom", "git_proxy_url": ""}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    assert svc._git_proxy_config_path() is None

def test_git_proxy_config_skips_rewrite_when_content_unchanged(tmp_path, monkeypatch):
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "gh-proxy"}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    p1 = svc._git_proxy_config_path()
    mtime1 = p1.stat().st_mtime_ns
    p2 = svc._git_proxy_config_path()
    assert p1 == p2
    assert p2.stat().st_mtime_ns == mtime1

def test_run_cmcli_sets_git_config_global_when_proxy_enabled(tmp_path, monkeypatch):
    """代理启用时，cm-cli 子进程 env 含 GIT_CONFIG_GLOBAL 指向 launcher/gitconfig.proxy。"""
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "gh-proxy"}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    captured = {}
    def fake_run_hidden(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        r = MagicMock()
        r.returncode = 0
        r.stdout = "ok"
        r.stderr = ""
        return r
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=None), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        svc._run_cmcli(["install", "foo"])
    env = captured["env"]
    assert env["COMFYUI_PATH"] == str(Path("/comfy/ComfyUI"))
    assert env["GIT_CONFIG_GLOBAL"] == str(tmp_path / "launcher" / "gitconfig.proxy")

def test_run_cmcli_skips_git_config_global_when_proxy_disabled():
    """proxy_settings 缺失或 mode=none 时，env 不应含 GIT_CONFIG_GLOBAL。"""
    svc = PluginService(_app())
    captured = {}
    def fake_run_hidden(cmd, **kwargs):
        captured["env"] = kwargs.get("env")
        r = MagicMock()
        r.returncode = 0
        r.stdout = "ok"
        r.stderr = ""
        return r
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=None), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        svc._run_cmcli(["install", "foo"])
    assert "GIT_CONFIG_GLOBAL" not in captured["env"]

def test_run_cmcli_streaming_sets_git_config_global_when_proxy_enabled(tmp_path, monkeypatch):
    """流式路径同样要透传 GIT_CONFIG_GLOBAL。"""
    svc = PluginService(_app())
    svc.app.config["proxy_settings"] = {"git_proxy_mode": "gh-proxy"}
    monkeypatch.setattr("services.plugin_service.PATHS.stable_project_root", lambda: tmp_path)
    captured = {}
    proc = MagicMock()
    proc.stdout = iter(["ok\n"])
    proc.wait.return_value = 0
    proc.returncode = 0
    proc.poll.return_value = 0
    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs.get("env")
        return proc
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=None), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.subprocess.Popen", side_effect=fake_popen):
        svc._run_cmcli_streaming(["install", "foo"])
    assert captured["env"]["GIT_CONFIG_GLOBAL"] == str(tmp_path / "launcher" / "gitconfig.proxy")

# ---- B6：cm_fast 包装器源缺失时必须打 warning（install/update 静默退原生
#  = 每次 ~5.5 分钟全量拉 CNR，用户日志里发生过且无任何痕迹可查）----

def test_run_cmcli_warns_when_cm_fast_missing(caplog):
    """B6：_materialize_cm_fast 返回 None → 打 warning（含 args，可检索）。"""
    import logging as _logging
    svc = PluginService(_app())
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=None), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.run_hidden") as rh:
        rh.return_value = MagicMock(returncode=0, stdout="", stderr="")
        with caplog.at_level(_logging.WARNING, logger="comfyui_launcher"):
            svc._run_cmcli(["install", "foo"])
    assert any("cm_fast" in rec.message and "install" in rec.message
               for rec in caplog.records)


def test_run_cmcli_streaming_warns_when_cm_fast_missing(caplog):
    """B6：流式路径同样要在 wrapper 缺失时打 warning。"""
    import logging as _logging
    svc = PluginService(_app())
    with patch.object(svc, "_python_exec", return_value="/py/python.exe"), \
         patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")), \
         patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")), \
         patch.object(svc, "_materialize_cm_fast", return_value=None), \
         patch("pathlib.Path.exists", return_value=True), \
         patch("services.plugin_service.subprocess.Popen") as popen:
        proc = MagicMock()
        proc.stdout = iter(["done\n"])
        proc.wait.return_value = 0
        proc.returncode = 0
        proc.poll.return_value = 0
        popen.return_value = proc
        with caplog.at_level(_logging.WARNING, logger="comfyui_launcher"):
            svc._run_cmcli_streaming(["install", "foo"])
    assert any("cm_fast" in rec.message for rec in caplog.records)


def test_run_cmcli_returns_error_when_paths_missing():
    svc = PluginService(_app())
    with patch.object(svc, "_python_exec", return_value=None), \
         patch.object(svc, "_cm_cli_path", return_value=None):
        res = svc._run_cmcli(["update", "all"])
    assert res["returncode"] == -1
    assert res["error"]


# ---- update_all / update_selected 结果映射 ----

def test_update_all_success_when_rc0():
    svc = PluginService(_app())
    with patch.object(svc, "is_available", return_value=True), \
         patch.object(svc, "_run_cmcli",
                      return_value={"returncode": 0, "stdout": "updated X", "stderr": "", "error": None}):
        res = svc.update_all()
    assert res["updated"] is True
    assert res["error"] is None
    assert "updated X" in res["log"]


def test_update_all_error_when_rc_nonzero():
    svc = PluginService(_app())
    with patch.object(svc, "is_available", return_value=True), \
         patch.object(svc, "_run_cmcli",
                      return_value={"returncode": 1, "stdout": "", "stderr": "boom", "error": None}):
        res = svc.update_all()
    assert res["updated"] is False
    assert "1" in res["error"]


def test_update_all_unavailable_when_manager_missing():
    svc = PluginService(_app())
    with patch.object(svc, "is_available", return_value=False):
        res = svc.update_all()
    assert res["updated"] is False
    assert res["error"]  # 明确提示 Manager 未安装


def test_update_selected_empty_returns_error():
    svc = PluginService(_app())
    res = svc.update_selected([])
    assert res["updated"] is False
    assert res["error"]


def test_update_selected_passes_nodes_to_cmcli():
    svc = PluginService(_app())
    seen = {}

    def fake_do_update(nodes, on_progress=None):
        seen["nodes"] = nodes
        return {"updated": True, "up_to_date": False, "log": "", "error": None}

    with patch.object(svc, "is_available", return_value=True), \
         patch.object(svc, "_do_update", side_effect=fake_do_update):
        svc.update_selected(["ComfyMath", "ComfyUI-KJNodes"])
    assert seen["nodes"] == ["ComfyMath", "ComfyUI-KJNodes"]


# ---- list_installed：逐插件枚举（per-plugin 粒度管理的基础）----

def _make_custom_nodes(tmp_path):
    """在 tmp_path/ComfyUI/custom_nodes 下造几个假插件目录。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "ComfyUI-KJNodes").mkdir()
    (cn / "ComfyUI-KJNodes" / ".git").mkdir()  # git 插件
    (cn / "plain-scripts").mkdir()  # 非 git 插件
    return cn


def test_list_installed_flags_git_vs_non_git_plugins(tmp_path):
    _make_custom_nodes(tmp_path)
    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"):
        result = svc.list_installed()
    by_name = {r["name"]: r for r in result}
    assert by_name["ComfyUI-KJNodes"]["is_git"] is True
    assert by_name["plain-scripts"]["is_git"] is False


def test_list_installed_detects_disabled_plugin_and_strips_suffix(tmp_path):
    """禁用插件 = 目录名带 .disabled 后缀：enabled=False、name 刻后缀、dir_name 保留。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "ComfyUI-KJNodes").mkdir()  # 启用
    (cn / "MieNodes.disabled").mkdir()  # 禁用
    (cn / "MieNodes.disabled" / ".git").mkdir()  # git 仍有效

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"):
        result = {r["name"]: r for r in svc.list_installed()}

    # 启用插件
    assert result["ComfyUI-KJNodes"]["enabled"] is True
    assert result["ComfyUI-KJNodes"]["dir_name"] == "ComfyUI-KJNodes"
    assert result["ComfyUI-KJNodes"]["name"] == "ComfyUI-KJNodes"
    # 禁用插件：name 刻后缀、dir_name 保留后缀、enabled=False
    assert result["MieNodes"]["enabled"] is False
    assert result["MieNodes"]["dir_name"] == "MieNodes.disabled"
    assert result["MieNodes"]["name"] == "MieNodes"


def test_list_installed_includes_commit_and_remote_for_git_plugins(tmp_path):
    _make_custom_nodes(tmp_path)
    svc = PluginService(_app())

    def fake_run_hidden(cmd, **kwargs):
        r = MagicMock()
        r.stderr = ""
        if "rev-parse" in cmd:
            r.returncode = 0
            r.stdout = "abc1234\n"
        elif "get-url" in cmd:
            r.returncode = 0
            r.stdout = "https://github.com/kijai/ComfyUI-KJNodes\n"
        elif "log" in cmd:  # local_date: git log -1 --format=%cs
            r.returncode = 0
            r.stdout = "2025-04-12\n"
        else:
            r.returncode = 0
            r.stdout = ""
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        result = svc.list_installed()
    by_name = {r["name"]: r for r in result}
    assert by_name["ComfyUI-KJNodes"]["version"] == "abc1234"
    assert by_name["ComfyUI-KJNodes"]["remote_url"] == "https://github.com/kijai/ComfyUI-KJNodes"
    assert by_name["ComfyUI-KJNodes"]["local_date"] == "2025-04-12"
    # 非 git 插件不带 version/remote/local_date
    assert by_name["plain-scripts"]["version"] == ""
    assert by_name["plain-scripts"]["remote_url"] == ""
    assert by_name["plain-scripts"]["local_date"] == ""


def test_list_installed_classifies_cnr_git_local_three_kinds(tmp_path):
    """类型三态：.git→git / 无.git 有pyproject→cnr / 都没有→local。

    CNR 插件（Manager 装的）有 pyproject.toml 但无 .git 目录，version/remote 从 pyproject 取。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    # git 插件：有 .git（version 仍优先看 pyproject 若有，否则 git hash）
    (cn / "GitPlugin" / ".git").mkdir(parents=True)
    # CNR 插件：无 .git，有 pyproject.toml 带 version + Repository
    (cn / "CnrPlugin").mkdir()
    (cn / "CnrPlugin" / "pyproject.toml").write_text(
        '[project]\nname = "CnrPlugin"\nversion = "1.2.3"\n'
        '[project.urls]\nRepository = "https://github.com/x/CnrPlugin"\n',
        encoding="utf-8")
    # 本地脚本：都没有
    (cn / "LocalScript").mkdir()

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"):
        result = {r["name"]: r for r in svc.list_installed()}

    assert result["GitPlugin"]["kind"] == "git"
    assert result["GitPlugin"]["is_git"] is True  # 向后兼容
    assert result["CnrPlugin"]["kind"] == "cnr"
    assert result["CnrPlugin"]["is_git"] is False  # CNR 无 .git，不能 git pull
    assert result["CnrPlugin"]["version"] == "1.2.3"  # 版本号来自 pyproject
    assert result["CnrPlugin"]["remote_url"] == "https://github.com/x/CnrPlugin"
    assert result["LocalScript"]["kind"] == "local"
    assert result["LocalScript"]["version"] == ""


def test_list_installed_version_prefers_pyproject_over_git_hash(tmp_path):
    """git 插件若同时有 pyproject，version 取 pyproject 版本号（比 commit hash 直观）。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Mixed" / ".git").mkdir(parents=True)
    (cn / "Mixed" / "pyproject.toml").write_text(
        '[project]\nversion = "2.0.0"\n', encoding="utf-8")

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "abc1234\n"  # git hash（应被 pyproject 版本号覆盖）
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        result = {r["name"]: r for r in svc.list_installed()}
    assert result["Mixed"]["version"] == "2.0.0"  # pyproject 优先
    assert result["Mixed"]["kind"] == "git"  # 有 .git 仍是 git
    assert result["Mixed"]["git_revision"] == "abc1234"


def test_update_snapshot_reads_fresh_head_ignoring_list_cache(tmp_path):
    root = tmp_path / "ComfyUI"
    plugin = root / "custom_nodes" / "Tela"
    (plugin / ".git").mkdir(parents=True)
    (plugin / "pyproject.toml").write_text('[project]\nversion = "0.22.0"\n', encoding="utf-8")
    (plugin.parent / "Other.disabled" / ".git").mkdir(parents=True)
    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=root), \
         patch.object(svc, "_git_short", return_value="1785c3e") as short:
        svc._git_info_cache[str(plugin)] = {"version": "stale"}
        assert svc.snapshot_versions(["Tela"]) == {"Tela": ("0.22.0", "1785c3e")}
        short.assert_called_once_with(plugin)
        assert svc.snapshot_versions() == {"Tela": ("0.22.0", "1785c3e")}


def test_list_installed_skips_caches_hidden_and_files(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "ComfyUI-KJNodes").mkdir()  # 缓存目录 —— 跳过
    (cn / "__pycache__").mkdir()  # 缓存目录 —— 跳过
    (cn / ".hidden-dir").mkdir()  # 隐藏目录 —— 跳过
    (cn / "stray.py").write_text("# 不是目录")  # 文件 —— 跳过
    (cn / "real-plugin").mkdir()

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"):
        result = svc.list_installed()
    names = {r["name"] for r in result}
    assert names == {"ComfyUI-KJNodes", "real-plugin"}


# ---- B4：.disabled/ 子目录可见性（Manager 网页端禁用的插件移进 custom_nodes/.disabled/，
# 旧 list_installed 跳过 '.' 开头目录 → 插件从启动器列表彻底消失、无法恢复）----

def test_list_installed_includes_dot_disabled_subdir_plugins(tmp_path):
    """B4：.disabled/ 子目录里的插件要出现在列表：enabled=False、可被 enable 恢复。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    (cn / "ComfyUI-KJNodes").mkdir(parents=True)
    dd = cn / ".disabled"
    # Manager 网页端禁用形态：<node_id>@<ver 下划线>（unified_disable 的命名）
    foo = dd / "ComfyUI-Foo@1_0_0"
    (foo / ".git").mkdir(parents=True)
    plain = dd / "PlainDisabled"
    plain.mkdir()

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch.object(svc, "_fill_git_info"):
        result = svc.list_installed()

    by_dir = {r["dir_name"]: r for r in result}
    assert set(by_dir) == {"ComfyUI-KJNodes", "ComfyUI-Foo@1_0_0", "PlainDisabled"}

    kj = by_dir["ComfyUI-KJNodes"]
    assert kj["enabled"] is True and kj.get("in_disabled_dir") is False

    fd = by_dir["ComfyUI-Foo@1_0_0"]
    assert fd["enabled"] is False
    assert fd["in_disabled_dir"] is True
    assert fd["name"] == "ComfyUI-Foo"  # 展示名刻掉 @ver 尾巴

    pd = by_dir["PlainDisabled"]
    assert pd["enabled"] is False
    assert pd["in_disabled_dir"] is True
    assert pd["name"] == "PlainDisabled"  # 无 @ 尾巴时展示名 = 目录名


def test_list_installed_dot_disabled_ignores_hidden_and_files(tmp_path):
    """B4：.disabled/ 子目录内部同样跳过隐藏目录与文件。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    dd = cn / ".disabled"
    (dd / "real-disabled").mkdir(parents=True)
    (dd / "__pycache__").mkdir()
    (dd / ".trasher").mkdir()
    (dd / "note.txt").write_text("x", encoding="utf-8")

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"):
        result = svc.list_installed()
    assert [r["dir_name"] for r in result] == ["real-disabled"]


# ---- force_update_selected：确认 git 仓库则 git stash + git pull（强制更新）----

def test_force_update_git_plugin_runs_stash_then_pull(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "ComfyUI-KJNodes" / ".git").mkdir(parents=True)

    svc = PluginService(_app())
    calls = []

    def fake_run_hidden(cmd, **kwargs):
        calls.append((cmd, kwargs.get("cwd")))
        r = MagicMock()
        r.returncode = 0
        r.stdout = "Already up to date." if "pull" in cmd else ""
        r.stderr = ""
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        results = svc.force_update_selected(["ComfyUI-KJNodes"])

    subcmds = [" ".join(c[0][1:]) for c in calls]  # 去掉 git 可执行路径
    cwds = [str(c[1]) for c in calls]
    assert any("stash" in s for s in subcmds)
    assert any("pull" in s for s in subcmds)
    assert all("ComfyUI-KJNodes" in c for c in cwds)  # 都在该插件目录跑
    assert results[0]["name"] == "ComfyUI-KJNodes"
    assert results[0]["ok"] is True


def test_force_update_skips_non_git_plugin(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "plain-scripts").mkdir()  # 非 git

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden") as mock_run:
        results = svc.force_update_selected(["plain-scripts"])
    assert results[0]["skipped"] is True
    assert results[0]["ok"] is False
    mock_run.assert_not_called()  # 非 git 不应跑任何 git 命令


def test_force_update_reports_failure_when_pull_fails(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "ComfyUI-KJNodes" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        if "pull" in cmd:
            r.returncode = 1
            r.stdout = ""
            r.stderr = "merge conflict"
        else:
            r.returncode = 0
            r.stdout = ""
            r.stderr = ""
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        results = svc.force_update_selected(["ComfyUI-KJNodes"])
    assert results[0]["ok"] is False
    assert "merge conflict" in results[0]["detail"]
    assert "git 代理" not in results[0]["detail"]  # 非网络错误不归类


# ---- force_update CNR 插件：install() 重装 + 版本不动抑制（issue #107）----

def _write_cnr_pyproject(pdir, version):
    (pdir / "pyproject.toml").write_text(
        f'[project]\nversion = "{version}"\n'
        f'[project.urls]\nRepository = "https://github.com/a/stub"\n',
        encoding="utf-8")


def test_force_update_cnr_plugin_reinstalls_and_reports_version_move(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    pdir = cn / "SomeCnrNode"
    pdir.mkdir()
    _write_cnr_pyproject(pdir, "1.0.0")

    svc = PluginService(_app())

    def fake_install(spec):
        assert spec == "stub-cnr-node"
        _write_cnr_pyproject(pdir, "2.0.0")  # 重装真的把包内版本带上来了
        return {"ok": True, "log": "installed", "error": None}

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch.object(svc, "_cnr_lookup",
                      return_value={"id": "stub-cnr-node", "version": "2.0.0"}), \
         patch.object(svc, "install", side_effect=fake_install) as inst:
        results = svc.force_update_selected(["SomeCnrNode"])
    inst.assert_called_once()
    assert results[0]["ok"] is True
    assert results[0]["skipped"] is False
    assert "1.0.0" in results[0]["detail"] and "2.0.0" in results[0]["detail"]


def test_force_update_cnr_version_unchanged_suppresses_outdated(tmp_path):
    """重装后包内版本没动（上游元数据不一致）→ 本会话不再重复标记「有更新」。

    issue #107：过去这类插件永远「扫描说有更新 → 建议 强制更新 → 跳过/空转」。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    pdir = cn / "StubbornNode"
    pdir.mkdir()
    _write_cnr_pyproject(pdir, "1.0.0")

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch.object(svc, "_cnr_lookup",
                      return_value={"id": "stub-node", "version": "2.0.0"}), \
         patch.object(svc, "install",
                      return_value={"ok": True, "log": "", "error": None}), \
         patch.object(svc, "_cnr_registry_map",
                      return_value={"https://github.com/a/stub": "2.0.0"}):
        results = svc.force_update_selected(["StubbornNode"])
        assert results[0]["ok"] is True
        assert "未变化" in results[0]["detail"]
        # 重装没让版本动 → outdated_plugins 不再标记，死循环终止
        assert svc.outdated_plugins(["StubbornNode"]) == []
        # registry 之后又出了更高版 → 抑制自动解除，重新提示
        with patch.object(svc, "_cnr_registry_map",
                          return_value={"https://github.com/a/stub": "3.0.0"}):
            assert svc.outdated_plugins(["StubbornNode"]) == ["StubbornNode"]


def test_force_update_cnr_without_registry_entry_skips(tmp_path):
    """registry 缓存查不到条目 → skipped（跟 local 插件同等待遇），不跑 install。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    pdir = cn / "UnknownCnr"
    pdir.mkdir()
    _write_cnr_pyproject(pdir, "1.0.0")

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch.object(svc, "_cnr_lookup", return_value=None), \
         patch.object(svc, "install") as inst:
        results = svc.force_update_selected(["UnknownCnr"])
    assert results[0]["skipped"] is True
    assert results[0]["ok"] is False
    inst.assert_not_called()


def test_force_update_git_pull_network_error_classified(tmp_path):
    """pull 失败且 stderr 是 SSL/镜像类错误 → detail 归类为网络问题（issue #107 截图）。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "NetPlugin" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        if "pull" in cmd:
            r.returncode = 1
            r.stdout = ""
            r.stderr = ("fatal: unable to access 'https://gh-proxy.com/https://github.com/x/y/': "
                        "schannel: failed to receive handshake, SSL/TLS connection failed")
        else:
            r.returncode = 0
            r.stdout = ""
            r.stderr = ""
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        results = svc.force_update_selected(["NetPlugin"])
    assert results[0]["ok"] is False
    assert "更换 git 代理" in results[0]["detail"]


# ---- cm-cli 包装：uninstall / disable / enable / install ----

def _cmcli_ok():
    return {"returncode": 0, "stdout": "done", "stderr": "", "error": None}


def test_uninstall_invokes_cmcli_uninstall(tmp_path):
    """B5：uninstall 不再跑 cm-cli（子进程要全量拉 CNR registry ~5.5 分钟且对
    只读 git pack 删不动），磁盘直连完成；_run_cmcli 必须零调用。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    with patch.object(svc, "_run_cmcli", return_value=_cmcli_ok()) as m:
        r = svc.uninstall("ComfyUI-Foo")
    m.assert_not_called()
    assert r["ok"] is True and not pdir.exists()


def test_uninstall_does_not_delete_same_prefix_siblings(tmp_path):
    """回归（数据丢失级）：卸载 Foo 不得连带删掉 .disabled/ 下的 FooBar / FooControl。

    旧实现用 `glob(f"{base}*")` 前缀匹配，卸载 Foo 会把同前缀的所有目录删掉。
    Manager 的禁用目录命名是 `<id>@<ver>`，只有 base 本身与 base@ver 属于它。
    """
    cn = tmp_path / "custom_nodes"
    cn.mkdir(parents=True)
    dd = cn / ".disabled"
    dd.mkdir()
    (dd / "Foo").mkdir()
    (dd / "Foo@1.2.3").mkdir()      # 同插件历史版本，该删
    (dd / "FooBar").mkdir()         # 无关插件，不该删
    (dd / "FooControl").mkdir()     # 无关插件，不该删

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path):
        ok, _note = svc._disk_lifecycle("uninstall", "Foo")

    assert ok is True
    assert not (dd / "Foo").exists()
    assert not (dd / "Foo@1.2.3").exists()
    assert (dd / "FooBar").exists(), "同前缀插件 FooBar 被误删了"
    assert (dd / "FooControl").exists(), "同前缀插件 FooControl 被误删了"
    # 终态核实也不能被同前缀兄弟带偏（否则会判「没删净」→ 触发二次破坏性删除）
    assert svc._lifecycle_effect_ok("uninstall", "Foo") is True


def test_lifecycle_effect_ok_uninstall_ignores_same_prefix_sibling(tmp_path):
    """只有同前缀兄弟存在时，卸载 Foo 的终态仍应算达成。"""
    cn = tmp_path / "custom_nodes"
    cn.mkdir(parents=True)
    dd = cn / ".disabled"
    dd.mkdir()
    (dd / "FooBar").mkdir()  # 与 Foo 同前缀，但 Foo 自己早被删了

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path):
        assert svc._lifecycle_effect_ok("uninstall", "Foo") is True


def test_disable_invokes_cmcli_disable(tmp_path):
    """B5：disable 同 uninstall —— 磁盘直连（rename 加后缀），不跑 cm-cli。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    with patch.object(svc, "_run_cmcli", return_value=_cmcli_ok()) as m:
        r = svc.disable("ComfyUI-Foo")
    m.assert_not_called()
    assert r["ok"] is True and (tmp_path / "custom_nodes" / "ComfyUI-Foo.disabled").exists()


def test_enable_invokes_cmcli_enable(tmp_path):
    """B5：enable 同 uninstall —— 磁盘直连（刻后缀/移回），不跑 cm-cli。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path, "ComfyUI-Foo.disabled")
    with patch.object(svc, "_run_cmcli", return_value=_cmcli_ok()) as m:
        r = svc.enable("ComfyUI-Foo.disabled")
    m.assert_not_called()
    assert r["ok"] is True and (tmp_path / "custom_nodes" / "ComfyUI-Foo").exists()


def test_install_invokes_cmcli_install_with_spec():
    svc = PluginService(_app())
    with patch.object(svc, "_run_cmcli", return_value=_cmcli_ok()) as m:
        svc.install("https://github.com/kijai/ComfyUI-KJNodes")
    m.assert_called_once_with(["install", "https://github.com/kijai/ComfyUI-KJNodes"])


def test_lifecycle_op_maps_nonzero_rc_to_error():
    """B5：目标不存在 → 磁盘执行也无法完成 → ok=False + error 说明原因。"""
    svc = PluginService(_app())
    r = svc.uninstall("NoSuchPlugin")
    assert r["ok"] is False
    assert r["error"]


# ---- outdated_plugins：正常更新后仍落后于远端的（= 失败）----

def test_outdated_plugins_detects_behind(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "MieNodes" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "remote999\tHEAD\n" if "ls-remote" in cmd else "local111\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.outdated_plugins(["MieNodes"])
    assert out == ["MieNodes"]


def test_outdated_plugins_skips_up_to_date(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Uptodate" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "same123\tHEAD\n" if "ls-remote" in cmd else "same123\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        assert svc.outdated_plugins(["Uptodate"]) == []


def test_outdated_plugins_skips_non_git_without_calling_git(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "plain").mkdir()  # 非 git

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden") as mock_run:
        assert svc.outdated_plugins(["plain"]) == []
        mock_run.assert_not_called()  # 非 git 不应查 git


# ---- outdated_plugins 并发：顺序稳定 + 进度回调完整（issue #107 后的性能改造）----

def test_outdated_plugins_preserves_input_order_under_concurrency(tmp_path):
    """git 检测并发跑，完成顺序不固定 → 返回必须按输入顺序（UI 展示稳定）。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    names = ["aaa", "bbb", "ccc", "ddd", "eee", "fff"]
    for n in names:
        (cn / n / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        # 每个插件都算落后，且 sha 由 cwd 决定（模拟不同网络往返）
        cwd = str(kwargs.get("cwd", ""))
        sha = cwd[-3:]
        r.stdout = f"{sha}remote\tHEAD\n" if "ls-remote" in cmd else f"{sha}local\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.outdated_plugins(names)
    assert out == names  # 全落后 + 顺序与输入一致


def test_outdated_plugins_reports_progress_for_every_plugin(tmp_path):
    """并发下 on_progress 仍要每个插件回调一次，且终值 = 总数（UI 进度条依赖）。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    names = ["p1", "p2", "p3", "p4"]
    for n in names:
        (cn / n / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "same\tHEAD\n" if "ls-remote" in cmd else "same\n"
        return r

    seen = []
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        svc.outdated_plugins(names, on_progress=lambda c, t, n: seen.append((c, t)))
    assert len(seen) == len(names)          # 每个插件一次
    assert max(c for c, _ in seen) == len(names)  # 终值 = 总数
    assert all(t == len(names) for _, t in seen)  # total 恒定


def test_outdated_plugins_treats_unreachable_remote_as_not_outdated(tmp_path):
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Offline" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.stderr = ""
        if "ls-remote" in cmd:
            r.returncode = 1  # 无网 / 取不到远端
            r.stdout = ""
        else:
            r.returncode = 0
            r.stdout = "local111\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        assert svc.outdated_plugins(["Offline"]) == []  # 取不到远端，不误报落后


def test_outdated_plugins_reports_unreachable_remotely(tmp_path):
    """连不上远端的插件要填进 unreachable，让 UI 能提示「未能检查」。

    代理/网络故障时静默当成「不落后」会让用户误以为所有插件都最新（review H3）。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Offline" / ".git").mkdir(parents=True)
    (cn / "Uptodate" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.stderr = ""
        if "ls-remote" in cmd and "Offline" in str(kwargs.get("cwd", "")):
            r.returncode = 1   # 该插件连不上远端
            r.stdout = ""
        else:
            r.returncode = 0
            r.stdout = "same\tHEAD\n" if "ls-remote" in cmd else "same\n"
        return r

    unreachable = []
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.outdated_plugins(["Offline", "Uptodate"], unreachable=unreachable)
    assert out == []              # 两个都不算有更新
    assert unreachable == ["Offline"]  # 但 Offline 要被如实回报


def test_git_commands_receive_proxy_env(tmp_path):
    """回归：启动器自己跑的 git（ls-remote 等）必须带上代理配置 env。

    代理原先只透给 cm-cli 子进程，导致「检查更新」的 ls-remote 直连 github 失败 →
    误报「所有插件均为最新」，而同一时刻走 cm-cli 的「更新全部」却成功（review H3）。
    """
    svc = PluginService(_app())
    cfg = tmp_path / "proxy.gitconfig"
    captured = {}

    def fake_run_hidden(cmd, **kwargs):
        captured.update(kwargs)
        r = MagicMock()
        r.returncode = 0
        r.stdout = "abc\n"
        r.stderr = ""
        return r

    with patch.object(svc, "_git_proxy_config_path", return_value=cfg), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        svc._git_out(["rev-parse", "HEAD"], tmp_path)

    assert "env" in captured, "_git_out 必须传 env"
    assert captured["env"].get("GIT_CONFIG_GLOBAL") == str(cfg)


# ---- check_updates：批量查全部已装插件（UI「检查更新」按钮 / CLI check-updates 共用）----

def test_check_updates_returns_dir_names_of_outdated_plugins(tmp_path):
    """check_updates = list_installed().dir_name 全传给 outdated_plugins。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Behind" / ".git").mkdir(parents=True)  # 落后
    (cn / "Current" / ".git").mkdir(parents=True)  # 最新

    svc = PluginService(_app())

    # outdated_plugins 走真实 git：Behind 落后、Current 最新
    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        cwd = str(kwargs.get("cwd", ""))
        if "ls-remote" in cmd:
            r.stdout = "remote999\tHEAD\n"  # 远端统一 remote999
        else:  # rev-parse HEAD
            r.stdout = "local111\n" if "Behind" in cwd else "remote999\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.check_updates()
    assert out == ["Behind"]


def test_check_updates_cancels_pending_git_queries(tmp_path, monkeypatch):
    from concurrent.futures import CancelledError
    from threading import Event

    import pytest

    comfy = tmp_path / "ComfyUI"
    for name in ("A", "B", "C"):
        (comfy / "custom_nodes" / name / ".git").mkdir(parents=True)
    service = PluginService(_app())
    cancel_event = Event()
    remotes = []
    progress = []

    def fake_git(cmd, **kwargs):
        if "ls-remote" in cmd:
            assert kwargs["cancel_event"] is cancel_event
            remotes.append(Path(kwargs["cwd"]).name)
            cancel_event.set()
            raise CancelledError
        return MagicMock(returncode=0, stdout="local123\n")

    monkeypatch.setattr(service, "_comfyui_dir", lambda: comfy)
    monkeypatch.setattr("services.plugin_service._OUTDATED_MAX_WORKERS", 1)
    monkeypatch.setattr("services.plugin_service.run_hidden", fake_git)
    with pytest.raises(CancelledError):
        service.check_updates(cancel_event=cancel_event, on_progress=lambda *args: progress.append(args))
    assert remotes == ["A"]
    assert progress == []


def test_check_updates_stops_an_active_git_process_tree(tmp_path, monkeypatch):
    import sys
    import time
    from concurrent.futures import CancelledError, ThreadPoolExecutor
    from threading import Event

    import psutil
    import pytest

    from utils.common import run_hidden

    if sys.platform != "win32":
        pytest.skip("Verifies Windows Git process-tree termination")
    comfy = tmp_path / "ComfyUI"
    (comfy / "custom_nodes" / "SlowRepo" / ".git").mkdir(parents=True)
    service = PluginService(_app())
    cancel_event = Event()
    pids_file = tmp_path / "git-pids.txt"
    slow_git = tmp_path / "slow_git.py"
    slow_git.write_text(
        "import os, subprocess, sys\n"
        "from pathlib import Path\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'])\n"
        "Path(sys.argv[1]).write_text(f'{os.getpid()} {child.pid}')\n"
        "child.wait()\n",
        encoding="utf-8",
    )

    def git(cmd, **kwargs):
        if "ls-remote" in cmd:
            return run_hidden([sys.executable, str(slow_git), str(pids_file)], **kwargs)
        return MagicMock(returncode=0, stdout="local123\n")

    monkeypatch.setattr(service, "_comfyui_dir", lambda: comfy)
    monkeypatch.setattr("services.plugin_service.run_hidden", git)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(service.check_updates, cancel_event=cancel_event)
        try:
            deadline = time.monotonic() + 5
            pids = []
            while time.monotonic() < deadline:
                if pids_file.exists():
                    pids = list(map(int, pids_file.read_text().split()))
                    if len(pids) == 2:
                        break
                time.sleep(0.02)
            assert len(pids) == 2
            assert all(psutil.pid_exists(pid) for pid in pids)
        finally:
            cancel_event.set()
        with pytest.raises(CancelledError):
            future.result(timeout=5)
        assert not any(psutil.pid_exists(pid) for pid in pids)


def test_check_updates_includes_disabled_dir_names(tmp_path):
    """禁用插件目录名带 .disabled，check_updates 用 dir_name 仍能拼对路径。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "MieNodes.disabled" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "remote999\tHEAD\n" if "ls-remote" in cmd else "local111\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.check_updates()
    assert out == ["MieNodes.disabled"]


# ---- remote_dates：检查更新后对落后插件取远端 commit 日期 ----

def test_remote_dates_returns_origin_head_commit_date(tmp_path):
    """remote_dates 对每个 git 插件跑 git log -1 origin/HEAD，{dir_name: YYYY-MM-DD}。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Behind" / ".git").mkdir(parents=True)
    (cn / "NoRef" / ".git").mkdir(parents=True)  # origin/HEAD 未 fetch，取不到

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        cwd = str(kwargs.get("cwd", ""))
        if "Behind" in cwd:
            r.stdout = "2025-06-01\n"
        else:  # NoRef：git log origin/HEAD 失败
            r.returncode = 128
            r.stdout = ""
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.remote_dates(["Behind", "NoRef"])
    # Behind 有远端日期；NoRef 取不到不进结果
    assert out == {"Behind": "2025-06-01"}


def test_remote_dates_skips_non_git_plugins(tmp_path):
    """非 git 插件不查（无 .git 目录），不进结果。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "plain").mkdir()  # 非 git

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden") as mock_run:
        assert svc.remote_dates(["plain"]) == {}
    mock_run.assert_not_called()


def test_remote_dates_include_all_git_covers_every_git_plugin(tmp_path):
    """include_all_git=True：把所有已装 git 插件的远端日期都带上（不只 outdated）。

    UI 的「远端日期」列要整表可见，否则更新完唯一可更新的插件后整列全是 —。
    CNR/local 插件不在其中（它们没有远端 commit 日期，names 里给了才算）。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Behind" / ".git").mkdir(parents=True)
    (cn / "UpToDate" / ".git").mkdir(parents=True)
    (cn / "CnrOne").mkdir()  # 非 git

    svc = PluginService(_app())
    calls = []

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        cwd = str(kwargs.get("cwd", ""))
        calls.append(cwd)
        r.stdout = "2025-06-01\n" if "Behind" in cwd else "2025-05-20\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.remote_dates(["Behind"], include_all_git=True)

    assert out == {"Behind": "2025-06-01", "UpToDate": "2025-05-20"}, f"整表日期不全: {out}"
    assert not any("CnrOne" in c for c in calls), "非 git 插件不该被查（除非在 names 里）"


def test_remote_dates_include_all_git_does_not_duplicate(tmp_path):
    """names 里的 git 插件不该被查两遍（重复 git log + dict 覆盖无意义）。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Behind" / ".git").mkdir(parents=True)

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "2025-06-01\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake) as mock_run:
        out = svc.remote_dates(["Behind"], include_all_git=True)

    # 只数「取远端日期」那条命令（list_installed 自己那几条 git 信息不在此列）
    date_calls = [c for c in mock_run.call_args_list
                  if "origin/HEAD" in " ".join(c.args[0])]
    assert out == {"Behind": "2025-06-01"}
    assert len(date_calls) == 1, f"同一插件取了 {len(date_calls)} 次远端日期"


# ---- CNR 更新检测：读 registry 缓存（nodes.json），按 repo URL 匹配，语义版本比较 ----

def _make_cnr_plugin(cn, name, version, repo):
    """造一个 CNR 插件：有 pyproject.toml，无 .git。"""
    d = cn / name
    d.mkdir(parents=True)
    (d / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n'
        f'[project.urls]\nRepository = "{repo}"\n', encoding="utf-8")
    return d


def _make_nodes_cache(comfy_dir, repo_versions: dict):
    """造一个 Manager nodes.json 缓存：{repo_url: latest_version}。"""
    cache_dir = comfy_dir / "user" / "__manager" / "cache"
    cache_dir.mkdir(parents=True)
    nodes = []
    for repo, ver in repo_versions.items():
        nodes.append({"id": repo.split("/")[-1], "repository": repo,
                      "latest_version": {"version": ver}})
    import json
    (cache_dir / "12345_nodes.json").write_text(
        json.dumps({"nodes": nodes}), encoding="utf-8")


def test_outdated_plugins_detects_cnr_version_behind(tmp_path):
    """CNR 插件本地版本 < registry 最新版 → 报告 outdated（语义版本比较）。"""
    comfy = tmp_path / "ComfyUI"
    cn = comfy / "custom_nodes"
    cn.mkdir(parents=True)
    _make_cnr_plugin(cn, "ComfyUI-GGUF", "1.1.0", "https://github.com/city96/ComfyUI-GGUF")
    _make_cnr_plugin(cn, "UpToDate", "2.0.0", "https://github.com/x/UpToDate")
    _make_nodes_cache(comfy, {
        "https://github.com/city96/ComfyUI-GGUF": "1.1.10",  # 1.1.0 < 1.1.10 → outdated
        "https://github.com/x/UpToDate": "2.0.0",            # 相等 → 不 outdated
    })

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=comfy), \
         patch("services.plugin_service.run_hidden") as mock_git:  # CNR 不调 git
        out = svc.outdated_plugins(["ComfyUI-GGUF", "UpToDate"])
    assert out == ["ComfyUI-GGUF"]
    mock_git.assert_not_called()  # CNR 检测走 registry，不跑 git


def test_outdated_plugins_cnr_repo_url_trailing_slash_tolerant(tmp_path):
    """repo URL 末尾斜杠容错（pyproject 可能带/不带 trailing slash）。"""
    comfy = tmp_path / "ComfyUI"
    cn = comfy / "custom_nodes"
    cn.mkdir(parents=True)
    # pyproject 带 trailing slash，registry 不带
    _make_cnr_plugin(cn, "P", "1.0.0", "https://github.com/x/P/")
    _make_nodes_cache(comfy, {"https://github.com/x/P": "1.2.0"})

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=comfy):
        assert svc.outdated_plugins(["P"]) == ["P"]


def test_outdated_plugins_cnr_no_registry_cache_skips(tmp_path):
    """registry 缓存不存在 → CNR 插件无法判断，不当 outdated（优雅降级）。"""
    comfy = tmp_path / "ComfyUI"
    cn = comfy / "custom_nodes"
    cn.mkdir(parents=True)
    _make_cnr_plugin(cn, "P", "1.0.0", "https://github.com/x/P")
    # 不造 nodes.json

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=comfy):
        assert svc.outdated_plugins(["P"]) == []


def test_outdated_plugins_mixed_git_and_cnr(tmp_path):
    """git 插件（ls-remote 落后）+ CNR 插件（版本落后）都能被检出。"""
    comfy = tmp_path / "ComfyUI"
    cn = comfy / "custom_nodes"
    cn.mkdir(parents=True)
    # git 插件
    (cn / "GitBehind" / ".git").mkdir(parents=True)
    # CNR 插件
    _make_cnr_plugin(cn, "CnrBehind", "1.0.0", "https://github.com/x/CnrBehind")
    _make_nodes_cache(comfy, {"https://github.com/x/CnrBehind": "2.0.0"})

    svc = PluginService(_app())

    def fake(cmd, **kwargs):
        r = MagicMock()
        r.returncode = 0
        r.stderr = ""
        r.stdout = "remote999\tHEAD\n" if "ls-remote" in cmd else "local111\n"
        return r

    with patch.object(svc, "_comfyui_dir", return_value=comfy), \
         patch("services.plugin_service.run_hidden", side_effect=fake):
        out = svc.outdated_plugins(["GitBehind", "CnrBehind"])
    assert set(out) == {"GitBehind", "CnrBehind"}


def test_remote_dates_returns_cnr_latest_version(tmp_path):
    """remote_dates 对 CNR 插件返回 registry 最新版本号（git 插件仍返回日期）。"""
    comfy = tmp_path / "ComfyUI"
    cn = comfy / "custom_nodes"
    cn.mkdir(parents=True)
    _make_cnr_plugin(cn, "CnrP", "1.0.0", "https://github.com/x/CnrP")
    _make_nodes_cache(comfy, {"https://github.com/x/CnrP": "1.5.0"})

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=comfy):
        out = svc.remote_dates(["CnrP"])
    assert out == {"CnrP": "1.5.0"}  # 远端列对 CNR 显示版本号


def test_parse_version_semantic_comparison():
    """_parse_version 语义版本比较：1.2.10 > 1.2.9，2.0 > 1.99。"""
    from services.plugin_service import _parse_version
    assert _parse_version("1.2.10") > _parse_version("1.2.9")
    assert _parse_version("2.0") > _parse_version("1.99")
    assert _parse_version("1.0.0") > _parse_version("")  # 空串最小
    assert _parse_version("1.0.0") > _parse_version("nightly")  # nightly 当 0.0.0


# ---- _fill_git_info 并行回填（list_installed 第二遍，收编自手写串行循环）----

def test_list_installed_parallel_fill_writes_each_repo_to_its_own_index(tmp_path):
    """多个 git 仓库并行回填：每条 git 结果必须落到自己对应的插件上，不能串味。

    覆盖并行化的核心风险——竞态写错下标。用「每个仓库返回不同 commit/remote/date」
    的 fake，验证最终 results 里每个插件的字段和它的目录名一一对应。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    for name in ("PluginA", "PluginB", "PluginC"):
        (cn / name).mkdir()
        (cn / name / ".git").mkdir()

    svc = PluginService(_app())

    def fake_run_hidden(cmd, **kwargs):
        cwd = str(kwargs.get("cwd", ""))
        # 据被操作目录返回对应内容，保证并行下也不会混淆
        if "PluginA" in cwd:
            tag, remote, date = "aaa1111", "https://github.com/x/PluginA", "2025-01-01"
        elif "PluginB" in cwd:
            tag, remote, date = "bbb2222", "https://github.com/x/PluginB", "2025-02-02"
        else:
            tag, remote, date = "ccc3333", "https://github.com/x/PluginC", "2025-03-03"
        r = MagicMock()
        r.stderr = ""
        r.returncode = 0
        if "rev-parse" in cmd:
            r.stdout = tag + "\n"
        elif "get-url" in cmd:
            r.stdout = remote + "\n"
        elif "log" in cmd:
            r.stdout = date + "\n"
        else:
            r.stdout = ""
        return r

    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        result = {r["name"]: r for r in svc.list_installed()}

    assert result["PluginA"]["version"] == "aaa1111"
    assert result["PluginA"]["remote_url"] == "https://github.com/x/PluginA"
    assert result["PluginA"]["local_date"] == "2025-01-01"
    assert result["PluginB"]["version"] == "bbb2222"
    assert result["PluginB"]["local_date"] == "2025-02-02"
    assert result["PluginC"]["version"] == "ccc3333"
    assert result["PluginC"]["local_date"] == "2025-03-03"


def test_fill_git_info_falls_back_to_serial_on_executor_failure(tmp_path):
    """_fill_git_info 的 ThreadPoolExecutor 整体异常时回退串行，保证返回结构完整。

    让 ThreadPoolExecutor 构造抛异常（模拟极罕见的资源耗尽），验证回退路径仍逐个填好。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "Solo").mkdir()
    (cn / "Solo" / ".git").mkdir()

    svc = PluginService(_app())

    def fake_run_hidden(cmd, **kwargs):
        r = MagicMock()
        r.stderr = ""
        r.returncode = 0
        if "rev-parse" in cmd:
            r.stdout = "solo0000\n"
        elif "get-url" in cmd:
            r.stdout = "https://github.com/x/Solo\n"
        elif "log" in cmd:
            r.stdout = "2025-05-05\n"
        else:
            r.stdout = ""
        return r

    results = [{"name": "Solo", "version": "", "remote_url": "", "local_date": ""}]
    pending = [(0, cn / "Solo")]
    with patch("services.plugin_service.concurrent.futures.ThreadPoolExecutor",
               side_effect=RuntimeError("no resources")), \
         patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        svc._fill_git_info(results, pending)

    assert results[0]["version"] == "solo0000"
    assert results[0]["remote_url"] == "https://github.com/x/Solo"
    assert results[0]["local_date"] == "2025-05-05"


def test_fill_git_info_noop_when_no_git_plugins():
    """无 git 仓库时 _fill_git_info 直接返回，不建线程池。"""
    svc = PluginService(_app())
    results = [{"name": "plain", "version": "", "remote_url": "", "local_date": ""}]
    svc._fill_git_info(results, [])  # 不抛、不改
    assert results[0]["version"] == ""



# ---- _run_cmcli_streaming 清理回归（096bc2a 曾引入 active_procs NameError）----

class _FakeProc:
    """Popen 替身：输出两行后正常退出（正常完成路径）。"""

    def __init__(self):
        self.pid = 424242
        self.returncode = 0
        self.stdout = iter(["Install: https://github.com/x/y\n",
                            "Installation was successful.\n"])

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0


def test_run_cmcli_streaming_normal_path_cleans_up_without_nameerror():
    """回归：正常完成路径必须清掉 _active_streaming_procs 且不抛 NameError。

    096bc2a 曾把清理写成未定义的局部名 active_procs（901/913/916 三处），
    导致每次流式安装完成后必抛 NameError → UI 误报"安装失败"。
    """
    svc = PluginService(_app())
    import sys as _sys
    svc._python_exec = lambda: _sys.executable
    svc._cm_cli_path = lambda: Path(__file__)

    with patch("services.plugin_service.subprocess.Popen", return_value=_FakeProc()):
        res = svc._run_cmcli_streaming(["install", "x"])

    assert res["returncode"] == 0
    assert res["error"] is None
    assert "Installation was successful" in res["stdout"]
    # cmd_id 已从活跃映射清掉
    assert not getattr(svc, "_active_streaming_procs", {1: 1})


# ---- Manager HTTP 队列 API 分发 ----

class _FakeHttp:
    """_http_json 替身：按 (method, path) 返回预设 (status, data)。可记录 POST body。"""

    def __init__(self, routes):
        self.routes = routes          # {(method, path): (status, data) | callable}
        self.posts = []               # [(path, body)]
        self.gets = []

    def __call__(self, method, path, body=None, timeout=5.0):
        if method == "POST":
            self.posts.append((path, body))
        else:
            self.gets.append(path)
        hit = self.routes.get((method, path))
        if callable(hit):
            hit = hit(body)
        status, data = hit if hit else (404, {})
        return status, data, None


def _svc_for_api(tmp_path=None):
    svc = PluginService(_app())
    svc.app.custom_port.get.return_value = "8188"
    if tmp_path is not None:
        svc._comfyui_dir = lambda: tmp_path
    return svc


def _api_route_installed(extra=None):
    """「Manager 在跑且队列空闲」的默认路由表；各操作 POST 默认 200。

    queue/start 是 GET-only 路由（Manager 3.39.2 glob/manager_server.py:1314
    `@routes.get`）——POST 必 405，此处按真实服务端行为模拟。
    """
    routes = {
        ("GET", "/manager/version"): (200, "V3.41"),
        ("GET", "/manager/queue/status"): (200, {"is_processing": False,
                                                 "total_count": 0, "done_count": 0}),
        ("GET", "/manager/queue/start"): (200, None),
        ("POST", "/manager/queue/install"): (200, None),
        ("POST", "/manager/queue/uninstall"): (200, None),
        ("POST", "/manager/queue/disable"): (200, None),
        ("POST", "/manager/queue/update"): (200, None),
        ("POST", "/manager/queue/update_all"): (200, None),
    }
    routes.update(extra or {})
    return routes


def test_api_run_queue_busy_returns_none(tmp_path):
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp({("GET", "/manager/version"): (200, "V3.41"),
                      ("GET", "/manager/queue/status"):
                          (200, {"is_processing": True})})
    with patch.object(svc, "_http_json", fake):
        assert svc._api_run_queue([("/manager/queue/install", {"id": "x"})]) is None
    assert fake.posts == []  # 队列忙绝不 POST


def test_api_run_queue_post_rejected_returns_none(tmp_path):
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp(_api_route_installed(
        extra={("POST", "/manager/queue/install"): (404, "not found")}))
    with patch.object(svc, "_http_json", fake):
        assert svc._api_run_queue([("/manager/queue/install", {"id": "x"})]) is None


def test_api_run_queue_probe_unavailable_returns_none(tmp_path):
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp({("GET", "/manager/version"): (0, None)})
    with patch.object(svc, "_http_json", fake):
        assert svc._api_run_queue([("/manager/queue/install", {"id": "x"})]) is None


# ---- queue/start 用 GET（Manager 3.39.2 该路由 GET-only，POST 必 405）----

def _api_route_for_start(start_get=(200, None), start_post=(201, None)):
    """operation POST 200 + 队列空闲 + 可配置 start 路由（GET/POST 各自状态码）。"""
    routes = _api_route_installed()
    del routes[("GET", "/manager/queue/start")]
    routes[("GET", "/manager/queue/start")] = start_get
    if start_post is not None:
        routes[("POST", "/manager/queue/start")] = start_post
    return routes


def test_api_run_queue_starts_queue_with_get_not_post(tmp_path):
    """B1：服务端 queue/start 是 GET-only；用 GET 成功后不得再发 POST（原实现 POST 必 405）。"""
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp(_api_route_for_start(start_get=(200, None)))
    with patch.object(svc, "_http_json", fake):
        res = svc._api_run_queue([("/manager/queue/uninstall", {"id": "x"})])
    assert res is not None and res["ok"] is True
    assert "/manager/queue/start" in fake.gets
    assert all(p != "/manager/queue/start" for p, _ in fake.posts)


def test_api_run_queue_get_start_405_falls_back_to_post(tmp_path):
    """B1 兼容：若未来 Manager 改成 POST-only（GET 405），回退 POST 一次。"""
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp(_api_route_for_start(start_get=(405, "Method Not Allowed"),
                                          start_post=(200, None)))
    with patch.object(svc, "_http_json", fake):
        res = svc._api_run_queue([("/manager/queue/uninstall", {"id": "x"})])
    assert res is not None and res["ok"] is True
    assert any(p == "/manager/queue/start" for p, _ in fake.posts)


def test_api_run_queue_start_all_methods_fail_reports_error(tmp_path):
    """B1：GET/POST 都不通时按失败返回（状态码写进 error），不再误报成功。"""
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp(_api_route_for_start(start_get=(405, "Method Not Allowed"),
                                          start_post=(405, "Method Not Allowed")))
    with patch.object(svc, "_http_json", fake):
        res = svc._api_run_queue([("/manager/queue/uninstall", {"id": "x"})])
    assert res is not None and res["ok"] is False
    assert "405" in res["error"]


def test_api_try_lifecycle_cnr_tracking_identity(tmp_path):
    svc = _svc_for_api(tmp_path)
    pdir = tmp_path / "custom_nodes" / "ComfyUI-Foo"
    (pdir / ".tracking").mkdir(parents=True)
    (pdir / ".git").mkdir()
    (pdir / ".git" / ".cnr-id").write_text("comfyui-foo", encoding="utf-8")
    (pdir / "pyproject.toml").write_text(
        '[project]\nname = "foo"\nversion = "2.1.0"\n', encoding="utf-8")

    fake = _FakeHttp(_api_route_installed())
    with patch.object(svc, "_http_json", fake), \
         patch.object(svc, "_evict_git_info_cache") as evict:
        res = svc._api_try_lifecycle("uninstall", "ComfyUI-Foo")

    assert res["ok"] is True
    path, body = fake.posts[0]
    assert path == "/manager/queue/uninstall"
    assert body["id"] == "comfyui-foo" and body["version"] == "2.1.0"
    evict.assert_called_once_with("ComfyUI-Foo")


def test_api_try_lifecycle_unknown_git_identity(tmp_path):
    svc = _svc_for_api(tmp_path)  # 无 registry 缓存 → url 不命中 → unknown
    pdir = tmp_path / "custom_nodes" / "ComfyUI-Bar"
    (pdir / ".git").mkdir(parents=True)
    (pdir / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = https://github.com/b/bar.git\n', encoding="utf-8")

    fake = _FakeHttp(_api_route_installed())
    with patch.object(svc, "_http_json", fake):
        res = svc._api_try_lifecycle("disable", "ComfyUI-Bar")

    assert res["ok"] is True
    path, body = fake.posts[0]
    assert path == "/manager/queue/disable"
    assert body["version"] == "unknown"
    assert body["files"] == ["https://github.com/b/bar.git"]


def test_api_try_lifecycle_no_identity_returns_none(tmp_path):
    svc = _svc_for_api(tmp_path)
    (tmp_path / "custom_nodes" / "Plain").mkdir(parents=True)  # 无 .git 无 tracking
    fake = _FakeHttp({})
    with patch.object(svc, "_http_json", fake):
        assert svc._api_try_lifecycle("uninstall", "Plain") is None
    assert fake.posts == []


def test_lifecycle_uninstall_uses_api_when_available(tmp_path):
    """公开方法 _lifecycle：uninstall 先走 API；API 真把目录删了才不跑 cm-cli。

    fake API 的 uninstall 路由带副作用（删目录），模拟服务端真执行；
    若 API 只报 ok 而目录还在（服务端 skip 假成功），见
    test_lifecycle_api_ok_but_no_effect_falls_back_to_cmcli。
    """
    svc = _svc_for_api(tmp_path)
    pdir = tmp_path / "custom_nodes" / "ComfyUI-Foo"
    (pdir / ".tracking").mkdir(parents=True)
    (pdir / ".git").mkdir()
    (pdir / ".git" / ".cnr-id").write_text("comfyui-foo", encoding="utf-8")
    (pdir / "pyproject.toml").write_text('[project]\nversion = "2.1.0"\n', encoding="utf-8")

    def _real_uninstall(body):
        import shutil
        shutil.rmtree(pdir)
        return (200, None)

    routes = _api_route_installed()
    routes[("POST", "/manager/queue/uninstall")] = _real_uninstall
    fake = _FakeHttp(routes)
    with patch.object(svc, "_http_json", fake), \
         patch.object(svc, "_run_cmcli") as run_cmcli:
        res = svc.uninstall("ComfyUI-Foo")

    assert res["ok"] is True
    run_cmcli.assert_not_called()


# ---- B2：lifecycle 假成功治理（终态核实）+ target 规范化 ----
# cm-cli 对「Manager 不认识目录名」的插件输出 SKIPPED: Not installed 但退出码 0，
# 旧实现只看退出码 → 弹「已卸载」实际一个字节没动。修复：操作后核实磁盘终态。

def _svc_with_plugin_dir(tmp_path, name="ComfyUI-Foo"):
    """PluginService + tmp custom_nodes/<name> 目录（含假 .git，模拟 git 插件）。"""
    svc = PluginService(_app())
    svc._comfyui_dir = lambda: tmp_path
    pdir = tmp_path / "custom_nodes" / name
    (pdir / ".git").mkdir(parents=True)
    return svc, pdir


def test_lifecycle_uninstall_success_verifies_dir_gone(tmp_path):
    """B5：uninstall 直接删目录（不经 cm-cli），终态达成 → ok=True。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    with patch.object(svc, "_run_cmcli") as m:
        r = svc.uninstall("ComfyUI-Foo")
    m.assert_not_called()
    assert r["ok"] is True and not pdir.exists()


def test_lifecycle_uninstall_disabled_suffix_target_normalized(tmp_path):
    """B5：卸载目标带 .disabled 后缀 → 磁盘执行覆盖后缀目录（.disabled/ 子目录同样）。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path, "ComfyUI-Foo.disabled")
    r = svc.uninstall("ComfyUI-Foo.disabled")
    assert r["ok"] is True and not pdir.exists()


def test_lifecycle_api_ok_but_no_effect_falls_back_to_disk(tmp_path):
    """B5：API 报 ok=True 但目录还在（服务端 skip 假成功 / 队列没执行）→ 磁盘直连完成。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    (pdir / ".tracking").mkdir()
    (pdir / ".git" / ".cnr-id").write_text("comfyui-foo", encoding="utf-8")
    (pdir / "pyproject.toml").write_text('[project]\nversion = "2.1.0"\n', encoding="utf-8")

    fake = _FakeHttp(_api_route_installed())  # API 全 200 但什么都没做
    with patch.object(svc, "_http_json", fake), \
         patch.object(svc, "_run_cmcli") as m:
        r = svc.uninstall("ComfyUI-Foo")

    assert r["ok"] is True and not pdir.exists()
    m.assert_not_called()


# ---- B3/B5：磁盘执行（uninstall/disable/enable 的主路径，不经 cm-cli）----
# Manager unified_uninstall/unified_disable 的语义就是 rmtree / 移动目录（无 pip
# 卸载），cm-cli 子进程除了多付一次 CNR registry 全量拉取（Windows ~5.5 分钟）
# 且对只读 git pack 删不动（标「重启后删除」）外没有任何增量价值。B5 起
# uninstall/disable/enable = API（ComfyUI 在跑时）→ 启动器磁盘直连。
# 后缀禁用是 ComfyUI 原生机制且 Manager from_fullpath 同样识别。

def test_lifecycle_uninstall_disk_executes_directly(tmp_path):
    """B5：uninstall 直接 rmtree，ok=True + log 说明启动器执行。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    r = svc.uninstall("ComfyUI-Foo")
    assert r["ok"] is True
    assert not pdir.exists()
    assert "启动器" in r["log"]


def test_lifecycle_uninstall_disk_handles_readonly_git_pack(tmp_path):
    """B3：目录里有只读文件（git pack .idx/.pack 的 Windows 常态）也能删。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    pack = pdir / ".git" / "objects" / "pack"
    pack.mkdir(parents=True)
    ro = pack / "pack-abc.idx"
    ro.write_text("x", encoding="utf-8")
    import os, stat
    os.chmod(ro, stat.S_IREAD)
    r = svc.uninstall("ComfyUI-Foo")
    assert r["ok"] is True and not pdir.exists()


def test_lifecycle_uninstall_disk_removes_dot_disabled_entries(tmp_path):
    """B3：目标只存在于 .disabled/ 子目录（Manager 网页端禁用形态）也能卸载。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    import shutil
    dd = tmp_path / "custom_nodes" / ".disabled"
    dd.mkdir()
    shutil.move(str(pdir), str(dd / "ComfyUI-Foo@1_0_0"))
    r = svc.uninstall("ComfyUI-Foo")
    assert r["ok"] is True
    assert not list(dd.glob("ComfyUI-Foo*"))


def test_lifecycle_disable_disk_renames_with_suffix(tmp_path):
    """B5：disable → rename 加 .disabled 后缀（launcher/ComfyUI 原生语义）。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    r = svc.disable("ComfyUI-Foo")
    assert r["ok"] is True
    assert not pdir.exists()
    assert (tmp_path / "custom_nodes" / "ComfyUI-Foo.disabled").exists()


def test_lifecycle_enable_disk_strips_suffix(tmp_path):
    """B5：enable → 刻掉 .disabled 后缀 rename 回启用名。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path, "ComfyUI-Foo.disabled")
    r = svc.enable("ComfyUI-Foo.disabled")
    assert r["ok"] is True
    assert not pdir.exists()
    assert (tmp_path / "custom_nodes" / "ComfyUI-Foo").exists()


def test_lifecycle_enable_disk_restores_from_dot_disabled_dir(tmp_path):
    """B3：Manager 网页端禁用（移进 .disabled/ 子目录）的插件 enable 时 move 回来。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    import shutil
    dd = tmp_path / "custom_nodes" / ".disabled"
    dd.mkdir()
    shutil.move(str(pdir), str(dd / "ComfyUI-Foo@1_0_0"))
    r = svc.enable("ComfyUI-Foo@1_0_0")
    assert r["ok"] is True
    assert (tmp_path / "custom_nodes" / "ComfyUI-Foo").exists()
    assert not list(dd.glob("ComfyUI-Foo*"))


def test_lifecycle_api_skip_then_disk_execute_succeeds(tmp_path):
    """B5 整合：API 假成功 → 磁盘直连删除，最终 ok=True（真实链路，全程无 cm-cli）。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    (pdir / ".tracking").mkdir()
    (pdir / ".git" / ".cnr-id").write_text("comfyui-foo", encoding="utf-8")
    (pdir / "pyproject.toml").write_text('[project]\nversion = "2.1.0"\n', encoding="utf-8")
    fake = _FakeHttp(_api_route_installed())  # API ok 但啥也没干
    with patch.object(svc, "_http_json", fake), \
         patch.object(svc, "_run_cmcli") as m:
        r = svc.uninstall("ComfyUI-Foo")
    assert r["ok"] is True and not pdir.exists()
    m.assert_not_called()


def test_lifecycle_disk_failure_keeps_error(tmp_path):
    """B5：磁盘执行失败（mock _disk_lifecycle False）→ ok=False + error。"""
    svc, pdir = _svc_with_plugin_dir(tmp_path)
    with patch.object(svc, "_disk_lifecycle", return_value=(False, "boom")):
        r = svc.uninstall("ComfyUI-Foo")
    assert r["ok"] is False
    assert r["error"]


def test_pyproject_version_parses_project_section(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.comfy]\nversion = "9.9.9"\n[project]\nname = "x"\nversion = "1.2.3"\n',
        encoding="utf-8")
    assert PluginService._pyproject_version(tmp_path) == "1.2.3"
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")
    assert PluginService._pyproject_version(tmp_path) is None


def test_plugin_git_url_reads_first_remote(tmp_path):
    gd = tmp_path / ".git"
    gd.mkdir()
    (gd / "config").write_text(
        '[core]\n\trepositoryformatversion = 0\n'
        '[remote "origin"]\n\turl = https://github.com/a/foo\n'
        '[remote "upstream"]\n\turl = https://github.com/b/foo\n', encoding="utf-8")
    assert PluginService._plugin_git_url(tmp_path) == "https://github.com/a/foo"


# ---- _plugin_queue_identity 的 CNR 分支（issue #107 根本 bug）----

def _cnr_plugin_dir(cn_dir, name, version, repo):
    """造一个 Manager 装好的 CNR 插件：.tracking 是**文件**（Manager 实际写法）+
    pyproject.toml + 无 .git（CNR 插件不是 git 仓库）。"""
    d = cn_dir / name
    d.mkdir(parents=True)
    (d / ".tracking").write_text("main.py\nnodes.py\n", encoding="utf-8")  # 文件！非目录
    (d / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\n'
        f'[project.urls]\nRepository = "{repo}"\n', encoding="utf-8")
    return d


def test_queue_identity_resolves_cnr_plugin_with_tracking_file(tmp_path):
    """Manager 把 .tracking 写成文件（不是目录）→ identity 仍应构造成功。

    回归 issue #107：原实现用 is_dir() 判断 .tracking（永假），且 cnr_id 只从
    .git/.cnr-id 读（CNR 插件无 .git，恒 None），导致所有 CNR 插件拿不到身份 →
    update_selected 整批降级 → 什么都没升 → 反复提示强制更新。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    _cnr_plugin_dir(cn, "ComfyUI-MultiGPU", "2.5.11",
                    "https://github.com/pollockjj/ComfyUI-MultiGPU")

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch.object(svc, "_cnr_lookup",
                      return_value={"id": "comfyui-multigpu", "version": "2.6.4"}):
        ident = svc._plugin_queue_identity("ComfyUI-MultiGPU")
    assert ident == {"id": "comfyui-multigpu", "version": "2.5.11"}


def test_queue_identity_cnr_falls_back_to_dirname_stripping_at_ver(tmp_path):
    """registry 查不到 id 时兜底：目录名 <id>@<ver> 刻 @ 尾巴当 id。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    _cnr_plugin_dir(cn, "10s-comfy-nodes@1_0_0", "1.0.0",
                    "https://github.com/TenStrip/10S-Comfy-nodes")

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"), \
         patch.object(svc, "_cnr_lookup", return_value=None):
        ident = svc._plugin_queue_identity("10s-comfy-nodes@1_0_0")
    assert ident == {"id": "10s-comfy-nodes", "version": "1.0.0"}


def test_resolve_plugin_dir_finds_disabled_dir_entries(tmp_path):
    """.disabled/ 下的插件裸目录名（Manager 的 <id>@<ver> 形态）也要能寻址。

    list_installed 的扫描源含 .disabled/ 子目录，dir_name 是裸目录名；直接
    cn_dir/name 指向不存在的顶层路径 → identity 恒 None、强制更新恒「目录不存在」
    （review H2/L4）。
    """
    cn = tmp_path / "custom_nodes"
    dd = cn / ".disabled"
    dd.mkdir(parents=True)
    (dd / "10s-nodes@1_0_0").mkdir()
    (cn / "TopLevel").mkdir()
    (cn / "Suffix.disabled").mkdir()

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path):
        assert svc._resolve_plugin_dir("10s-nodes@1_0_0") == dd / "10s-nodes@1_0_0"
        assert svc._resolve_plugin_dir("TopLevel") == cn / "TopLevel"
        assert svc._resolve_plugin_dir("Suffix.disabled") == cn / "Suffix.disabled"
        assert svc._resolve_plugin_dir("Nope") is None


def test_force_update_one_finds_disabled_dir_entry(tmp_path):
    """禁用目录里的插件不再被判「目录不存在」。"""
    cn = tmp_path / "custom_nodes"
    dd = cn / ".disabled"
    dd.mkdir(parents=True)
    d = dd / "SomeCnr@1_0_0"
    d.mkdir()
    (d / "pyproject.toml").write_text(
        '[project]\nversion = "1.0.0"\n[project.urls]\n'
        'Repository = "https://github.com/a/stub"\n', encoding="utf-8")

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path), \
         patch.object(svc, "_cnr_lookup", return_value=None), \
         patch.object(svc, "install") as inst:
        r = svc._force_update_one("SomeCnr@1_0_0")
    assert "目录不存在" not in r["detail"], "不该因路径拼错报目录不存在"
    inst.assert_not_called()  # registry 无条目 → 走 skipped 分支


def test_lifecycle_effect_ok_disable_requires_disabled_trace(tmp_path):
    """disable 终态：顶层消失 + 留下禁用痕迹（改名或搬进 .disabled/）。"""
    cn = tmp_path / "custom_nodes"
    cn.mkdir(parents=True)
    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path):
        (cn / "Foo").mkdir()
        assert svc._lifecycle_effect_ok("disable", "Foo") is False  # 还在启用态
        (cn / "Foo").rename(cn / "Foo.disabled")
        assert svc._lifecycle_effect_ok("disable", "Foo") is True   # 改名痕迹


def test_queue_identity_none_for_plugin_without_tracking_or_pyproject(tmp_path):
    """既无 .tracking 也无 pyproject（纯 local 脚本）→ None，调用方降级。"""
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    (cn / "plain-scripts").mkdir()

    svc = PluginService(_app())
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"):
        assert svc._plugin_queue_identity("plain-scripts") is None



def test_update_selected_bypasses_manager_api_even_when_available(tmp_path):
    """2026-10 策略：update 一律 cm-cli，即使 Manager 在跑且队列空闲也不走 API。

    队列任务完成后 Manager 网页端会弹「Apply/重启」，用户点击产生启动器跟踪不到的
    os.execv 重启链（曾把运行中的 ComfyUI 静默搞死，2026-10-03 事故）。
    """
    cn = tmp_path / "ComfyUI" / "custom_nodes"
    cn.mkdir(parents=True)
    _cnr_plugin_dir(cn, "ComfyUI-MultiGPU", "2.5.11",
                    "https://github.com/pollockjj/ComfyUI-MultiGPU")

    svc = PluginService(_app())
    fake = _FakeHttp(_api_route_installed())  # Manager 在跑、队列空闲、POST 全 200
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"),          patch.object(svc, "is_available", return_value=True),          patch.object(svc, "_http_json", fake),          patch.object(svc, "_run_cmcli") as cmcli:
        svc.update_selected(["ComfyUI-MultiGPU"])
    cmcli.assert_called_once()      # 走包装器
    assert fake.posts == []         # 一个 HTTP 请求都没发


def test_update_all_bypasses_manager_api_even_when_available(tmp_path):
    """同上：update_all 不碰 Manager 队列 API。"""
    svc = _svc_for_api(tmp_path)
    fake = _FakeHttp(_api_route_installed())
    with patch.object(svc, "is_available", return_value=True),          patch.object(svc, "_http_json", fake),          patch.object(svc, "_run_cmcli") as cmcli:
        svc.update_all()
    cmcli.assert_called_once()
    assert fake.posts == []


def test_url_install_zero_exit_with_clone_failure_is_not_success(tmp_path):
    svc = _svc_with_cnr_cache(tmp_path, [])
    url = "https://github.com/MieMieeeee/ComfyUI-Mie-Tela"
    plugin = tmp_path / "custom_nodes" / "ComfyUI-Mie-Tela"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").touch()  # 即便存在旧目录，也不能覆盖 Manager 报错
    output = f"Failed to clone '{url}' into '...'\nERROR: An error occurred while installing '{url}'."
    with patch.object(svc, "_run_cmcli_streaming", return_value={
            "returncode": 0, "stdout": output, "stderr": "", "error": None}):
        result = svc.install_streaming(url)
    assert not result["ok"]
    assert "克隆" in result["error"]
    assert "Failed to clone" in result["error_detail"]


def test_install_checks_target_in_active_custom_nodes(tmp_path):
    svc = _svc_with_cnr_cache(tmp_path, [])
    url = "https://github.com/test/Tela.git/"
    other = tmp_path / "custom_nodes" / "Other"
    other.mkdir(parents=True)
    (other / "__init__.py").touch()
    with patch.object(svc, "_run_cmcli", return_value={
            "returncode": 0, "stdout": "[INSTALLED] Tela", "stderr": "", "error": None}):
        assert "custom_nodes" in svc.install(url)["error"]
        target = other.parent / "Tela"
        target.mkdir()
        assert "__init__.py" in svc.install(url)["error"]
        (target / "__init__.py").touch()
        (target / ".git").mkdir()
        config = target / ".git" / "config"
        config.write_text('[remote "origin"]\nurl = https://github.com/other/Tela.git')
        assert not svc.install(url)["ok"]
        config.write_text('[remote "origin"]\nurl = https://proxy.test/https://github.com/test/Tela.git')
        assert svc.install(url)["ok"]


def test_install_cnr_alias_disabled_and_skipped(tmp_path):
    url = "https://github.com/test/Tela"
    svc = _svc_with_cnr_cache(tmp_path, [{"id": "tela-id", "repository": url}])
    plugin = tmp_path / "custom_nodes" / ".disabled" / "tela-id@1_0"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").touch()
    output = {"returncode": 0, "stdout": "[INSTALLED] Tela", "stderr": "", "error": None}
    with patch.object(svc, "_run_cmcli", return_value=output):
        assert "禁用" in svc.install(url)["error"]
        plugin.rename(tmp_path / "custom_nodes" / "tela-id")
        assert svc.install(url)["ok"]
        assert svc.install("tela-id@1.0")["ok"]
        output["stdout"] = "1/1 [   SKIP  ] tela-id => Already installed"
        assert svc.install("tela-id")["already_installed"]
        output["stdout"] = "ERROR: An error occurred while installing 'tela-id'."
        assert not svc.install("tela-id")["ok"]
        output["stdout"] = "install script failed: tela-id\nInstallation was successful.\n[INSTALLED] tela-id"
        assert "安装脚本" in svc.install("tela-id")["error"]
        output["stdout"] = "ERROR: pip's dependency resolver does not currently take into account ...\n[INSTALLED] tela-id"
        assert svc.install("tela-id")["ok"]


def test_install_bypasses_manager_api_even_when_available(tmp_path):
    """同上：install（含 CNR id 规格）不碰 Manager 队列 API。"""
    svc = _svc_with_cnr_cache(tmp_path, [
        {"id": "comfyui-foo", "repository": "https://github.com/a/foo",
         "latest_version": {"version": "1.2.3"}},
    ])
    svc.app.custom_port.get.return_value = "8188"
    fake = _FakeHttp(_api_route_installed())
    plugin = tmp_path / "ComfyUI" / "custom_nodes" / "comfyui-foo"
    plugin.mkdir(parents=True)
    (plugin / "__init__.py").touch()
    with patch.object(svc, "_comfyui_dir", return_value=tmp_path / "ComfyUI"),          patch.object(svc, "_http_json", fake),          patch.object(svc, "_run_cmcli") as cmcli:
        cmcli.return_value = {"returncode": 0, "stdout": "ok", "stderr": "",
                              "error": None}
        res = svc.install("comfyui-foo")
    assert res["ok"] is True
    cmcli.assert_called_once()
    assert fake.posts == []


def test_update_selected_streaming_progress_callbacks(tmp_path):
    """on_progress 提供时走流式管道：cm-cli 逐插件行解析成 (k, N, name) 回调，
    噪声行不回调；不再调整体捕获的 _run_cmcli。"""
    svc = _svc_for_api(tmp_path)
    NL = chr(10)
    lines = [
        "[ComfyUI-Manager] The ComfyRegistry cache update is still in progress." + NL,
        "FETCH DATA from: C:/x/custom-node-list.json [DONE]" + NL,
        "1/3 [  UPDATED ]: comfyui-enricos-nodes => done" + NL,
        "2/3 [  SKIPPED  ]: ComfyUI-LTXVideo => skipped" + NL,
        "3/3 [  UPDATED ]: comfyui-multigpu => done" + NL,
    ]

    def fake_stream(args, on_output=None, cancel_event=None, timeout=None):
        assert args[:1] == ["update"]
        for l in lines:
            if on_output:
                on_output(l)
        return {"returncode": 0, "stdout": "".join(lines), "stderr": "", "error": None}

    got = []
    with patch.object(svc, "is_available", return_value=True), \
         patch.object(svc, "_run_cmcli_streaming", side_effect=fake_stream), \
         patch.object(svc, "_run_cmcli") as cmcli, \
         patch.object(svc, "_evict_git_info_cache"):
        def record(done, total, name):
            got.append((done, total, name))
        res = svc.update_selected(["A", "B", "C"], on_progress=record)

    cmcli.assert_not_called()  # 流式路径不落回整体捕获
    assert got == [(1, 3, "comfyui-enricos-nodes"),
                   (2, 3, "ComfyUI-LTXVideo"),
                   (3, 3, "comfyui-multigpu")]
    assert res["updated"] is True and res["error"] is None


def test_update_selected_without_progress_uses_plain_run(tmp_path):
    """不传 on_progress 时保持原行为（整体捕获），不改契约。"""
    svc = _svc_for_api(tmp_path)
    with patch.object(svc, "is_available", return_value=True), \
         patch.object(svc, "_run_cmcli",
                      return_value={"returncode": 0, "stdout": "ok", "stderr": "",
                                    "error": None}) as cmcli, \
         patch.object(svc, "_run_cmcli_streaming") as stream, \
         patch.object(svc, "_evict_git_info_cache"):
        res = svc.update_selected(["A"])
    cmcli.assert_called_once()
    stream.assert_not_called()
    assert res["updated"] is True


# ---- issue #111 根因：cm-cli 子进程必须知道 git 可执行文件在哪 ----
# 整合包自带 PortableGit（app.git_path），不在系统 PATH 里。cm-cli 里
# `import git`（GitPython）在导入阶段就 ImportError: Bad git executable.
# → cm-cli 退出码 1 → 插件更新全挂。ComfyUI 子进程早就注入了，cm-cli 之前漏了。

def _dummy_git(tmp_path):
    """造一个真实存在的假 git.exe（PortableGit 的目录布局）。"""
    git_exe = tmp_path / "tools" / "PortableGit" / "bin" / "git.exe"
    git_exe.parent.mkdir(parents=True, exist_ok=True)
    git_exe.write_text("fake", encoding="utf-8")
    return git_exe


def test_run_cmcli_injects_git_executable_into_env(tmp_path):
    """cm-cli 子进程 env 必须带 GIT_PYTHON_GIT_EXECUTABLE + git 目录进 PATH。"""
    import os

    svc = PluginService(_app())
    git_exe = _dummy_git(tmp_path)
    svc.app.git_path = str(git_exe)

    captured = {}

    def fake_run_hidden(cmd, **kwargs):
        captured["env"] = kwargs.get("env")
        r = MagicMock()
        r.returncode = 0
        r.stdout = "done"
        r.stderr = ""
        return r

    with patch.object(svc, "_python_exec", return_value="/py/python.exe"),          patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")),          patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")),          patch.object(svc, "_materialize_cm_fast", return_value=None),          patch("pathlib.Path.exists", return_value=True),          patch("services.plugin_service.run_hidden", side_effect=fake_run_hidden):
        svc._run_cmcli(["update", "all"])

    env = captured["env"]
    assert env["GIT_PYTHON_GIT_EXECUTABLE"] == str(git_exe)
    git_bin = str(git_exe.resolve().parent)
    assert env["PATH"].split(os.pathsep)[0] == git_bin, "git 所在目录必须排到 PATH 最前"


def test_run_cmcli_streaming_injects_git_executable_into_env(tmp_path):
    """流式路径（GUI 的「更新选中/全部」走这条）同样要注入。"""
    svc = PluginService(_app())
    git_exe = _dummy_git(tmp_path)
    svc.app.git_path = str(git_exe)

    captured = {}

    def fake_popen(cmd, **kwargs):
        captured["env"] = kwargs.get("env")
        proc = MagicMock()
        proc.stdout = iter(["done\n"])
        proc.returncode = 0
        proc.pid = 1234
        proc.poll.return_value = 0
        proc.wait.return_value = 0
        return proc

    with patch.object(svc, "_python_exec", return_value="/py/python.exe"),          patch.object(svc, "_cm_cli_path", return_value=Path("/mgr/ComfyUI-Manager/cm-cli.py")),          patch.object(svc, "_comfyui_dir", return_value=Path("/comfy/ComfyUI")),          patch.object(svc, "_materialize_cm_fast", return_value=None),          patch("pathlib.Path.exists", return_value=True),          patch("services.plugin_service.subprocess.Popen", side_effect=fake_popen):
        svc._run_cmcli_streaming(["update", "all"])

    env = captured["env"]
    assert env["GIT_PYTHON_GIT_EXECUTABLE"] == str(git_exe)


def test_run_cmcli_skips_git_injection_when_system_git():
    """app.git_path == "git"（用系统 git）时不动 env。"""
    svc = PluginService(_app())
    svc.app.git_path = "git"
    env = {"PATH": "C:\Windows"}
    svc._apply_git_exec_env(env)
    assert "GIT_PYTHON_GIT_EXECUTABLE" not in env
    assert env["PATH"] == "C:\Windows"


def test_run_cmcli_skips_git_injection_when_path_missing(tmp_path):
    """app.git_path 指向不存在的文件时不注入（陈旧路径会让 GitPython 指空）。"""
    svc = PluginService(_app())
    svc.app.git_path = str(tmp_path / "nope" / "git.exe")
    env = {"PATH": "C:\Windows"}
    svc._apply_git_exec_env(env)
    assert "GIT_PYTHON_GIT_EXECUTABLE" not in env
