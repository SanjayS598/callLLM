from __future__ import annotations

from pathlib import Path

_DENIED_PARTS = {".ssh", ".aws", ".gnupg", ".claude", ".codex", ".config", ".local", ".git", "Library"}


class PathNotAllowed(ValueError):
    pass


def resolve_directory(raw: str, roots: list[Path], *, allow_root: bool = False) -> Path:
    """Resolve symlinks and '..' first, then require a permitted directory."""
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise PathNotAllowed("The path must be absolute.")
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError):
        raise PathNotAllowed("That directory does not exist on the server.") from None
    if not path.is_dir():
        raise PathNotAllowed("That path is not a directory.")
    for root in (r.expanduser().resolve() for r in roots):
        if path == root and allow_root:
            return path
        if path != root and path.is_relative_to(root):
            if _DENIED_PARTS & set(path.relative_to(root).parts):
                raise PathNotAllowed("That directory holds configuration or credentials.")
            return path
    raise PathNotAllowed("That directory is outside the allowed locations.")
