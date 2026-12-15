from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import nullcontext
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from typing import Any

from ..domain import ManagedPath, ProfileLayout, profile_identifier, validate_profile_index


STABLE_FROZEN_RUNTIME_ENV = "PLURA_DESKTOP_STABLE_RUNTIME"


@dataclass(frozen=True)
class DesktopLaunch:
    """Same-launch OS command; never a persistent proof or credential cache."""

    command: tuple[str, ...]
    environment: dict[str, str] = field(repr=False)
    cwd: Path


@dataclass(frozen=True)
class ProfileProcessState:
    """Observed profile data use, independent of occupancy of its derived executable."""

    pids: tuple[int, ...]
    data_in_use: bool
    runtime_in_use: bool
    identity: tuple[Path, int] | None = None

    @property
    def state(self) -> str:
        return "running" if self.pids else ("invalid" if self.data_in_use else "stopped")


class DesktopPlatform(ABC):
    platform_id: str

    def __init__(self, *, app_override: str | Path | None = None, home: str | Path | None = None):
        self.home = Path(home).expanduser() if home is not None else Path.home()
        self.app_override = Path(app_override).expanduser().resolve() if app_override else None

    @abstractmethod
    def layout(self, index: int) -> ProfileLayout:
        raise NotImplementedError

    @abstractmethod
    def protected_paths(self) -> tuple[Path, ...]:
        raise NotImplementedError

    @abstractmethod
    def resolve_executable(self, recorded: str | None = None) -> Path:
        raise NotImplementedError

    @abstractmethod
    def write_selector(
        self,
        layout: ProfileLayout,
        entrypoint: Path,
        package_dir: Path,
        executable: Path,
        *,
        runtime_executable: Path | None = None,
    ) -> None:
        raise NotImplementedError

    def default_shortcut(
        self, action: str, entrypoint: Path, package_dir: Path, *,
        runtime_executable: Path | None = None, yes: bool = False,
    ) -> None:
        raise RuntimeError("The optional default shortcut is supported only on macOS")

    @abstractmethod
    def running(self, layout: ProfileLayout) -> list[int]:
        raise NotImplementedError


    @abstractmethod
    def default_user_data(self) -> Path:
        raise NotImplementedError

    @abstractmethod
    def running_default(self) -> list[int]:
        raise NotImplementedError


    def profile_process_state(self, layout: ProfileLayout | None) -> ProfileProcessState:
        pids = tuple(self.running(layout) if layout is not None else self.running_default())
        return ProfileProcessState(pids, bool(pids), bool(pids))

    def profile_in_use(self, layout: ProfileLayout) -> bool:
        state = self.profile_process_state(layout)
        return state.data_in_use or state.runtime_in_use

    def target_process_identity(self, layout: ProfileLayout | None, recorded: str | None = None
                                ) -> tuple[Path, int] | None:
        executable = self.resolve_executable(recorded)
        pid = self.desktop_process_id(
            executable,
            user_data=layout.user_data if layout else self.default_user_data(),
            codex_home=layout.codex_home if layout else self.default_codex_home(),
        )
        return (executable, pid) if pid is not None else None

    def runtime_in_use(self, layout: ProfileLayout) -> bool:
        return bool(self.running(layout))

    def desktop_launch_spec(
        self, executable: Path, *, layout: ProfileLayout | None,
        rust_log: str | None = None,
    ) -> DesktopLaunch:
        """Build a direct-exec command for an already verified executable."""
        if self.platform_id not in {"linux", "windows"}:
            raise RuntimeError(f"Direct desktop launch is unsupported on {self.platform_id}")
        if layout is None:
            env = dict(os.environ)
            env["USERPROFILE" if self.platform_id == "windows" else "HOME"] = str(self.home)
            env["CODEX_HOME"] = str(self.default_codex_home())
            env["CODEX_ELECTRON_USER_DATA_PATH"] = str(self.default_user_data())
            command = [str(executable), "--user-data-dir=" + str(self.default_user_data())]
        else:
            env = self.sanitized_environment(layout)
            command = self.process_command(executable, layout)
        if rust_log:
            env["RUST_LOG"] = rust_log
        for key in ("CODEX_APP_SERVER_WS_URL", "CODEX_EXECUTABLE", "CODEX_EXECUTABLE_SHA256"):
            env.pop(key, None)
        return DesktopLaunch(tuple(command), env, self.home)

    def desktop_process_id(self, executable: Path, *,
                           user_data: Path | None = None, codex_home: Path | None = None) -> int | None:
        """Return the top-level desktop process for one exact app executable when observable.

        This is optional for platform adapters and identifies an existing app for normal
        activation or quit. An app PID does not prove Native tool readiness.
        """
        return None


    def request_desktop_activation(self, executable: Path, desktop_pid: int) -> None:
        raise RuntimeError(f"Desktop activation is not supported on {self.platform_id}")

    def request_desktop_quit(self, executable: Path, desktop_pid: int) -> None:
        """Ask one exact desktop process to quit through the platform's normal application lifecycle.

        Platforms must not implement this as an unconditional process kill. The official
        app owns shutdown of its Native engine.
        """
        raise RuntimeError(f"Normal desktop quit is not supported on {self.platform_id}")

    def pid_alive(self, pid: int) -> bool:
        if pid <= 0:
            return False
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def default_codex_home(self) -> Path:
        return self.home / ".codex"


    def show_launch_error(self, layout: ProfileLayout | None, error: Exception) -> None:
        print(f"{layout.display_name if layout else 'ChatGPT'} launch failed: {error}", file=os.sys.stderr)

    def selector_entry(self, layout: ProfileLayout) -> ManagedPath:
        return next(entry for entry in layout.managed if entry.role == "selector")

    def prepare_profile_runtime(
        self,
        layout: ProfileLayout,
        executable: Path,
        *,
        source_fingerprint: dict[str, str],
        profile_running: bool,
    ) -> Path:
        """Prepare and return the verified platform-specific desktop executable.

        Generic platforms launch the recorded executable directly. macOS overrides this to keep a
        byte-identical signed runtime bundle at a distinct application URL so LaunchServices can
        distinguish managed profiles from the official default ChatGPT application.
        The resulting executable Path is not a Boolean rebuild indicator.
        Lifecycle diagnostics must independently observe reconciliation.
        """
        return self.profile_executable(layout, executable, source_fingerprint=source_fingerprint)

    def profile_executable(
        self,
        layout: ProfileLayout,
        executable: Path,
        *,
        source_fingerprint: dict[str, str],
    ) -> Path:
        return executable

    def remove_profile_runtime(self, layout: ProfileLayout) -> None:
        """Remove only platform-generated per-profile runtime artifacts."""

    def tool_lifecycle_diagnostic_rust_log(self) -> str | None:
        """Return an adapter-scoped structural trace filter when explicitly supported."""
        return None

    def selector_health(self, layout: ProfileLayout) -> str:
        """Read-only app-launcher integrity, without loading user profile data.

        Platform adapters with a structured desktop bundle may override this
        probe. An 'unknown' result MUST NOT authorize automatic mutation.
        """
        return "unknown"

    def managed_runtime_health(self, layout: ProfileLayout) -> str:
        """Read-only derived-app integrity; not a signature/credential check."""
        return "unknown"

    def runtime_generation(self, layout: ProfileLayout) -> tuple[int, int] | None:
        """Cheap, advisory generation of derived code, never user data.

        This is strictly diagnostic evidence; callers must still use the
        platform's signed runtime verification to authorize execution.
        """
        return None

    def update_guard(self, layout: ProfileLayout):
        """Scope update/launcher writes to one physical writer.

        Platforms may implement an OS advisory lock on an existing owned
        directory. Default adapters retain their original behavior; no
        cross-platform global mutex is implied by this default.
        """
        return nullcontext()

    def write_control_cli(
        self,
        metadata: Path,
        entrypoint: Path,
        package_dir: Path,
        *,
        runtime_executable: Path | None = None,
    ) -> Path:
        runtime = metadata / "control-runtime"
        if runtime_executable is None:
            staging = Path(tempfile.mkdtemp(prefix=".control-runtime-next-", dir=metadata))
            backup = staging.with_name(staging.name.replace("-next-", "-old-", 1))
            swapped = False
            try:
                # Build the replacement without touching the currently executing control runtime.
                # This matters when `plura-desktop refresh` is itself running from control-runtime.
                self.copy_runtime(staging, entrypoint, package_dir)
                if runtime.exists():
                    if self._is_linklike(runtime) or not runtime.is_dir() or not self.is_owned(runtime):
                        raise RuntimeError(f"Runtime directory is unsafe or replaced: {runtime}")
                    self.ensure_no_mounts(runtime)
                    runtime.rename(backup)
                try:
                    staging.rename(runtime)
                    swapped = True
                except Exception:
                    if backup.exists() and not runtime.exists():
                        backup.rename(runtime)
                    raise
                if backup.exists():
                    self.ensure_no_mounts(backup)
                    shutil.rmtree(backup)
            finally:
                if not swapped and staging.exists():
                    self.ensure_no_mounts(staging)
                    shutil.rmtree(staging)
        else:
            if not runtime_executable.is_file():
                raise RuntimeError(f"Standalone Plura runtime executable is missing: {runtime_executable}")
            if runtime.exists():
                if self._is_linklike(runtime) or not runtime.is_dir() or not self.is_owned(runtime):
                    raise RuntimeError(f"Runtime directory is unsafe or replaced: {runtime}")
                self.ensure_no_mounts(runtime)
                shutil.rmtree(runtime)
        helper = metadata / "plura-desktop"
        if helper.exists():
            if self._is_linklike(helper) or not helper.is_file() or not self.is_owned(helper):
                raise RuntimeError(f"Control CLI is unsafe or replaced: {helper}")
        temporary_helper = metadata / f".plura-desktop-{os.getpid()}.tmp"
        if runtime_executable is None:
            command = f'{shlex.quote(sys.executable)} "$(dirname "$0")/control-runtime/plura_desktop_cli.py"'
            launch = f'exec {command} "$@"'
        else:
            command = shlex.quote(str(runtime_executable))
            stable = shlex.quote(str(runtime_executable))
            launch = f'{STABLE_FROZEN_RUNTIME_ENV}={stable} exec {command} "$@"'
        temporary_helper.write_text(
            "#!/bin/sh\n"
            "set -eu\n"
            f"{launch}\n",
            encoding="utf-8",
        )
        temporary_helper.chmod(0o700)
        os.replace(temporary_helper, helper)
        return helper

    def managed_roots(self) -> tuple[Path, ...]:
        return (self.home,)

    @staticmethod
    def _is_linklike(path: Path) -> bool:
        if path.is_symlink():
            return True
        is_junction = getattr(path, "is_junction", None)
        return bool(is_junction and is_junction())

    def assert_safe_ancestry(self, path: Path) -> None:
        roots = [
            root
            for root in self.managed_roots()
            if path == root or root in path.parents
        ]
        if not roots:
            raise RuntimeError(f"Managed path is outside platform user roots: {path}")
        root = max(roots, key=lambda item: len(item.parts))
        candidate = path
        while candidate != root:
            if candidate.exists() and self._is_linklike(candidate):
                raise RuntimeError(f"Symlink/junction path refused: {candidate}")
            candidate = candidate.parent

    def is_owned(self, path: Path) -> bool:
        if os.name == "nt" or not hasattr(os, "getuid"):
            return True
        return path.stat().st_uid == os.getuid()

    def identity(self, path: Path) -> dict[str, Any]:
        value = path.stat()
        return {"kind": "stat", "device": int(value.st_dev), "inode": int(value.st_ino)}

    def valid_identity(self, value: object) -> bool:
        return (
            isinstance(value, dict)
            and value.get("kind") == "stat"
            and isinstance(value.get("device"), int)
            and isinstance(value.get("inode"), int)
            and value["inode"] > 0
        )

    def fingerprint(self, executable: Path) -> dict[str, str]:
        if not executable.is_file():
            raise RuntimeError(f"ChatGPT executable missing: {executable}")
        digest = hashlib.sha256()
        with executable.open("rb") as file:
            for block in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(block)
        return {"executable_sha256": digest.hexdigest()}

    def sanitized_environment(self, layout: ProfileLayout) -> dict[str, str]:
        keys = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP")
        env = {key: os.environ[key] for key in keys if os.environ.get(key)}
        env["HOME"] = str(self.home)
        env["CODEX_HOME"] = str(layout.codex_home)
        env["CODEX_ELECTRON_USER_DATA_PATH"] = str(layout.user_data)
        return env

    def _generic_layout(
        self,
        index: int,
        *,
        selector: Path,
        codex_home: Path,
        user_data: Path,
        metadata: Path,
        selector_kind: str,
        runtime: Path | None = None,
    ) -> ProfileLayout:
        index = validate_profile_index(index)
        display_name = f"ChatGPT Profile {index}"
        managed = [
            ManagedPath("selector", selector, selector_kind),
            ManagedPath("codex_home", codex_home, "directory"),
            ManagedPath("user_data", user_data, "directory"),
        ]
        if runtime is not None:
            managed.append(ManagedPath("runtime", runtime, "directory"))
        return ProfileLayout(
            index=index,
            identifier=profile_identifier(index),
            display_name=display_name,
            selector=selector,
            codex_home=codex_home,
            user_data=user_data,
            metadata=metadata,
            manifest=metadata / f"profile-{index}-install-manifest.json",
            managed=tuple(managed),
        )

    def copy_runtime(self, runtime: Path, entrypoint: Path, package_dir: Path) -> None:
        self.reset_runtime(runtime)
        shutil.copy2(entrypoint, runtime / "plura_desktop_cli.py")
        shutil.copytree(
            package_dir,
            runtime / "plura_desktop",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        if os.name != "nt":
            (runtime / "plura_desktop_cli.py").chmod(0o700)

    def reset_runtime(self, runtime: Path) -> None:
        if runtime.exists():
            if self._is_linklike(runtime) or not runtime.is_dir() or not self.is_owned(runtime):
                raise RuntimeError(f"Runtime directory is unsafe or replaced: {runtime}")
        runtime.mkdir(parents=True, exist_ok=True)
        for child in list(runtime.iterdir()):
            if child.is_symlink() or child.is_file():
                child.unlink()
            elif child.is_dir():
                self.ensure_no_mounts(child)
                shutil.rmtree(child)
            else:
                raise RuntimeError(f"Unexpected runtime entry: {child}")

    def ensure_no_mounts(self, path: Path) -> None:
        if not path.is_dir():
            return
        for root, dirs, _ in os.walk(path, followlinks=False):
            if os.path.ismount(root):
                raise RuntimeError(f"Mounted subtree refused: {root}")
            for directory in dirs:
                candidate = Path(root) / directory
                if not candidate.is_symlink() and os.path.ismount(candidate):
                    raise RuntimeError(f"Mounted subtree refused: {candidate}")

    def remove_managed(self, entry: ManagedPath) -> None:
        path = entry.path
        if entry.kind == "directory":
            self.ensure_no_mounts(path)
            shutil.rmtree(path)
        else:
            path.unlink()

    def check_kind(self, entry: ManagedPath) -> bool:
        if entry.kind == "directory":
            return entry.path.is_dir()
        return entry.path.is_file()

    def process_command(self, executable: Path, layout: ProfileLayout) -> list[str]:
        return [str(executable), "--user-data-dir=" + str(layout.user_data)]


    def launch(self, layout: ProfileLayout, executable: Path, *, rust_log: str | None) -> None:
        self._launch_desktop(executable, layout=layout, rust_log=rust_log)

    def launch_default(self, executable: Path) -> None:
        self._launch_desktop(executable, layout=None)

    def _launch_desktop(self, executable: Path, *, layout: ProfileLayout | None,
                        rust_log: str | None = None) -> None:
        spec = self.desktop_launch_spec(executable, layout=layout, rust_log=rust_log)
        options = ({"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                    | getattr(subprocess, "DETACHED_PROCESS", 0)}
                   if self.platform_id == "windows" else {"start_new_session": True})
        subprocess.Popen(spec.command, env=spec.environment, cwd=spec.cwd,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **options)
