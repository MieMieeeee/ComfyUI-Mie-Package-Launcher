"""
启动器自动更新服务
"""

from core.i18n import language, tr
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.parse import urlsplit, urlunsplit, quote
import json
from utils.net import GITHUB_PROXY_MODE_GH_PROXY, apply_git_proxy_to_url, mirror_settings, read_response_raw
import hashlib
import sys
import tempfile
import time
import zipfile

from core import launcher_upgrade


class _UpdateSources(dict):
    """支持 `in` 操作符检查值的字典"""

    def __contains__(self, key):
        return super().__contains__(key) or key in self.values()


def _encode_url(url: str) -> str:
    """对 URL 中的非 ASCII 字符进行百分号编码"""
    try:
        parts = urlsplit(url)
        if any(ord(c) > 127 for c in parts.path):
            encoded_path = quote(parts.path, safe='/:@!$&\'()*+,;=')
            return urlunsplit((parts.scheme, parts.netloc, encoded_path,
                               parts.query, parts.fragment))
    except Exception:
        pass
    return url


class LauncherUpdateService:
    """启动器自动更新服务"""

    # 通道常量
    CHANNEL_STABLE = "stable"
    CHANNEL_TEST = "test"
    SOURCE_CHOICES = ("auto", "gitee", "github")
    GITHUB_INDEX = (
        "https://github.com/MieMieeeee/ComfyUI-Mie-Package-Launcher"
        "/releases/latest/download/stable-index.json"
    )

    # 更新源 - 双通道
    UPDATE_SOURCES = _UpdateSources(
        {
            CHANNEL_STABLE: "https://gitee.com/MieMieeeee/comfyui-mie-resources/raw/master/launcher/updates/v2/index.json",
            CHANNEL_TEST: "https://gitee.com/MieMieeeee/comfyui-mie-resources/raw/master/launcher/updates/v2/test/index.json",
        }
    )

    def __init__(self, app):
        self.app = app
        self._compiled_channel = None  # Channel from build_parameters.json

    def _log(self, level: str, msg: str, *args):
        """安全日志"""
        logger = getattr(self.app, "logger", None)
        if logger:
            try:
                fn = getattr(logger, level, logger.info)
                fn(msg, *args)
            except Exception:
                pass

    def _get_update_dir(self) -> Path:
        """获取更新目录"""
        try:
            base = Path.cwd() / "launcher" / "update"
        except Exception:
            base = Path("launcher/update")
        try:
            base.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        return base

    def get_current_channel(self) -> str:
        """获取当前更新通道，优先使用编译时指定的通道"""
        # 如果已经从 build_parameters.json 读取过，直接返回
        self._load_compiled_channel()
        if self._compiled_channel:
            return self._compiled_channel

        # 否则从 config 读取（向后兼容）
        try:
            cfg = getattr(self.app, "config", None) or {}
            if not isinstance(cfg, dict):
                cfg = {}
            launcher_cfg = cfg.get("launcher_update", {})
            if not isinstance(launcher_cfg, dict):
                return self.CHANNEL_STABLE
            return launcher_cfg.get("channel", self.CHANNEL_STABLE)
        except Exception:
            return self.CHANNEL_STABLE

    def set_channel(self, channel: str):
        """设置更新通道

        注意：在编译后的 exe 中，build_parameters.json 的 channel 会通过
        _compiled_channel 优先生效。此方法主要用于开发/调试场景。
        """
        if channel not in (self.CHANNEL_STABLE, self.CHANNEL_TEST):
            channel = self.CHANNEL_STABLE
        self._compiled_channel = channel
        try:
            cfg = self.app.config or {}
            if "launcher_update" not in cfg:
                cfg["launcher_update"] = {}
            cfg["launcher_update"]["channel"] = channel
        except Exception:
            pass

    def get_stable_channel_url(self) -> str:
        return self._stable_urls()[0]

    def source_preference(self):
        cfg = getattr(self.app, "config", None)
        settings = cfg.get("launcher_update") if isinstance(cfg, dict) else None
        choice = settings.get("source") if isinstance(settings, dict) else None
        return choice if choice in self.SOURCE_CHOICES else "auto"

    def set_source_preference(self, choice):
        if choice not in self.SOURCE_CHOICES:
            raise ValueError("Invalid launcher update source")
        cfg = getattr(self.app, "config", None)
        if not isinstance(cfg, dict):
            raise OSError("config.json")
        service = self.app.services.config
        previous = service.get("launcher_update", {})
        updated = dict(previous) if isinstance(previous, dict) else {}
        updated["source"] = choice
        try:
            service.set("launcher_update", updated)
            service.save(None)
            # ConfigManager logs write errors instead of raising them.
            saved = json.loads(service.cm.config_file.read_text(encoding="utf-8-sig"))
            section = saved.get("launcher_update") if isinstance(saved, dict) else None
            if not isinstance(section, dict) or section.get("source") != choice:
                raise OSError("config.json")
        except Exception:
            service.set("launcher_update", previous)
            raise
        cfg["launcher_update"] = updated

    def preferred_source(self):
        if self.get_current_channel() == self.CHANNEL_TEST:
            return "gitee"
        choice = self.source_preference()
        if choice == "auto":
            return "github" if language() == "en" else "gitee"
        return choice

    def _stable_urls(self):
        gitee = self.UPDATE_SOURCES[self.CHANNEL_STABLE]
        return (self.GITHUB_INDEX, gitee) if self.preferred_source() == "github" else (gitee, self.GITHUB_INDEX)

    def get_test_channel_url(self) -> str:
        return self.UPDATE_SOURCES[self.CHANNEL_TEST]

    def _update_urls(self):
        if self.get_current_channel() == self.CHANNEL_TEST:
            return (self.get_test_channel_url(),)
        return self._stable_urls()

    def get_update_url(self) -> str:
        """获取当前通道的首选更新 URL。"""
        return self._update_urls()[0]

    def get_current_version(self) -> str:
        """获取当前版本：代码常量 core.version.LAUNCHER_VERSION（编译期打进 exe）。

        顺带加载编译通道（build_parameters.json 的 channel，编译脚本
        自动插入）——与旧行为一致，get_current_channel 优先用它。
        """
        self._load_compiled_channel()
        try:
            from core.version import LAUNCHER_VERSION
            return LAUNCHER_VERSION
        except Exception:
            return "v0.0.0"

    def _build_param_candidates(self):
        """build_parameters.json 候选路径（exe 旁 / MEIPASS / cwd）。"""
        candidates = []
        try:
            meipass = getattr(sys, "_MEIPASS", "")
            if meipass:
                candidates.append(Path(meipass) / "build_parameters.json")
        except Exception:
            pass
        try:
            candidates.append(Path(sys.executable).resolve().parent / "build_parameters.json")
        except Exception:
            pass
        try:
            candidates.append(Path.cwd() / "build_parameters.json")
            candidates.append(Path.cwd() / "launcher" / "build_parameters.json")
        except Exception:
            pass
        return candidates

    def _load_compiled_channel(self):
        """从 build_parameters.json 读编译通道；读不到保持 None（回退 config）。"""
        if self._compiled_channel:
            return
        for p in self._build_param_candidates():
            try:
                if p and p.exists():
                    with open(p, "r", encoding="utf-8") as f:
                        params = json.load(f) or {}
                    ch = str(params.get("channel") or "").strip()
                    if ch:
                        self._compiled_channel = ch
                        return
            except Exception:
                continue

    @staticmethod
    def calculate_sha256(file_path: str) -> str:
        """计算文件的 SHA256 哈希"""
        sha256_hash = hashlib.sha256()
        with open(file_path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                sha256_hash.update(chunk)
        return sha256_hash.hexdigest()

    @staticmethod
    def read_version_from_file(file_path: str) -> str:
        """从 build_parameters.json 读取版本号"""
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                params = json.load(f)
                return params.get("version", "")
        except Exception:
            return ""

    def _fetch_update_payload(self, url: str, headers: dict):
        self._log("debug", "launcher_update: checking %s", url)
        encoded = _encode_url(url)
        # 加 Accept-Encoding 让 CDN 主动压缩响应（issue 11）
        fetch_headers = dict(headers)
        fetch_headers.setdefault("Accept-Encoding", "gzip, deflate")
        req = Request(encoded, headers=fetch_headers)
        with urlopen(req, timeout=5) as resp:
            raw = read_response_raw(resp)  # 自动解 gzip/deflate
            return json.loads(raw.decode("utf-8", errors="ignore"))

    def _build_update_info(
        self, data: dict, current_version: str, latest_version: str
    ) -> dict:
        return {
            "has_update": True,
            "current": current_version,
            "latest": latest_version,
            "release_date": data.get("release_date", ""),
            "download_url": data.get("download_url", ""),
            "backup_urls": data.get("backup_urls", []),
            "file_size": data.get("file_size", 0),
            "sha256": data.get("sha256", ""),
            "changelog": self._release_notes(data),
            "min_version": data.get("min_version", ""),
            "prerelease": data.get("prerelease", False),
        }

    @staticmethod
    def _release_notes(data):
        notes = data.get("changelog", "")
        if language() == "en":
            english = data.get("changelog_en")
            if isinstance(english, str) and english.strip():
                return english
            if isinstance(notes, str) and any("\u3400" <= c <= "\u9fff" for c in notes):
                return "[Original in Chinese]\n" + notes
        return notes

    def _version_tuple(self, s: str) -> tuple:
        """版本字符串转元组，prerelease 版本在比较时小于正式版本"""
        try:
            v = (s or "").strip().lower()
            if v.startswith("v"):
                v = v[1:]

            prerelease_offset = 0
            prerelease_patterns = [
                ("-alpha.", -3),
                ("-alpha", -3),
                ("-a.", -3),
                ("-a", -3),
                ("-beta.", -2),
                ("-beta", -2),
                ("-b.", -2),
                ("-b", -2),
                ("-rc.", -1),
                ("-rc", -1),
                ("-pre.", -1),
                ("-pre", -1),
            ]
            for pattern, offset in prerelease_patterns:
                idx = v.find(pattern)
                if idx != -1:
                    prefix = v[:idx]
                    last_char = prefix[-1] if prefix else ""
                    valid_boundary = last_char in (
                        "0",
                        "1",
                        "2",
                        "3",
                        "4",
                        "5",
                        "6",
                        "7",
                        "8",
                        "9",
                        ".",
                    )
                    if valid_boundary:
                        v = prefix
                        prerelease_offset = offset
                        break

            parts = v.split(".")
            nums = []
            for p in parts:
                try:
                    nums.append(int("".join(ch for ch in p if ch.isdigit())))
                except Exception:
                    nums.append(0)

            while len(nums) < 3:
                nums.append(0)

            if prerelease_offset != 0:
                nums[2] = nums[2] + prerelease_offset

            return tuple(nums[:3])
        except Exception:
            return (0, 0, 0)

    def check_update(self) -> dict | None:
        """
        检查是否有新版本
        返回: 更新信息字典，或 None（无更新/检查失败）
        """
        from http.client import HTTPException
        from urllib.error import HTTPError, URLError

        headers = {"User-Agent": "ComfyUI-Launcher", "Accept": "application/json"}
        current_version = self.get_current_version()
        current_tuple = self._version_tuple(current_version)

        failed = False
        for url in self._update_urls():
            try:
                data = self._fetch_update_payload(url, headers)
            except HTTPError as exc:
                self._log("warning", "launcher_update: HTTP %d from %s", exc.code, url)
                failed |= exc.code != 404
                continue
            except (URLError, OSError, HTTPException) as exc:
                self._log("warning", "launcher_update: network error from %s: %s", url, exc)
                failed = True
                continue
            except Exception as exc:
                self._log("warning", "launcher_update: invalid response from %s: %s", url, exc)
                return None
            if data == {}:
                continue
            break
        else:
            if failed:
                return None
            return {"has_update": False, "current": current_version,
                    "latest": current_version, "reason": "not_configured"}

        # A response with an invalid signature must never trigger a second lookup.
        try:
            key = launcher_upgrade.public_key()
            if not key:
                raise ValueError("Launcher update public key is not configured")
            data = launcher_upgrade.verify_index(data, key, self.get_current_channel())
            latest_version = data["latest_version"]

            latest_tuple = self._version_tuple(latest_version)

            if latest_tuple <= current_tuple:
                self._log(
                    "info",
                    "launcher_update: already latest current=%s latest=%s",
                    current_version,
                    latest_version,
                )
                return {
                    "has_update": False,
                    "current": current_version,
                    "latest": latest_version,
                }

            info = self._build_update_info(data, current_version, latest_version)

            self._log("info", "launcher_update: found new version %s", latest_version)
            return info

        except Exception as e:
            self._log("warning", "launcher_update: check failed from %s: %s", url, e)
            return None

    def download_sources(self, info):
        """Offer the signed asset URLs and an explicit GitHub mirror option."""
        sources = {}
        github = None
        labels = {"github.com": tr("launcher_update.github_direct"), "gitee.com": "Gitee"}
        for url in [info.get("download_url"), *info.get("backup_urls", [])]:
            if not url:
                continue
            host = urlsplit(url).hostname
            sources[url] = labels.get(host, host)
            if host == "github.com" and github is None:
                github = url

        if github:
            mirror = apply_git_proxy_to_url(github, mirror_settings(self.app))
            try:
                parts = urlsplit(mirror)
                mirror_host = parts.hostname
                valid = (parts.scheme == "https" and mirror_host not in (None, "github.com")
                         and parts.username is None)
            except ValueError:
                valid = False
            if not valid:
                mirror = apply_git_proxy_to_url(github, {"git_proxy_mode": GITHUB_PROXY_MODE_GH_PROXY})
                mirror_host = urlsplit(mirror).hostname
            sources[mirror] = tr("launcher_update.github_mirror", mirror_host=mirror_host)
        preferred_host = self.preferred_source() + ".com"
        ordered_urls = sorted(sources, key=lambda url: urlsplit(url).hostname != preferred_host)
        return [(sources[url], url) for url in ordered_urls]

    def download_update(self, url, on_progress=None, expected_sha256="", expected_size=0):
        target = None
        try:
            if len(expected_sha256) != 64:
                raise ValueError("Missing update digest")
            request = Request(_encode_url(url), headers={"User-Agent": "ComfyUI-Launcher"})
            limit = expected_size or launcher_upgrade.MAX_ZIP_BYTES
            digest = hashlib.sha256()
            downloaded = 0
            deadline = time.monotonic() + 900
            with urlopen(request, timeout=30) as response:
                with tempfile.NamedTemporaryFile(dir=self._get_update_dir(), suffix=".zip",
                                                 delete=False) as output:
                    target = Path(output.name)
                    while chunk := response.read(256 * 1024):
                        downloaded += len(chunk)
                        if downloaded > limit or time.monotonic() > deadline:
                            raise ValueError("Launcher update download exceeded its size or time limit")
                        digest.update(chunk)
                        output.write(chunk)
                        if on_progress and expected_size:
                            on_progress(downloaded, expected_size)
            if digest.hexdigest() != expected_sha256 or (expected_size and downloaded != expected_size):
                raise ValueError("Launcher update size or SHA-256 mismatch")
            return str(target)
        except Exception as exc:
            self._log("error", "launcher_update: download failed: %s", exc)
            if target is not None:
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    pass
            return None

    def prepare_update(self, downloaded_file, expected_sha256, expected_version):
        source = Path(downloaded_file)
        try:
            if not launcher_upgrade.is_packaged():
                raise ValueError("Launcher updates require the Windows release executable")
            launcher_upgrade.prepare(launcher_upgrade.current_executable(), source, expected_sha256, expected_version)
            return True
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            self._log("error", "launcher_update: could not stage update: %s", exc)
            return False
        finally:
            try:
                source.unlink(missing_ok=True)
            except OSError:
                pass
