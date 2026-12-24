"""Read-only migration inventory, without importing or running Apex sources."""
import ast
import hashlib
import os
import stat
from .errors import FoundryError
from .io import plain_path


MAX_SOURCE_BYTES = 1024 * 1024


def _regular_source(info):
    return (stat.S_ISREG(info.st_mode)
            and not (getattr(info, "st_file_attributes", 0) & 0x400))


def _file_id(info):
    return info.st_dev, info.st_ino


def _handle_version(info):
    # Compare timestamps only between descriptor stats, rather than mixing
    # potentially stale Windows pathname metadata with an opened handle.
    return (*_file_id(info), info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _source_open(path, flags):
    return os.open(path, flags | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))


def _source_changed():
    return FoundryError("apex_source_changed", "Selected Apex source changed during inventory.")


def _capture_source(path):
    selected = path.lstat()
    if not _regular_source(selected):
        raise FoundryError("apex_source_invalid", "Apex source must be a regular non-reparse file.")
    if selected.st_size > MAX_SOURCE_BYTES:
        raise FoundryError("source_bound", "Apex source exceeds the migration-review bound.")
    try:
        with open(path, "rb", opener=_source_open) as stream:
            before = os.fstat(stream.fileno())
            if not _regular_source(before) or _file_id(before) != _file_id(selected):
                raise _source_changed()
            if before.st_size > MAX_SOURCE_BYTES:
                raise FoundryError("source_bound", "Apex source exceeds the migration-review bound.")
            raw = stream.read(MAX_SOURCE_BYTES + 1)
            after = os.fstat(stream.fileno())
            if len(raw) > MAX_SOURCE_BYTES:
                raise FoundryError("source_bound", "Apex source exceeds the migration-review bound.")
            if len(raw) != before.st_size or _handle_version(after) != _handle_version(before):
                raise _source_changed()
    except OSError as exc:
        raise _source_changed() from exc
    return raw, _handle_version(after)


def _require_same_source(path, version):
    # No second content read for receipt hashes. Check the selected pathname
    # still names the captured regular file, using current handle metadata.
    try:
        selected = path.lstat()
        if not _regular_source(selected) or _file_id(selected) != version[:2]:
            raise _source_changed()
        with open(path, "rb", opener=_source_open) as stream:
            current = os.fstat(stream.fileno())
            if not _regular_source(current) or _handle_version(current) != version:
                raise _source_changed()
    except OSError as exc:
        raise _source_changed() from exc


def inspect_source(repository):
    root = plain_path(repository)
    script = plain_path(root / "tools" / "apex_cli.py")
    profile = plain_path(root / "tools" / "reusable_profile.py")
    script_bytes, script_version = _capture_source(script)
    profile_bytes, profile_version = _capture_source(profile)
    try:
        # Preserve the previous UTF-8 BOM and universal-newline text behavior.
        text = script_bytes.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        tree = ast.parse(text)
    except (SyntaxError, UnicodeError) as exc:
        raise FoundryError("apex_source_invalid", "Cannot parse the selected Apex CLI source.") from exc
    operations = {}
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument" and isinstance(node.func.value, ast.Name)
                and node.func.value.id in ("game", "cas") and node.args
                and isinstance(node.args[0], ast.Constant) and node.args[0].value == "operation"):
            choices = next((kw.value for kw in node.keywords if kw.arg == "choices"), None)
            try:
                names = ast.literal_eval(choices)
            except (ValueError, TypeError):
                continue
            if isinstance(names, (list, tuple)) and all(isinstance(name, str) for name in names):
                operations[node.func.value.id] = list(names)
    _require_same_source(script, script_version)
    _require_same_source(profile, profile_version)
    return {"ok": True, "source_executed": False, "game_contacted": False,
            "cli_sha256": hashlib.sha256(script_bytes).hexdigest(),
            "profile_sha256": hashlib.sha256(profile_bytes).hexdigest(),
            "declared_apex_operations": operations,
            "provenance": "Locally selected source snapshot; current desktop source must be checked separately.",
            "no_apex_equivalence": False,
            "migration_rules": ["Do not reuse an Apex journal for a different profile marker.",
                                "Preserve per-process, script hash, profile token and result verification.",
                                "Apex queue acceptance is not semantic UI completion.",
                                "Do not publish Apex-only actions as no-Apex controls."]}
