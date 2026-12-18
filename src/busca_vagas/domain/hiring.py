"""Idioma da vaga e de onde a empresa contrata. Funções puras, por palavras do texto.

Regra para vagas em inglês: só interessam se contratarem no Brasil/LATAM ou se forem remotas.
Uma remota que diz aceitar só outra região ("Remote - US", "must be based in the UK") não serve.
"""

import re
import unicodedata

from busca_vagas.domain.models import Posting

_PT = re.compile(
    r"\b(de|para|com|em|uma|não|você|experiência|conhecimento|vaga|requisitos|desenvolvimento|"
    r"atuar|será|nosso|nossa|são|também)\b",
    re.I,
)
_EN = re.compile(
    r"\b(the|and|with|you|for|our|experience|knowledge|requirements|development|will|we|are|"
    r"this|your|role)\b",
    re.I,
)

LATAM = "latam"
ELSEWHERE = "fora"

_LATAM_CODES = frozenset("AR BO BR CL CO CR CU DO EC GT HN MX NI PA PE PR PY SV UY VE".split())
_LATAM_TEXT = re.compile(
    r"\b(latam|latin america|america latina|south america|america do sul|americas|brazil|brasil|"
    r"argentina|bolivia|chile|colombia|costa rica|ecuador|equador|guatemala|(?<!new )mexico|panama|paraguay|"
    r"paraguai|peru|uruguay|uruguai|venezuela|sao paulo|rio de janeiro|curitiba|florianopolis|"
    r"belo horizonte|porto alegre|recife|campinas|brasilia|buenos aires|bogota|medellin|santiago|lima)\b"
)
_ELSEWHERE_TEXT = re.compile(
    r"\b(usa|u\.s\.a?|united states|estados unidos|canada|north america|emea|europe|europa|european union|"
    r"apac|asia|united kingdom|uk|england|london|ireland|germany|berlin|france|paris|spain|portugal|"
    r"netherlands|poland|romania|ukraine|israel|india|bangalore|bengaluru|china|japan|singapore|"
    r"philippines|australia|new zealand|africa|middle east)\b"
)
_US_CODE = re.compile(r"\b(US|EU)\b")  # só em maiúsculas: "us" também é pronome
_REMOTE = re.compile(r"\b(remote|remot[oa]|home ?office|anywhere|worldwide)\b", re.I)
_MUST_LIVE = re.compile(
    r"\b(?:must|need to|needs to|required to|have to)\s+(?:currently\s+|permanently\s+)?"
    r"(?:be\s+)?(?:based|located|reside|residing|live|living)\b([^.;\n]{0,80})",
    re.I,
)


def guess_language(text: str) -> str:
    """'pt' ou 'en', pela contagem de palavras comuns de cada idioma."""
    return "en" if len(_EN.findall(text)) > len(_PT.findall(text)) else "pt"


def region_in(text: str) -> str:
    """LATAM se o texto cita o Brasil/América Latina (mesmo junto de outros), ELSEWHERE se só
    cita outras regiões, '' se não cita nenhuma."""
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    if _LATAM_TEXT.search(plain.lower()):
        return LATAM
    if _ELSEWHERE_TEXT.search(plain.lower()) or _US_CODE.search(plain):
        return ELSEWHERE
    return ""


def hiring_region(posting: Posting) -> str:
    """Onde a empresa contrata: país e local primeiro, depois o título, depois uma exigência
    explícita de residência na descrição. '' = a vaga não diz."""
    if region := region_in(posting.location):
        return region
    if posting.country:
        return LATAM if posting.country.upper() in _LATAM_CODES else ELSEWHERE
    if region := region_in(posting.title):
        return region
    regions = {region_in(m.group(1)) for m in _MUST_LIVE.finditer(posting.description)}
    return LATAM if LATAM in regions else (ELSEWHERE if ELSEWHERE in regions else "")


def can_apply(posting: Posting) -> bool:
    """Contrata no Brasil/LATAM, ou é remota sem dizer que só aceita outra região."""
    region = hiring_region(posting)
    if region:
        return region == LATAM
    if posting.workplace_type:
        return posting.workplace_type.lower() == "remote"
    return bool(_REMOTE.search(f"{posting.location} {posting.title}"))
