"""App-data directory for the local store (decision D8; v5 §9).

The root is ``<prism config home>/parallax/``, overridable with ``PARALLAX_HOME``.

* POSIX: the root is created ``0700`` and tightened to ``0700`` if it already exists
  with group or other bits; a root owned by another user is refused.
* Windows: the root inherits the user profile ACL. Parallax does not rewrite ACLs;
  keep ``PARALLAX_HOME`` inside your own profile.

The store refuses to live on a network filesystem or inside a cloud-sync folder
(Dropbox, OneDrive, iCloud Drive, Google Drive, macOS CloudStorage): SQLite locking
and WAL are unreliable there, and syncing would copy private capture off the machine.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path, PurePath

from parallax.flags import prism_config_home
from parallax.store.errors import UnsafeLocationError

NETWORK_FS_TYPES = frozenset(
    {
        "nfs",
        "nfs4",
        "cifs",
        "smbfs",
        "smb3",
        "afpfs",
        "webdav",
        "davfs",
        "fuse.davfs",
        "fuse.sshfs",
        "sshfs",
        "9p",
        "afs",
        "ncpfs",
        "fuse.rclone",
        "fuse.gcsfuse",
        "fuse.s3fs",
        "remote",  # Windows mapped network drive
    }
)

ONEDRIVE_ENV_VARS = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")

FsTypeLookup = Callable[[Path], str | None]


def store_root(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    override = env.get("PARALLAX_HOME")
    if override:
        return Path(override).expanduser()
    return prism_config_home() / "parallax"


def _cloud_component(part: str) -> str | None:
    lowered = part.lower()
    if lowered == "dropbox" or lowered.startswith("dropbox ("):
        return "Dropbox"
    if lowered.startswith("onedrive"):
        return "OneDrive"
    if lowered in ("icloud drive", "mobile documents") or lowered.startswith("icloud~"):
        return "iCloud Drive"
    if lowered in ("google drive", "googledrive"):
        return "Google Drive"
    if lowered == "cloudstorage":
        return "a macOS CloudStorage provider"
    return None


def _is_within(path: PurePath, parent: PurePath) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _decode_mount(text: str) -> str:
    # /proc/mounts escapes space, tab, newline and backslash as octal.
    for code, char in (("\\040", " "), ("\\011", "\t"), ("\\012", "\n"), ("\\134", "\\")):
        text = text.replace(code, char)
    return text


def _mount_table() -> list[tuple[str, str]]:
    """(mount point, filesystem type) pairs, best effort; empty when unknown."""
    if sys.platform.startswith("linux"):
        try:
            lines = Path("/proc/self/mounts").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        table = []
        for line in lines:
            parts = line.split()
            if len(parts) >= 3:
                table.append((_decode_mount(parts[1]), parts[2].lower()))
        return table
    if sys.platform == "darwin":
        try:
            out = subprocess.run(
                ["/sbin/mount"], capture_output=True, text=True, timeout=1, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        table = []
        for line in out.splitlines():
            # "//user@server/share on /Volumes/share (smbfs, nodev, ...)"
            if " on " not in line or "(" not in line:
                continue
            point = line.split(" on ", 1)[1].rsplit(" (", 1)[0]
            fstype = line.rsplit("(", 1)[1].split(",", 1)[0].strip(" )").lower()
            table.append((point, fstype))
        return table
    return []


def filesystem_type(path: Path) -> str | None:
    """Filesystem type of the mount holding ``path``; ``None`` when unknown."""
    if sys.platform == "win32":
        import ctypes

        drive = path.drive
        if not drive or drive.startswith("\\\\"):
            return "remote" if drive.startswith("\\\\") else None
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")
        return "remote" if drive_type == 4 else "local"  # DRIVE_REMOTE == 4
    best: tuple[int, str] | None = None
    for point, fstype in _mount_table():
        mount = PurePath(point)
        if _is_within(path, mount) and (best is None or len(mount.parts) > best[0]):
            best = (len(mount.parts), fstype)
    return best[1] if best else None


def unsafe_reason(
    path: Path,
    *,
    environ: Mapping[str, str] | None = None,
    fs_type: FsTypeLookup = filesystem_type,
) -> str | None:
    """Why ``path`` must not hold the store, or ``None`` if it looks safe."""
    env = os.environ if environ is None else environ
    text = str(path)
    if text.startswith(("\\\\", "//")):
        return f"{path} is a network (UNC) path"
    for part in path.parts:
        provider = _cloud_component(part)
        if provider:
            return f"{path} is inside a {provider} folder that syncs to the cloud"
    for var in ONEDRIVE_ENV_VARS:
        root = env.get(var)
        if root and _is_within(PurePath(os.path.normcase(text)), PurePath(os.path.normcase(root))):
            return f"{path} is inside the OneDrive folder {root}"
    kind = fs_type(path)
    if kind is not None and kind in NETWORK_FS_TYPES:
        return f"{path} is on a network filesystem ({kind})"
    return None


def _existing_ancestor(path: Path) -> Path:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return path


def ensure_store_root(
    root: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    fs_type: FsTypeLookup = filesystem_type,
) -> Path:
    """Validate and create the store root; return its absolute path."""
    target = (root or store_root(environ)).absolute()
    resolved = _existing_ancestor(target).resolve() / target.relative_to(_existing_ancestor(target))
    reason = unsafe_reason(resolved, environ=environ, fs_type=fs_type)
    if reason:
        raise UnsafeLocationError(
            f"refusing to open the Parallax store: {reason}. "
            "Set PARALLAX_HOME to a local folder that is not synced."
        )
    if target.exists() and not target.is_dir():
        raise UnsafeLocationError(f"store root {target} exists and is not a directory")
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    if sys.platform != "win32":
        st = target.stat()
        if st.st_uid != os.getuid():
            raise UnsafeLocationError(f"store root {target} is owned by another user")
        if st.st_mode & 0o077:
            target.chmod(0o700)
    return target
