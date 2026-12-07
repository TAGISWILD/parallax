"""Explicit copy-only recovery of the one known experimental understanding lineage.

Never opened by normal migrations. Source is read-only; unknown schemas fail
closed. Legacy tool payloads are sanitised; old sources retain NULL integrity anchors.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from contextlib import closing
from importlib import resources
from pathlib import Path
from typing import Any

from parallax.contracts import CONTRACT_VERSION
from parallax.contracts.schema import load_schema
from parallax.contracts.understanding import WITHHELD_MARK
from parallax.store.limits import DB_FILENAME
from parallax.store.migrate import MIGRATIONS, read_store_id, read_version, split_statements
from parallax.store.paths import unsafe_reason
from parallax.understanding.capture import TOOL_ACTIVITY, _tool_name

INCOMPLETE = ".conversion-incomplete"
MAX_AUX_BYTES = 16 << 20


def schema(conn: sqlite3.Connection) -> dict[str, tuple[str, str, tuple[str, ...]]]:
    out = {}
    for kind, name, table, sql in conn.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL"
    ):
        # Preserve quoted literals and identifier boundaries; ignore comments and
        # formatting only. No user-defined schema may sneak through by table name.
        tokens = re.findall(
            r"--[^\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|`(?:``|[^`])*`|\[[^\]]*\]|[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[^\s]",
            sql,
        )
        out[name] = (kind, table, tuple(t for t in tokens if not t.startswith(("--", "/*"))))
    return out


def reference(version: int, *, legacy: bool) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    names = [m.name for m in MIGRATIONS[: 5 if legacy else version]]
    if legacy:
        names += ["legacy_understanding_v6.sql"]
        if version == 7:
            names += ["legacy_transcripts_v7.sql"]
    for name in names:
        sql = (
            resources.files("parallax.contracts.schema").joinpath(name).read_text(encoding="utf-8")
        )
        for statement in split_statements(sql):
            conn.execute(statement)
    return conn


def _private(path: Path, *, directory: bool = False) -> None:
    info = path.lstat()
    ordinary = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)
    if not ordinary or getattr(info, "st_file_attributes", 0) & 0x400:
        raise ValueError("conversion paths must be ordinary private files/directories")
    if not directory and info.st_nlink != 1:
        raise ValueError("conversion refuses hardlinks")
    if sys.platform != "win32" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ValueError("conversion paths must be owner-only")


def _location(path: Path) -> None:
    # Resolve system aliases (e.g. macOS /var -> /private/var), but refuse links
    # in the store itself and recheck resolved sync/network ancestry.
    reason = unsafe_reason(path) or unsafe_reason(path.resolve())
    if reason:
        raise ValueError("unsafe conversion location: " + reason)


def _publish(staging: Path, destination: Path) -> None:
    """Atomic rename with NO replacement, including an empty existing directory."""
    result = 0
    if sys.platform == "win32":
        os.rename(staging, destination)  # Windows rename refuses existing targets.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        rename = libc.renamex_np
        rename.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = rename(os.fsencode(staging), os.fsencode(destination), 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rename = libc.renameat2
        rename.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_uint,
        ]
        result = rename(-100, os.fsencode(staging), -100, os.fsencode(destination), 1)
    else:
        raise OSError("atomic no-replace publication unavailable on this platform")
    if result != 0:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise FileExistsError(code, "conversion destination already exists")
        raise OSError(code, "atomic no-replace publication failed")


def _rebuild_understanding(target: sqlite3.Connection, canonical: sqlite3.Connection) -> None:
    """Revalidate every field under current CHECKs, preserving historical ownership.

    Install the holder-at-insert trigger only AFTER historical rows have been
    copied: their author need not hold the task today. Current DDL must exactly
    match the legacy column contract, so an upstream change forces a new review.
    """
    columns = [r[1] for r in target.execute("PRAGMA table_info(understanding_revision)")]
    if columns != [r[1] for r in canonical.execute("PRAGMA table_info(understanding_revision)")]:
        raise ValueError("understanding column contract changed")
    objects = canonical.execute(
        "SELECT type,name,sql FROM sqlite_master WHERE tbl_name='understanding_revision' AND sql IS NOT NULL ORDER BY type,name"
    ).fetchall()
    for kind, name, _sql in objects:
        if kind != "table":
            target.execute(f'DROP {kind} "{name}"')
    target.execute("ALTER TABLE understanding_revision RENAME TO old_understanding_revision")
    target.execute(next(sql for kind, name, sql in objects if kind == "table"))
    projection = ",".join('"' + c + '"' for c in columns)
    target.execute(
        f"INSERT INTO understanding_revision ({projection}) SELECT {projection} FROM old_understanding_revision ORDER BY task_id,revision_no"
    )
    target.execute("DROP TABLE old_understanding_revision")
    for kind, _name, sql in objects:
        if kind != "table":
            target.execute(sql)


def _sanitise_tools(target: sqlite3.Connection) -> int:
    rows = target.execute(
        "SELECT session_id,line,part,kind,tool,withheld FROM transcript_entry WHERE kind IN ('tool_call','tool_result')"
    ).fetchall()
    for session, line, part, kind, tool, withheld in rows:
        target.execute(
            "UPDATE transcript_entry SET text=?,tool=?,withheld=? WHERE session_id=? AND line=? AND part=?",
            (
                WITHHELD_MARK if kind == "tool_result" else TOOL_ACTIVITY,
                _tool_name(tool),
                1 if kind == "tool_result" else withheld,
                session,
                line,
                part,
            ),
        )
    return len(rows)


def _table_hash(
    conn: sqlite3.Connection, table: str, columns: list[str] | None = None
) -> tuple[int, str]:
    def quote(s: str) -> str:
        return '"' + s.replace('"', '""') + '"'

    wanted = "*" if columns is None else ",".join(quote(c) for c in columns)
    count = (
        len(columns)
        if columns
        else len(conn.execute(f"PRAGMA table_info({quote(table)})").fetchall())
    )
    digest = hashlib.sha256()
    total = 0
    for row in conn.execute(
        f"SELECT {wanted} FROM {quote(table)} ORDER BY "
        + ",".join(str(i + 1) for i in range(count))
    ):
        digest.update(
            json.dumps(
                row, ensure_ascii=True, default=lambda x: {"bytes": x.hex()}, separators=(",", ":")
            ).encode()
        )
        digest.update(b"\n")
        total += 1
    return total, digest.hexdigest()


def _auxiliary(source: Path) -> dict[str, bytes]:
    allowed = {
        DB_FILENAME,
        DB_FILENAME + "-wal",
        DB_FILENAME + "-shm",
        "migrate.lock",
        "backups",
        "delivery",
        "delivery.toml",
        "understanding-consent.toml",
    }
    if {p.name for p in source.iterdir()} - allowed:
        raise ValueError("unknown auxiliary files; review required before conversion")
    for suffix in ("-wal", "-shm"):
        sidecar = source / (DB_FILENAME + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            _private(sidecar)
    result = {}
    for relative in ("delivery.toml", "understanding-consent.toml", "delivery/receipts.jsonl"):
        path = source / relative
        if path.parent != source and path.parent.exists():
            _private(path.parent, directory=True)
            if {p.name for p in path.parent.iterdir()} - {"receipts.jsonl"}:
                raise ValueError("unknown delivery files")
        if not path.exists():
            if path.is_symlink():
                raise ValueError("conversion refuses broken symlinks")
            continue
        _private(path)
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            raw = stream.read(MAX_AUX_BYTES + 1)
            after = os.fstat(stream.fileno())
        current = path.lstat()
        if (
            len(raw) > MAX_AUX_BYTES
            or (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
            )
            != (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns)
            or (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns)
        ):
            raise ValueError("auxiliary file changed during conversion")
        result[relative] = raw
    return result


def convert(source: Path, destination: Path) -> dict[str, Any]:
    """Produce a verified new store. Does not switch clients or alter the source."""
    source = source.absolute()
    destination = destination.absolute()
    _location(source)
    _location(destination)
    _private(source, directory=True)
    _private(source / DB_FILENAME)
    if (
        destination.exists()
        or destination.is_symlink()
        or source.resolve() in destination.resolve().parents
    ):
        raise ValueError("destination must be new and outside the source store")
    # Private parent is an explicit prerequisite, never chmod an unrelated folder.
    _private(destination.parent, directory=True)
    auxiliary = _auxiliary(source)
    original = sqlite3.connect(
        (source / DB_FILENAME).as_uri() + "?mode=ro", uri=True, isolation_level=None
    )
    target: sqlite3.Connection | None = None
    staging: Path | None = None
    try:
        version = read_version(original)
        if version not in {6, 7}:
            raise ValueError("only the known experimental v6/v7 lineage is supported")
        with closing(reference(version, legacy=True)) as expected:
            expected_schema = schema(expected)
            if schema(original) != expected_schema:
                raise ValueError("unknown experimental schema; source unchanged")
        store_id = read_store_id(original)
        if (
            original.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or original.execute("PRAGMA foreign_key_check").fetchone()
        ):
            raise ValueError("source integrity check failed")
        data_version = original.execute("PRAGMA data_version").fetchone()[0]
        staging = Path(tempfile.mkdtemp(prefix=".parallax-conversion-", dir=destination.parent))
        marker = staging / INCOMPLETE
        marker.write_text("Do not open: copy-only conversion has not completed.\n")
        marker.chmod(0o600)
        target = sqlite3.connect(staging / DB_FILENAME, isolation_level=None)
        (staging / DB_FILENAME).chmod(0o600)
        deadline = time.monotonic() + 30

        def progress(status: int, remaining: int, total: int) -> None:
            if time.monotonic() > deadline:
                raise TimeoutError("conversion snapshot timed out")

        original.backup(target, pages=128, progress=progress, sleep=0.01)
        if schema(target) != expected_schema or schema(original) != expected_schema:
            raise ValueError("snapshot schema changed")
        tables = [
            r[0] for r in original.execute("SELECT name FROM sqlite_master WHERE type='table'")
        ]
        original_columns = {
            t: [r[1] for r in original.execute(f'PRAGMA table_info("{t}")')] for t in tables
        }
        before = {t: _table_hash(target, t) for t in tables}
        metadata = dict(target.execute("SELECT key,value FROM schema_meta"))
        target.execute("PRAGMA foreign_keys=OFF")
        target.execute("PRAGMA secure_delete=ON")
        target.execute("PRAGMA journal_mode=DELETE")
        target.execute("BEGIN EXCLUSIVE")
        try:
            for statement in split_statements(load_schema("006_working_notes.sql")):
                target.execute(statement)
            with closing(reference(CONTRACT_VERSION, legacy=False)) as canonical:
                _rebuild_understanding(target, canonical)
                if version == 7:
                    target.execute("ALTER TABLE transcript_source RENAME TO old_transcript_source")
                    target.execute(
                        canonical.execute(
                            "SELECT sql FROM sqlite_master WHERE name='transcript_source'"
                        ).fetchone()[0]
                    )
                    target.execute(
                        "INSERT INTO transcript_source(session_id,path,format,start_line,next_line,linked_at,updated_at) SELECT session_id,path,format,0,next_line,linked_at,updated_at FROM old_transcript_source"
                    )
                    target.execute("DROP TABLE old_transcript_source")
                else:
                    for name in ("008_transcripts.sql", "009_transcript_integrity.sql"):
                        for statement in split_statements(load_schema(name)):
                            target.execute(statement)
                for migration in MIGRATIONS[9:]:
                    for statement in split_statements(load_schema(migration.name)):
                        target.execute(statement)
                target.execute(
                    "UPDATE schema_meta SET value=? WHERE key='contract_version'",
                    (str(CONTRACT_VERSION),),
                )
                if schema(target) != schema(canonical):
                    raise ValueError("converted schema does not match current contract")
            if target.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("converted foreign keys failed")
            for table, prior in before.items():
                if table == "schema_meta":
                    continue
                if _table_hash(target, table, original_columns[table]) != prior:
                    raise ValueError("original rows were not preserved")
            metadata["contract_version"] = str(CONTRACT_VERSION)
            if dict(target.execute("SELECT key,value FROM schema_meta")) != metadata:
                raise ValueError("store metadata changed unexpectedly")
            sanitised = _sanitise_tools(target) if version == 7 else 0
            target.execute("COMMIT")
        except BaseException:
            target.execute("ROLLBACK")
            raise
        target.execute("VACUUM")
        if (
            target.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
            or read_store_id(target) != store_id
        ):
            raise ValueError("converted integrity or identity failed")
        # Refuse publication if old writers committed while the snapshot was made.
        if (
            original.execute("PRAGMA data_version").fetchone()[0] != data_version
            or _auxiliary(source) != auxiliary
        ):
            raise ValueError("source changed; stop old clients and retry to a new destination")
        for relative, raw in auxiliary.items():
            path = staging / relative
            path.parent.mkdir(mode=0o700, exist_ok=True)
            with path.open("xb") as stream:
                os.chmod(path, 0o600)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        target.close()
        target = None
        report = {
            "from_version": version,
            "to_version": CONTRACT_VERSION,
            "store_id": store_id,
            "counts": {t: n for t, (n, d) in before.items()},
            "source_unchanged": True,
            "legacy_transcripts": "tools_sanitised_sources_unverified_and_not_deliverable",
            "sanitised_tool_rows": sanitised,
            "backups": "retained_at_original_source",
            "clients_switched": False,
        }
        manifest = staging / "conversion.json"
        manifest.write_text(json.dumps(report, sort_keys=True, indent=2))
        manifest.chmod(0o600)
        # Windows requires write access to flush a file handle.
        with (staging / DB_FILENAME).open("r+b") as database_stream:
            os.fsync(database_stream.fileno())
        # Last check immediately before publication. This is detection, not a
        # writer fence: clients must remain stopped through the separate cutover.
        if (
            original.execute("PRAGMA data_version").fetchone()[0] != data_version
            or _auxiliary(source) != auxiliary
        ):
            raise ValueError("source changed before publication; stop clients and retry")
        with manifest.open("r+b") as manifest_stream:
            os.fsync(manifest_stream.fileno())
        marker.unlink()
        # Publication is all-or-nothing; handled failures remove our temporary
        # private snapshot so raw pre-sanitisation data is not duplicated.
        _publish(staging, destination)
        return report
    finally:
        if target is not None:
            target.close()
        original.close()
        if staging is not None and staging.exists():
            # Only the fresh directory created by this invocation is removed.
            # Never remove the original store or a published destination.
            _private(staging, directory=True)
            shutil.rmtree(staging)
