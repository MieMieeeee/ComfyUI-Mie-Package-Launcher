"""Issue #116: portable ComfyUI ships Manager as a Python package."""
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services.plugin_service import PluginService


@pytest.fixture
def portable(tmp_path, monkeypatch):
    root = tmp_path / "portable 便携版"
    nodes = root / "ComfyUI/custom_nodes"
    nodes.mkdir(parents=True)
    (nodes.parent / "main.py").touch()
    py = root / "python_embeded/python.exe"
    site = py.parent / "Lib/site-packages"
    (site / "cm_cli").mkdir(parents=True)
    (site / "cm_cli/__main__.py").touch()
    (site / "comfyui_manager").mkdir()
    py.touch()
    env = dict(id="active", comfyui_root=str(root), python_path=str(py))
    app = SimpleNamespace(config=dict(environments=[env], active_env_id="active"),
                          get_active_paths=lambda: env)
    svc = PluginService(app)
    monkeypatch.setattr(svc, "_materialize_cm_fast", Mock(side_effect=AssertionError("legacy wrapper")))
    monkeypatch.setattr(svc, "_plugin_cache_path", lambda: tmp_path / "refreshed.json")
    monkeypatch.setattr(svc, "_apply_git_exec_env", lambda e: e.update(GIT_PYTHON_GIT_EXECUTABLE="git-test"))
    monkeypatch.setattr(svc, "_apply_git_proxy_env", lambda e: e.update(GIT_CONFIG_GLOBAL="proxy-test"))
    return svc, nodes, py, site


def test_switch_environment_and_resolve_venv(portable, tmp_path):
    svc, nodes, py, site = portable
    assert svc.is_available()
    assert svc._cm_cli_path() == site / "cm_cli/__main__.py"
    app_paths = svc.app.get_active_paths()
    other = tmp_path / "other/python.exe"
    other.parent.mkdir()
    other.touch()
    app_paths["python_path"] = str(other)
    assert not svc.is_available()
    venv = py.parent / "Scripts/python.exe"
    venv.parent.mkdir()
    venv.touch()
    app_paths["python_path"] = str(venv)
    assert svc.is_available()
    (site / "cm_cli/__main__.py").unlink()
    assert not svc.is_available()


def test_coexistence_respects_manager_mode(portable):
    svc, nodes, _, site = portable
    old = nodes / "ComfyUI-Manager/cm-cli.py"
    old.parent.mkdir()
    old.touch()
    assert svc._cm_cli_path() == old
    for opts in ({"use_new_manager": True}, {"extra_args": "--listen --enable-manager"}):
        svc.app.config["launch_options"] = opts
        assert svc._cm_cli_path() == site / "cm_cli/__main__.py"
    (site / "cm_cli/__main__.py").unlink()
    assert svc._cm_cli_path() == old


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("spec", ["test@latest", "test@nightly", "https://github.com/demo/plugin"])
def test_package_invocation(portable, monkeypatch, spec, stream):
    svc, nodes, py, site = portable
    monkeypatch.setenv("CM_FAST_MANAGER_DIR", "stale")
    if stream:
        call = Mock(side_effect=OSError("fixture stops at spawn"))
        monkeypatch.setattr("services.plugin_service.subprocess.Popen", call)
        svc._run_cmcli_streaming(["install", spec])
    else:
        call = Mock(return_value=SimpleNamespace(returncode=3, stdout="", stderr=""))
        monkeypatch.setattr("services.plugin_service.run_hidden", call)
        svc._run_cmcli(["install", spec])
    call.assert_called_once()
    argv = call.call_args.args[0]
    assert argv[:5] == [str(py), "-m", "cm_cli", "install", spec]
    assert argv[5:] == ([] if spec.startswith("https://") else ["--mode", "remote"])
    assert call.call_args.kwargs["cwd"] == str(site)
    env = call.call_args.kwargs["env"]
    assert env["COMFYUI_PATH"] == str(nodes.parent)
    assert env["GIT_CONFIG_GLOBAL"] == "proxy-test"
    assert env["GIT_PYTHON_GIT_EXECUTABLE"] == "git-test"
    assert "CM_FAST_MANAGER_DIR" not in env


def test_with_cache_keep_default_mode(portable):
    svc, nodes, py, site = portable
    cache = nodes.parent / "user/__manager/cache"
    cache.mkdir(parents=True)
    (cache / "123_nodes.json").write_text('{"nodes":[]}')
    cm = svc._cm_cli_path()
    cmd, _, _ = svc._cmcli_invocation(str(py), cm, cm, ["install", "test@latest"])
    assert cmd == [str(py), "-m", "cm_cli", "install", "test@latest"]


def test_bundled_git_search_yields_to_refreshed_index(portable):
    svc, _, _, site = portable
    url = "https://github.com/demo/test"
    index = {"custom_nodes": [{"title": "sample", "reference": "https://docs.example",
                              "install_type": "git-clone", "files": [url]},
                              {"title": "sample", "install_type": "copy", "files": [url + ".py"]}]}
    (site / "comfyui_manager/custom-node-list.json").write_text(json.dumps(index))
    assert [row["repository"] for row in svc.search_plugins("sample")] == [url]
    svc._plugin_cache_path().write_text('{"custom_nodes":[]}')
    assert svc.search_plugins("sample") == []


def test_module_update_all_never_requests_core_or_disabled_nodes(portable, monkeypatch):
    svc, nodes, _, _ = portable
    run = Mock(return_value=dict(returncode=0, stdout="", stderr="", error=None))
    monkeypatch.setattr(svc, "_run_cmcli", run)
    assert svc.update_all()["up_to_date"]
    run.assert_not_called()
    for name in ("ComfyUI", "all", "comfy", "--help", "sample", "skip.disabled"):
        (nodes / name / ".git").mkdir(parents=True)
    (nodes / "sample/.git/.cnr-id").write_text("SampleID")
    (nodes / "local").mkdir()
    (nodes / "stable").mkdir()
    (nodes / "stable/pyproject.toml").write_text('[project]\nname="stable"\nversion="1.2.3"\n')
    assert svc.update_all()["updated"]
    run.assert_called_once_with(["update", "SampleID", "stable"])
    for target in ("comfyui", "all", "--help"):
        assert svc.update_selected([target])["error"]
    assert run.call_count == 1


def test_module_rc_zero_per_node_error(portable, monkeypatch):
    svc, *_ = portable
    failure = "ERROR: An error occurred while updating 'fixture'."
    monkeypatch.setattr(svc, "_run_cmcli", lambda _: dict(
        returncode=0, stdout=failure, stderr="", error=None))
    result = svc.update_selected(["fixture"])
    assert result["error"] and not result["updated"]
    assert failure in result["error_detail"]
