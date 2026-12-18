"""KeyValueStore em arquivos JSON: um arquivo por namespace em `data_dir`.

Pode ser usado por várias threads. Cada gravação reescreve o arquivo do namespace inteiro; para
muitas gravações seguidas, use `batch()`, que grava uma vez só no final.
"""

import json
import os
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class JsonStore:
    def __init__(self, data_dir: Path):
        self._dir = Path(data_dir)
        self._data: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self._pending: set[str] | None = None  # namespaces a gravar no fim do batch

    def _file(self, namespace: str) -> Path:
        return self._dir / f"{namespace}.json"

    def _load(self, namespace: str) -> dict[str, Any]:
        if namespace not in self._data:
            path = self._file(namespace)
            self._data[namespace] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return self._data[namespace]

    def get(self, namespace: str, key: str) -> Any | None:
        with self._lock:
            return self._load(namespace).get(key)

    def has(self, namespace: str, key: str) -> bool:
        with self._lock:
            return key in self._load(namespace)

    def items(self, namespace: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._load(namespace))

    def set(self, namespace: str, key: str, value: Any) -> None:
        with self._lock:
            self._load(namespace)[key] = value
            self._save(namespace)

    def delete(self, namespace: str, key: str) -> None:
        with self._lock:
            if self._load(namespace).pop(key, None) is not None:
                self._save(namespace)

    @contextmanager
    def batch(self) -> Iterator[None]:
        with self._lock:
            self._pending = set()
        try:
            yield
        finally:  # um erro no meio não perde o que já foi guardado
            with self._lock:
                pending, self._pending = self._pending, None
                for namespace in sorted(pending):
                    self._save(namespace)

    def _save(self, namespace: str) -> None:
        if self._pending is not None:
            self._pending.add(namespace)
            return
        data = self._load(namespace)
        self._dir.mkdir(parents=True, exist_ok=True)
        # escrita atômica: um cron interrompido não corrompe o arquivo
        fd, tmp = tempfile.mkstemp(dir=self._dir, prefix=f".{namespace}.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self._file(namespace))
