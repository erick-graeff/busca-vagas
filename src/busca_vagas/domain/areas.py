"""Área de trabalho da vaga, informada pela IA: o título não basta ("engineer" serve para todas)."""

from enum import StrEnum


class JobArea(StrEnum):
    SOFTWARE = "software"
    AI = "ia"
    DATA = "dados"
    SECURITY = "seguranca"
    INFRA = "infra"
    OTHER = "outra"


AREA_NAMES = {
    JobArea.SOFTWARE: "desenvolvimento de software",
    JobArea.AI: "IA/ML",
    JobArea.DATA: "dados",
    JobArea.SECURITY: "segurança",
    JobArea.INFRA: "infraestrutura/DevOps",
    JobArea.OTHER: "outra, fora de tecnologia de software",
}


def parse_area(value: object) -> str:
    """A área como a IA escreveu, ou '' se não for uma das conhecidas."""
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in set(JobArea) else ""


def area_rejection(area: str, accepted: frozenset[JobArea]) -> str:
    """Por que a área reprova a vaga ('' = passa). Sem lista ou sem área conhecida, passa: na
    dúvida, é melhor mostrar a vaga."""
    if not accepted or not area or area in accepted:
        return ""
    return f"a área, segundo a IA, é {AREA_NAMES[JobArea(area)]}"
