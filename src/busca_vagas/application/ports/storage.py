from contextlib import AbstractContextManager
from typing import Any, Protocol


class KeyValueStore(Protocol):
    """Armazenamento chave-valor persistente, separado por namespace.

    Namespaces usados hoje: "sources" (cache das fontes), "match" (cache da IA),
    "seen" (vagas já vistas), "alerts" (falhas já avisadas). O "banco" do mapa de
    habilidades usa outro store, com as tabelas "postings" e "skills".
    As fontes são consultadas em paralelo: as operações precisam aceitar várias threads.
    Valores precisam ser serializáveis em JSON.
    """

    def get(self, namespace: str, key: str) -> Any | None: ...

    def set(self, namespace: str, key: str, value: Any) -> None: ...

    def has(self, namespace: str, key: str) -> bool: ...

    def delete(self, namespace: str, key: str) -> None: ...

    def items(self, namespace: str) -> dict[str, Any]:
        """Todos os registros do namespace (cópia rasa)."""
        ...

    def batch(self) -> AbstractContextManager[None]:
        """Adia a gravação em disco para o fim do bloco (muitas gravações seguidas)."""
        ...
