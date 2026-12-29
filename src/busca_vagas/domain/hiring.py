"""Idioma da vaga e de onde a empresa contrata. Funções puras, por palavras do texto.

Regra para vagas em inglês: só interessam se contratarem no Brasil/LATAM ou se forem remotas.
Uma remota que diz aceitar só outra região ("Remote - US", "must be based in the UK") não serve.
"""

import re
import unicodedata
from collections.abc import Sequence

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
# o Brasil ou a região inteira: quem mora no Brasil pode se candidatar
_BRAZIL_OR_REGION = (
    r"latam|latin america|america latina|latinoamerica|south america|america do sul|americas|brazil|brasil|"
    r"sao paulo|rio de janeiro|curitiba|florianopolis|belo horizonte|porto alegre|recife|campinas|brasilia"
)
_OTHER_LATAM = (
    r"argentina|bolivia|chile|colombia|costa rica|ecuador|equador|guatemala|(?<!new )mexico|panama|paraguay|"
    r"paraguai|peru|uruguay|uruguai|venezuela|buenos aires|bogota|medellin|santiago|(?<!nova )lima"
)
_BRAZIL_OR_REGION_TEXT = re.compile(rf"\b({_BRAZIL_OR_REGION})\b")
_OTHER_LATAM_TEXT = re.compile(rf"\b({_OTHER_LATAM})\b")
_LATAM_TEXT = re.compile(rf"\b({_BRAZIL_OR_REGION}|{_OTHER_LATAM})\b")
_ANYWHERE = re.compile(r"\b(anywhere|worldwide|global|international)\b")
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

# respostas da IA que não limitam a um lugar, e as que são o Brasil ou a região inteira
_NO_PLACE = re.compile(r"(nenhum|nenhuma|nao|none|null|vazio|remoto|remote|qualquer lugar|n/a|-)?\W*")
_WHOLE_REGION = re.compile(
    r"\W*(brazil|brasil|latam|latin america|america latina|south america|america do sul|americas)\W*"
)
_BRAZIL = re.compile(r"\b(brazil|brasil)\b")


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


def only_other_latam(posting: Posting) -> bool:
    """O local (ou o país) é de outro país da América Latina, e nada na vaga cita o Brasil nem a
    região. Sem descrição não dá para saber: não reprova."""
    if not posting.description or posting.country.upper() == "BR":
        return False
    place = _plain(posting.location)
    other = _OTHER_LATAM_TEXT.search(place) or (not place and posting.country.upper() in _LATAM_CODES)
    if not other or _ANYWHERE.search(place):
        return False
    return not _BRAZIL_OR_REGION_TEXT.search(_plain(f"{place} {posting.title} {posting.description}"))


def residence_rejection(must_live_in: str, home: Sequence[str] = ()) -> str:
    """Por que a exigência de residência reprova a vaga ('' = passa). `must_live_in` é o que a IA
    informou ("São Paulo, Brasil"; vários lugares separados por ";": basta um servir). `home` são os
    nomes de onde a pessoa mora; sem ele, qualquer lugar do Brasil serve."""
    places = [p for p in must_live_in.split(";") if not _NO_PLACE.fullmatch(_plain(p).strip())]
    if not places or any(_suits(_plain(p), [_plain(h) for h in home]) for p in places):
        return ""
    return f"exige morar ou poder trabalhar em outro lugar, segundo a IA: {must_live_in.strip()}"


def _suits(place: str, home: Sequence[str]) -> bool:
    if _WHOLE_REGION.fullmatch(place):
        return True
    if not home:
        return bool(_BRAZIL.search(place))
    specific = place.partition(",")[0]  # "Maringá, Paraná, Brasil" não serve para quem mora no Paraná
    return any(re.search(rf"\b{re.escape(h)}\b", specific) for h in home)


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
