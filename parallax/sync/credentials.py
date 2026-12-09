"""One Tandem CLI session per ledger, with no bearer secrets in SQLite."""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import stat
import subprocess
import sys
import tempfile
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, cast
from uuid import uuid4


class Keyring(Protocol):
    def get_password(self, service: str, username: str) -> str | None: ...
    def set_password(self, service: str, username: str, password: str) -> None: ...
    def delete_password(self, service: str, username: str) -> None: ...


def _keyring() -> Keyring | None:
    try:
        backend = importlib.import_module("keyring").get_keyring()
    except Exception:
        return None
    if type(backend).__module__.startswith(
        (
            "keyring.backends.Windows",
            "keyring.backends.macOS",
            "keyring.backends.SecretService",
            "keyring.backends.kwallet",
        )
    ):
        return cast(Keyring, backend)
    return None


# A cold PowerShell start on a busy Windows host (CI runners, antivirus scans) can take
# well over the old 10 seconds. Failing closed is still right: no secret is written until
# the directory is restricted.
_ACL_TIMEOUT_S = 60


@dataclass(frozen=True, slots=True)
class Credentials:
    origin: str
    token: str = field(repr=False)


def _private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    if path.is_symlink() or not path.is_dir():
        raise OSError("The Tandem credential directory must be a private, local directory.")
    if sys.platform != "win32":
        if path.stat().st_uid != os.getuid():
            raise OSError("The Tandem credential directory belongs to another user.")
        path.chmod(0o700)
        return
    if getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise OSError("The Tandem credential directory must not be a reparse point.")
    script = r"""
    $ErrorActionPreference = 'Stop'
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($identity)
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $identity, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    [IO.DirectoryInfo]::new($env:PARALLAX_CREDENTIAL_DIRECTORY).SetAccessControl($acl)
    """
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                base64.b64encode(script.encode("utf-16-le")).decode("ascii"),
            ],
            env={**os.environ, "PARALLAX_CREDENTIAL_DIRECTORY": str(path)},
            capture_output=True,
            timeout=_ACL_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError(
            "Restricting the Tandem credential directory timed out; nothing was stored."
        ) from exc
    if result.returncode:
        raise OSError("Could not restrict the Tandem credential directory to the current user.")


def _write_atomic(path: Path, data: dict[str, str]) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as tmp:
        temporary = Path(tmp.name)
        try:
            json.dump(data, tmp, ensure_ascii=True)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            temporary.replace(path)
        finally:
            tmp.close()
            temporary.unlink(missing_ok=True)


class CredentialStore:
    def __init__(self, root: Path) -> None:
        self.directory = root / "sync-credentials"
        self.profile = self.directory / "session.json"
        self.service = "parallax-tandem-" + hashlib.sha256(os.fsencode(root)).hexdigest()

    def _profile(self) -> dict[str, str]:
        if not self.directory.exists():
            return {}
        _private_directory(self.directory)
        try:
            if self.profile.is_symlink():
                raise OSError("The Tandem credential profile must be a regular file.")
            if sys.platform != "win32" and self.profile.exists():
                info = self.profile.stat()
                if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                    raise OSError("The Tandem credential profile is accessible to other users.")
            data = json.loads(self.profile.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError:
            raise ValueError(
                "The Tandem credential profile is invalid. Run parallax sync login."
            ) from None
        if not isinstance(data, dict) or any(not isinstance(value, str) for value in data.values()):
            raise ValueError("The Tandem credential profile is invalid. Run parallax sync login.")
        return cast(dict[str, str], data)

    def load(self) -> Credentials:
        profile = self._profile()
        token = profile.get("token")
        if slot := profile.get("keyring"):
            backend = _keyring()
            try:
                token = backend.get_password(self.service, slot) if backend else None
            except Exception:
                token = None
        if not profile.get("origin") or not token:
            raise ValueError("No Tandem session is available. Run parallax sync login.")
        return Credentials(profile["origin"], token)

    def save(self, credentials: Credentials) -> str:
        previous = self._profile()
        _private_directory(self.directory)
        backend = _keyring()
        previous_backend = backend
        data = {"origin": credentials.origin}
        slot = uuid4().hex
        if backend is not None:
            try:
                backend.set_password(self.service, slot, credentials.token)
            except Exception:
                backend = None
        if backend is None:
            data["token"] = credentials.token
        else:
            data["keyring"] = slot
        try:
            _write_atomic(self.profile, data)
        except OSError:
            self._delete_slot(backend, data.get("keyring"))
            raise
        self._delete_slot(previous_backend, previous.get("keyring"))
        return "keyring" if backend else "private_file"

    def _delete_slot(self, backend: Keyring | None, slot: str | None) -> None:
        if backend is not None and slot is not None:
            with suppress(Exception):
                backend.delete_password(self.service, slot)
