"""Etapa de cada vaga nova, num JSON só (tabela "pipeline" do KeyValueStore).

Cada passo lê as vagas que estão na sua etapa e grava o resultado na hora. Assim uma execução
interrompida (tempo, IA sem cota, PC desligado) continua de onde parou, mesmo que a vaga já tenha
saído da fonte. Quem termina sai daqui e vai para as vistas ("seen").

    descricao ─▶ avaliar ─▶ notificar ─▶ (vistas)
"""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from busca_vagas.application.ports.storage import KeyValueStore
from busca_vagas.application.use_cases.match_jobs import result_from_dict
from busca_vagas.domain.models import ScoredPosting, posting_from_dict, posting_to_dict

PIPELINE_NAMESPACE = "pipeline"


class Stage(StrEnum):
    DESCRIPTION = "descricao"  # veio sem descrição: procurar a mesma vaga na página da empresa
    MATCH = "avaliar"  # falta a nota da IA
    NOTIFY = "notificar"  # pronta: falta entregar a algum notificador


@dataclass(kw_only=True)
class PipelineItem:
    stage: Stage
    result: ScoredPosting
    queued_at: str = ""
    attempts: int = 0  # falhas da própria vaga na etapa atual (não conta a IA fora do ar)
    error: str = ""
    delivered: list[str] = field(default_factory=list)  # notificadores que já receberam

    @property
    def key(self) -> str:
        return self.result.posting.key

    def move(self, stage: Stage) -> None:
        self.stage, self.attempts, self.error = stage, 0, ""


class Pipeline:
    def __init__(self, store: KeyValueStore, clock: Callable[[], datetime] = datetime.now):
        self._store = store
        self._clock = clock
        self._items = {k: _load(v) for k, v in store.items(PIPELINE_NAMESPACE).items()}

    def __contains__(self, key: str) -> bool:
        return key in self._items

    def items(self, stage: Stage | None = None) -> list[PipelineItem]:
        """As de maior pontuação primeiro: se o tempo acabar, as melhores já passaram."""
        found = [i for i in self._items.values() if stage is None or i.stage == stage]
        return sorted(found, key=lambda i: (-i.result.score, i.key))

    def add(self, result: ScoredPosting, stage: Stage) -> None:
        self.save(PipelineItem(stage=stage, result=result, queued_at=self._clock().isoformat()))

    def save(self, item: PipelineItem) -> None:
        self._items[item.key] = item
        self._store.set(PIPELINE_NAMESPACE, item.key, _dump(item))

    def remove(self, key: str) -> None:
        self._items.pop(key, None)
        self._store.delete(PIPELINE_NAMESPACE, key)


def _dump(item: PipelineItem) -> dict[str, Any]:
    r = item.result
    return {
        "stage": str(item.stage),
        "queued_at": item.queued_at,
        "attempts": item.attempts,
        "error": item.error,
        "delivered": item.delivered,
        "score": r.score,
        "matched": r.matched,
        "title_matched": r.title_matched,
        "title_only": r.title_only,
        "match": asdict(r.match) if r.match else None,
        "posting": posting_to_dict(r.posting),
    }


def _load(data: dict[str, Any]) -> PipelineItem:
    return PipelineItem(
        stage=Stage(data["stage"]),
        queued_at=data["queued_at"],
        attempts=data["attempts"],
        error=data["error"],
        delivered=list(data["delivered"]),
        result=ScoredPosting(
            posting=posting_from_dict(data["posting"]),
            score=data["score"],
            matched=data["matched"],
            title_matched=data["title_matched"],
            title_only=data["title_only"],
            match=result_from_dict(data["match"]) if data["match"] else None,
        ),
    )
