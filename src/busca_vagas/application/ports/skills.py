from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from busca_vagas.domain.skills import SkillLabels


class SkillsBoardError(Exception):
    """Falha ao ler ou gravar o quadro de habilidades (rede, credencial, coluna ausente...)."""


@dataclass
class SkillsSync:
    created: list[str] = field(default_factory=list)  # nomes
    updated: list[str] = field(default_factory=list)
    marks: dict[str, bool] = field(default_factory=dict)  # domínio lido do quadro (nome -> domina)
    classified: dict[str, SkillLabels] = field(default_factory=dict)  # rótulos novos, dados pela IA
    classify_error: str = ""  # o resto foi sincronizado; a classificação é pedida de novo depois


class SkillsBoard(Protocol):
    """Quadro externo de habilidades, onde a pessoa marca o que já domina (ex.: Notion)."""

    def marks(self) -> dict[str, bool]:
        """Nome da habilidade -> domina? Só as que a pessoa preencheu."""
        ...

    def labels(self) -> dict[str, SkillLabels]:
        """Nome -> categoria e área de todas as linhas do quadro (vazias quando não preenchidas)."""
        ...

    def push(self, rows: Sequence[dict[str, Any]], *, dry_run: bool = False) -> SkillsSync:
        """Cria/atualiza a demanda de cada habilidade, sem tocar no que é da pessoa."""
        ...
