"""Read-only bridge for project-scoped AGENTS.md instructions.

The project remains the source of these rules. GCX only takes a bounded,
sanitized snapshot for the current work task and never writes the files.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .previews import project_file
from .reports import PRIVATE


MAX_UNITS = 800
MAX_BYTES = 256 * 1024
_SENSITIVE = re.compile(
    r"(?i)(?:api[ _-]?key|token|password|passwd|secret|private[ _-]?key|"
    r"密钥|令牌|口令|密码|凭据)\s*[:=：]"
)
_ABSOLUTE = re.compile(r"(?:\b[A-Za-z]:[\\/]|\\\\|(?:^|[\s'\"(])/(?:home|Users|root|etc|var|tmp)/)")


def _units(text):
    return len(text.encode("utf-16-le")) // 2


def _root(path):
    path = Path(path).expanduser().resolve(strict=True)
    # Match Codex's project scope when a repository root is available. A
    # non-Git folder uses only its own rule file and never walks into a parent
    # user's directory.
    for candidate in (path, *path.parents):
        if (candidate / ".git").exists():
            return candidate
    return path


def _directories(path):
    try:
        path = Path(path).expanduser().resolve(strict=True)
        root = _root(path)
    except (OSError, RuntimeError, TypeError, ValueError):
        return ()
    chain = []
    current = path
    while True:
        chain.append(current)
        if current == root:
            break
        if current.parent == current:
            return ()
        current = current.parent
    return tuple(reversed(chain))


def _candidate(directory):
    for name in ("AGENTS.override.md", "AGENTS.md"):
        try:
            found = project_file(directory, name)
            if found and found[1].st_size and found[1].st_nlink == 1:
                return found
        except OSError:
            continue
    return None


def files(workspace):
    """Return project-relative rule names without reading their contents."""
    directories = _directories(workspace)
    if not directories:
        return []
    root = directories[0]
    result = []
    for directory in directories:
        if found := _candidate(directory):
            result.append(found[0].relative_to(root).as_posix())
    return result


def _read(path, meta):
    try:
        with path.open("rb") as stream:
            current = os.fstat(stream.fileno())
            if not os.path.samestat(meta, current) or current.st_nlink != 1:
                return ""
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raw = raw[:MAX_BYTES].rpartition(b"\n")[0]
        return raw.decode("utf-8-sig")
    except (OSError, UnicodeError):
        return ""


def snapshot(workspace, budget=MAX_UNITS):
    """Build a bounded, safe-to-bridge snapshot of project rule files."""
    directories = _directories(workspace)
    if not directories:
        return None
    root = directories[0]
    sections = []
    names = []
    redacted = False
    truncated = False
    for directory in directories:
        found = _candidate(directory)
        if not found:
            continue
        path, meta = found
        truncated |= meta.st_size > MAX_BYTES
        name = path.relative_to(root).as_posix()
        names.append(name)
        lines = []
        content = _read(path, meta)
        if re.search(r"-----BEGIN [^\n-]*PRIVATE KEY", content, re.I):
            redacted = True
            continue  # A multi-line private key cannot be filtered line by line.
        for line in content.splitlines():
            if PRIVATE.search(line) or _SENSITIVE.search(line) or _ABSOLUTE.search(line):
                redacted = True
                continue
            if line.strip():
                lines.append(line.rstrip())
        if lines:
            sections.append((name, lines))
    if not names:
        return None

    output = []
    used = 0
    for name, lines in sections:
        header = f"[{name}]\n"
        for line in lines:
            part = header + line
            cost = _units(part) + (1 if output else 0)
            if used + cost > budget:
                truncated = True
                break
            output.append(part)
            used += cost
            header = ""
        else:
            continue
        # Do not send a partial instruction with e.g. its exception removed.
        if truncated:
            break
    text = "\n".join(output).strip()
    return dict(files=names, text=text, redacted=redacted, truncated=truncated)
