"""Trava entre processos por arquivo. O sistema a libera sozinho se o processo morrer."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows: sem trava
    fcntl = None


@contextmanager
def file_lock(path: Path) -> Iterator[bool]:
    """Devolve True se conseguiu a trava, False se outro processo está com ela."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        if fcntl is not None:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
        yield True
