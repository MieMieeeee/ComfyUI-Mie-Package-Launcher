"""Signed ZIP updates for the Windows portable launcher."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from utils.common import SingletonLock

EXE = "ComfyUI启动器.exe"
WRAPPER = "ComfyUI启动器-CLI.cmd"
MAX_ZIP_BYTES = 256 * 1024**2
TRIAL_TOKEN = "COMFYUI_LAUNCHER_UPDATE_TRIAL"
WORKER_ARG = "--apply-launcher-upgrade"
STARTUP_TIMEOUT = 90
BACKUP_NAMES = (EXE, WRAPPER, "config.json")


def _manifest_bytes(manifest):
    return json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sign_index(manifest, key):
    return {"manifest": manifest, "signature": key.sign(_manifest_bytes(manifest)).hex()}


def verify_index(index, public_key, channel):
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        manifest = index["manifest"]
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key))
        key.verify(bytes.fromhex(index["signature"]), _manifest_bytes(manifest))
        if manifest["channel"] != channel:
            raise ValueError("Wrong update channel")
        if not re.fullmatch(r"v?\d+\.\d+\.\d+(?:[-+][a-zA-Z0-9.-]+)?", manifest["latest_version"]):
            raise ValueError("Invalid update version")
        if not re.fullmatch("[a-f0-9]{64}", manifest["sha256"]):
            raise ValueError("Missing update digest")
        if type(manifest["file_size"]) is not int or not 0 < manifest["file_size"] <= MAX_ZIP_BYTES:
            raise ValueError("Invalid update size")
        mirrors = manifest.get("backup_urls", [])
        if not isinstance(mirrors, list):
            raise ValueError("Invalid update mirrors")
        for url in [manifest["download_url"], *mirrors]:
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname or parts.username is not None:
                raise ValueError("Update URLs must use HTTPS")
        return manifest
    except (KeyError, TypeError, AttributeError, InvalidSignature) as exc:
        raise ValueError("Invalid update signature or manifest") from exc


def stage_zip(archive, stage):
    """Extract only the two files managed by the current portable release."""
    with zipfile.ZipFile(archive) as package:
        entries = {}
        for member in package.infolist():
            path = PurePosixPath(member.filename)
            parts = member.filename.rstrip("/").split("/")
            if (len(parts) > 2 or any(part in ("", ".", "..") for part in parts)
                    or "\\" in member.filename or ":" in member.filename):
                raise ValueError("Invalid path in launcher ZIP")
            name = path.as_posix().casefold()
            if name in entries:
                raise ValueError("Duplicate path in launcher ZIP")
            entries[name] = member
        payloads = {}
        for name in (EXE, WRAPPER):
            candidates = [entry for entry in entries.values() if PurePosixPath(entry.filename).name == name]
            if len(candidates) != 1 or candidates[0].is_dir():
                raise ValueError(f"Missing or ambiguous update file: {name}")
            payloads[name] = candidates[0]
        if len({PurePosixPath(entry.filename).parent for entry in payloads.values()}) != 1:
            raise ValueError("Update files must be in the same directory")
        if not 0 < payloads[EXE].file_size <= MAX_ZIP_BYTES or not 0 < payloads[WRAPPER].file_size <= 65536:
            raise ValueError("Unexpected update file size")
        for name, entry in payloads.items():
            with package.open(entry) as source, (stage / name).open("wb") as output:
                shutil.copyfileobj(source, output)
        with (stage / EXE).open("rb") as handle:
            if handle.read(2) != b"MZ":
                raise ValueError("Launcher update does not contain a Windows executable")


def _job(exe):
    return exe.parent / "launcher" / "update" / "zip"


def _write_state(job, state):
    temporary = job / "state.tmp"
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, job / "state.json")


def _read_state(job):
    return json.loads((job / "state.json").read_text(encoding="utf-8"))


def prepare(exe, archive, expected_digest, expected_version=""):
    with archive.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != expected_digest:
            raise ValueError("Update digest mismatch")
    job = _job(exe)
    job.mkdir(parents=True, exist_ok=True)
    if (job / "state.json").exists():
        raise ValueError("There is already a pending launcher update")
    stage = job / "stage"
    stage.mkdir(exist_ok=True)
    stage_zip(archive, stage)
    _write_state(job, {"phase": "prepared", "token": uuid.uuid4().hex,
                       "version": expected_version})


def _targets(exe):
    return (exe, exe.parent / WRAPPER, exe.parent / "launcher" / "config.json")


def _finish(job):
    (job / "state.json").unlink()
    for folder in ("stage", "backup"):
        for name in BACKUP_NAMES:
            try:
                (job / folder / name).unlink(missing_ok=True)
            except OSError:
                pass
    try:
        (job / "ready").unlink(missing_ok=True)
    except OSError:
        pass


def _record(job, result):
    with (job.parent / "upgrade.log").open("a", encoding="utf-8") as log:
        log.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {result}\n")


def _restore(exe, job, state):
    for target, name, existed in zip(_targets(exe), BACKUP_NAMES, state["existed"]):
        if existed:
            saved = job / "backup" / name
            temporary = job / "restore.tmp"
            shutil.copy2(saved, temporary)
            os.replace(temporary, target)
        else:
            target.unlink(missing_ok=True)


def install(exe, trial, restart):
    job = _job(exe)
    state = _read_state(job)
    if state["phase"] == "applying":
        if _is_ready(job, state["token"]):
            _finish(job)
            _record(job, "Recovered completed update")
            restart(exe)
            return True
        _restore(exe, job, state)
        result = "Recovered interrupted launcher update"
    else:
        try:
            backup = job / "backup"
            backup.mkdir(exist_ok=True)
            targets = _targets(exe)
            existed = [target.exists() for target in targets]
            for target, name, exists in zip(targets, BACKUP_NAMES, existed):
                if exists:
                    shutil.copy2(target, backup / name)
            state = {**state, "phase": "applying", "existed": existed}
            _write_state(job, state)
        except OSError as exc:
            _finish(job)
            _record(job, f"Could not prepare launcher backup: {exc}")
            restart(exe)
            return False
        try:
            for name, target in zip((EXE, WRAPPER), targets):
                os.replace(job / "stage" / name, target)
            ready = trial(exe, job)
        except OSError as exc:
            result = f"Launcher update failed: {exc}"
        else:
            if ready:
                _finish(job)
                _record(job, "Launcher update completed")
                return True
            result = "Launcher did not report GUI readiness"
        _restore(exe, job, state)
    _finish(job)
    _record(job, result + "; previous launcher restored")
    restart(exe)
    return False


def _is_ready(job, token):
    try:
        return (job / "ready").read_text(encoding="ascii") == token
    except OSError:
        return False


def mark_gui_ready(exe):
    from core.version import LAUNCHER_VERSION

    token = os.environ.pop(TRIAL_TOKEN, "")
    if not token:
        return
    job = _job(exe)
    try:
        state = _read_state(job)
        if state["token"] == token and state["version"] == LAUNCHER_VERSION:
            temporary = job / "ready.tmp"
            temporary.write_text(token, encoding="ascii")
            os.replace(temporary, job / "ready")
    except OSError:
        pass


def _install_identity(directory):
    return hashlib.sha256(os.path.normcase(str(directory)).encode("utf-8")).hexdigest()


def isolated_gui_lock_name(directory):
    return f"comfyui-launcher-isolated-{_install_identity(directory)}.lock"


def _worker_lock(exe):
    identity = _install_identity(exe.parent)
    return SingletonLock(f"comfyui-launcher-update-{identity}.lock")


def start_pending(exe):
    job = _job(exe)
    if not (job / "state.json").is_file():
        cleanup_worker(exe)
        return False
    token = os.environ.get(TRIAL_TOKEN)
    if token and _read_state(job)["token"] == token:
        return False
    lock = _worker_lock(exe)
    if not lock.acquire():
        return True
    try:
        worker = job / "worker.exe"
        with exe.open("rb") as source, worker.open("wb") as output:
            shutil.copyfileobj(source, output)
        subprocess.Popen([worker, WORKER_ARG, exe, str(os.getpid())],
                         cwd=exe.parent, close_fds=True)
    finally:
        lock.release()
    return True


def cleanup_worker(exe):
    job = _job(exe)
    if not (job / "state.json").exists():
        try:
            (job / "worker.exe").unlink(missing_ok=True)
        except OSError:
            pass


def _launch(exe, token=""):
    env = os.environ.copy()
    env.pop(TRIAL_TOKEN, None)
    if token:
        env[TRIAL_TOKEN] = token
    return subprocess.Popen([exe], cwd=exe.parent, env=env, close_fds=True)


def _trial(exe, job):
    token = _read_state(job)["token"]
    process = _launch(exe, token)
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline and process.poll() is None:
        if _is_ready(job, token):
            return True
        time.sleep(0.15)
    if process.poll() is None:
        process.kill()
        process.wait(timeout=15)
    return False


def run_worker(exe, parent_pid):
    import psutil

    exe = exe.resolve()
    lock = _worker_lock(exe)
    if not lock.acquire():
        # The launching process may still be releasing its short-lived lock.
        time.sleep(0.4)
        if not lock.acquire():
            return 0
    try:
        job = _job(exe)
        try:
            parent = psutil.Process(parent_pid)
            if Path(parent.exe()).resolve() == exe:
                parent.wait(timeout=45)
        except psutil.NoSuchProcess:
            pass
        if (job / "state.json").is_file():
            return 0 if install(exe, _trial, _launch) else 1
        return 0
    except (OSError, ValueError, psutil.Error, subprocess.TimeoutExpired) as exc:
        _record(_job(exe), f"Update interrupted: {exc}")
        return 1
    finally:
        lock.release()


def is_packaged():
    import sys

    try:
        compiled = __compiled__ is not None
    except NameError:
        compiled = False
    return sys.platform == "win32" and (compiled or getattr(sys, "frozen", False))


def public_key():
    try:
        path = Path(__file__).resolve().parent.parent / "build_parameters.json"
        return json.loads(path.read_text(encoding="utf-8")).get("update_public_key", "")
    except (OSError, ValueError, AttributeError):
        return ""


def current_executable():
    """Read the physical process image. A boxed Nuitka build may report python.exe."""
    import psutil

    try:
        return Path(psutil.Process().exe()).resolve(strict=True)
    except psutil.Error as exc:
        raise OSError("Could not locate the running launcher executable") from exc
