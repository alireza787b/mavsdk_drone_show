"""Shared .env-style file parsing and atomic update helpers."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shlex
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class EnvFileUpdateResult:
    path: Path
    changed_keys: tuple[str, ...]
    existed_before: bool

    @property
    def changed(self) -> bool:
        return bool(self.changed_keys)


_ASSIGNMENT = re.compile(r"([ \t]*(?:export[ \t]+)?)([A-Za-z_][A-Za-z_0-9]*)([ \t]*=)(.*)")
# One shell word, optionally followed by whitespace and a comment. Never evaluate it.
_PART = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s'"\\;|&()<>`]""")
_WORD = re.compile(rf"[ \t]*?((?:{_PART.pattern})*)([ \t]+(?:#.*)?|)")


def _literal(word: str) -> str:
    pieces = []
    for token in _PART.finditer(word):
        part = token[0]
        if part.startswith("'"):
            part = part[1:-1]
        elif part.startswith('"'):
            part = re.sub(r'\\(["$`\\])', r'\1', part[1:-1])
        elif part.startswith("\\"):
            part = part[1:]
        pieces.append(part)
    return "".join(pieces)


def parse_env_assignment_line(raw_line: str, *, strict: bool = False) -> tuple[str, str] | None:
    match = _ASSIGNMENT.fullmatch(raw_line.rstrip("\r\n"))
    if not match:
        return None
    raw = match[4]
    word = _WORD.fullmatch(raw)
    if word:
        return match[2], _literal(word[1])
    # Do not interpret the interior of a multiline quoted assignment as independent settings.
    if strict:
        try:
            shlex.split(raw, comments=True)
        except ValueError as exc:
            raise ValueError(f"{match[2]} uses unsupported multiline shell syntax") from exc
    # Preserve the legacy read view for other, unmanaged shell expressions.
    return match[2], raw.strip().strip('"').strip("'")


def env_assignments(text: str | None, *, strict: bool = True) -> dict[str, str]:
    return dict(parsed for line in (text or "").splitlines() if (parsed := parse_env_assignment_line(line, strict=strict)))


def read_env_text(path: Path) -> str | None:
    """Keep missing distinct from empty and preserve line endings for revision checks."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError("The env configuration must be a regular file")
            return handle.read().decode("utf-8")
    except FileNotFoundError:
        return None


def read_env_assignments(path: str | Path) -> dict[str, str]:
    try:
        return env_assignments(read_env_text(Path(path)), strict=False)
    except OSError:
        return {}


def env_file_revision(path: Path, target: Path, text: str | None, registry_hash: str, mode: str, *identity) -> str:
    fields = [str(path.absolute()), str(target), registry_hash, mode, text, *identity]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode()).hexdigest()


def format_env_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


class EnvFileBindingError(OSError):
    """The configuration binding or its contents changed during review."""


def resolve_env_target(path: Path) -> Path:
    if path.is_symlink() and not path.exists():
        raise EnvFileBindingError("The env configuration symlink points to a missing file")
    return path.resolve()


@contextmanager
def locked_env_target(path: Path):
    # A stable directory lock covers atomic replacements and aliases without a lock file.
    target = resolve_env_target(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if resolve_env_target(path) != target:
            raise EnvFileBindingError("The env configuration symlink changed during the update")
        yield target
    finally:
        os.close(fd)


def render_env_updates(text: str | None, updates: dict[str, Any]) -> tuple[str, tuple[str, ...]]:
    saved = env_assignments(text)
    lines = (text or "").splitlines(keepends=True)
    assignments = {}
    for index, line in enumerate(lines):
        match = _ASSIGNMENT.fullmatch(line.rstrip("\r\n"))
        if match and match[2] in updates:
            assignments[match[2]] = (index, match)
    changed = []
    appended = []
    for key, value in updates.items():
        desired = format_env_value(value)
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", key) or re.search(r"[\x00\r\n\v\f\x1c-\x1e\x85\u2028\u2029]", desired):
            raise ValueError("Env assignments require a valid name and single-line value")
        literal = shlex.quote(desired) if desired else ""
        if key in assignments:
            index, match = assignments[key]
            word = _WORD.fullmatch(match[4])
            if not word:
                raise ValueError(f"{key} uses an unsupported shell expression; edit the env file directly")
            if saved[key] == desired:
                continue
            ending = lines[index][len(match[0]):]
            lines[index] = f"{match[1]}{key}{match[3]}{literal}{word[2]}{ending}"
        else:
            appended.append(f"{key}={literal}\n")
        changed.append(key)
    if appended:
        if text is None:
            timestamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            lines = ["# MDS Environment Configuration\n", f"# Generated by MDS on {timestamp}\n\n"]
        elif lines and lines[-1].strip():
            lines.append("\n" if lines[-1].endswith("\n") else "\n\n")
        lines.extend(appended)
    return "".join(lines), tuple(changed)


def publish_env_text(path: Path, target: Path, original: str | None, text: str, *, file_mode: int = 0o600,
                     check_binding=None):
    """Atomically publish beneath locked_env_target, retaining an existing file's owner and permissions."""
    try:
        previous = target.stat()
    except FileNotFoundError:
        previous = None
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}.", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(text.encode("utf-8"))
            handle.flush()
            if previous:
                os.fchown(handle.fileno(), previous.st_uid, previous.st_gid)
            os.fchmod(handle.fileno(), stat.S_IMODE(previous.st_mode) if previous else file_mode)
            os.fsync(handle.fileno())
            # Direct editors may bypass our advisory lock while the replacement is being staged.
            if resolve_env_target(path) != target or read_env_text(target) != original:
                raise EnvFileBindingError("The env configuration changed during the update")
            if check_binding is not None:
                check_binding()
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)


def persist_env_updates(path: str | Path, updates: dict[str, Any], *, file_mode: int = 0o600,
                        validate_candidate: Callable[[dict, dict], None] | None = None) -> EnvFileUpdateResult:
    with locked_env_target(Path(path)) as target:
        original = read_env_text(target)
        if validate_candidate is not None:
            validate_candidate(env_assignments(original), updates)
        updated, changed = render_env_updates(original, updates)
        if changed:
            publish_env_text(Path(path), target, original, updated, file_mode=file_mode)
        return EnvFileUpdateResult(path=Path(path), changed_keys=changed, existed_before=original is not None)
