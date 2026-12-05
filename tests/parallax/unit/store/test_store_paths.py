from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from parallax.store import paths
from parallax.store.errors import UnsafeLocationError
from parallax.store.paths import ensure_store_root, store_root, unsafe_reason

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def local(_path: Path) -> str | None:
    return "ext4"


def test_store_root_honours_parallax_home(tmp_path: Path) -> None:
    assert store_root({"PARALLAX_HOME": str(tmp_path / "x")}) == tmp_path / "x"


def test_store_root_defaults_under_prism_config_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PARALLAX_HOME")
    assert store_root() == Path(os.environ["PRISM_CONFIG_HOME"]) / "parallax"


def test_root_is_created(parallax_home: Path) -> None:
    assert not parallax_home.exists()
    assert ensure_store_root(fs_type=local) == parallax_home.absolute()
    assert parallax_home.is_dir()


@pytest.mark.parametrize(
    ("folder", "provider"),
    [
        ("Dropbox", "Dropbox"),
        ("Dropbox (Work)", "Dropbox"),
        ("OneDrive", "OneDrive"),
        ("OneDrive - Contoso", "OneDrive"),
        ("iCloud Drive", "iCloud"),
        ("Mobile Documents", "iCloud"),
        ("Google Drive", "Google Drive"),
        ("CloudStorage", "CloudStorage"),
    ],
)
def test_cloud_sync_folders_are_refused(tmp_path: Path, folder: str, provider: str) -> None:
    target = tmp_path / folder / "parallax"
    with pytest.raises(UnsafeLocationError, match=provider) as exc:
        ensure_store_root(target, fs_type=local)
    assert "PARALLAX_HOME" in str(exc.value)
    assert not target.exists()


def test_onedrive_env_folder_is_refused(tmp_path: Path) -> None:
    onedrive = tmp_path / "Documents-synced"
    reason = unsafe_reason(
        onedrive / "parallax", environ={"OneDriveCommercial": str(onedrive)}, fs_type=local
    )
    assert reason is not None and "OneDrive" in reason


def test_unc_paths_are_refused() -> None:
    reason = unsafe_reason(Path("//server/share/parallax"), environ={}, fs_type=local)
    assert reason is not None and "network" in reason


@pytest.mark.parametrize("fstype", ["nfs4", "cifs", "smbfs", "fuse.sshfs", "remote"])
def test_network_filesystems_are_refused(tmp_path: Path, fstype: str) -> None:
    with pytest.raises(UnsafeLocationError, match=fstype):
        ensure_store_root(tmp_path / "p", fs_type=lambda _p: fstype)


def test_unknown_filesystem_is_allowed(tmp_path: Path) -> None:
    assert ensure_store_root(tmp_path / "p", fs_type=lambda _p: None).is_dir()


def test_similar_names_are_not_cloud_folders(tmp_path: Path) -> None:
    assert unsafe_reason(tmp_path / "dropboxes" / "my-drive", environ={}, fs_type=local) is None


def test_root_that_is_a_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x")
    with pytest.raises(UnsafeLocationError, match="not a directory"):
        ensure_store_root(target, fs_type=local)


@posix_only
def test_root_is_owner_only(tmp_path: Path) -> None:
    root = ensure_store_root(tmp_path / "new", fs_type=local)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


@posix_only
def test_existing_open_root_is_tightened(tmp_path: Path) -> None:
    root = tmp_path / "open"
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    ensure_store_root(root, fs_type=local)
    assert stat.S_IMODE(root.stat().st_mode) == 0o700


def test_mount_point_decoding() -> None:
    assert paths._decode_mount("/mnt/my\\040share") == "/mnt/my share"


@pytest.mark.skipif(sys.platform == "win32", reason="mount table lookup is POSIX")
def test_longest_mount_prefix_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    table = [("/", "ext4"), ("/home", "ext4"), ("/home/me/net", "nfs4")]
    monkeypatch.setattr(paths, "_mount_table", lambda: table)
    assert paths.filesystem_type(Path("/home/me/net/x/parallax")) == "nfs4"
    assert paths.filesystem_type(Path("/home/me/local")) == "ext4"
    assert paths.filesystem_type(Path("/home/me/network")) == "ext4"  # not a path prefix
