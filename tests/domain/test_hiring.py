import pytest

from busca_vagas.domain.filtering import passes_profile, profile_rejection
from busca_vagas.domain.hiring import (
    ELSEWHERE,
    LATAM,
    can_apply,
    hiring_region,
    only_other_latam,
    residence_rejection,
)
from busca_vagas.domain.rules import FilterRules, Keyword, SearchProfile
from tests.conftest import make_posting

EN = "We are looking for a developer with experience in Python for our team"
PT = "Buscamos uma pessoa com experiência em Python para atuar em projetos"


@pytest.mark.parametrize(
    ("fields", "region", "ok"),
    [
        ({"location": "Remote - Brazil"}, LATAM, True),
        ({"location": "São Paulo", "workplace_type": "onsite"}, LATAM, True),
        ({"location": "Remote - US or LATAM"}, LATAM, True),
        ({"location": "New York / São Paulo", "country": "US"}, LATAM, True),
        ({"location": "Remote - US"}, ELSEWHERE, False),
        ({"location": "Remote", "country": "GB"}, ELSEWHERE, False),
        ({"location": "New Mexico, USA"}, ELSEWHERE, False),
        ({"location": "Remote", "title": "Engineer (EMEA)"}, ELSEWHERE, False),
        ({"location": "Remote", "description": "You must be based in the United States."}, ELSEWHERE, False),
        ({"location": "Remote", "description": "Join us and help us grow. Offices in London."}, "", True),
        ({"location": "Remote"}, "", True),
        ({"location": "Remote", "workplace_type": ""}, "", True),
        ({"location": "Springfield", "workplace_type": ""}, "", False),
        ({"location": "Springfield", "workplace_type": "hybrid"}, "", False),
    ],
)
def test_region_and_can_apply(fields, region, ok):
    posting = make_posting(**{"country": "", "workplace_type": "remote", "description": EN, **fields})
    assert (hiring_region(posting), can_apply(posting)) == (region, ok)


@pytest.mark.parametrize(
    ("fields", "rejected"),
    [
        ({"location": "Bogotá, Colombia"}, True),
        ({"location": "Houston; Mexico"}, True),
        ({"location": "", "country": "CL"}, True),
        ({"location": "Argentina / Brazil"}, False),
        ({"location": "Colombia", "title": "Python Developer (LATAM)"}, False),
        ({"location": "Colombia", "description": f"{EN}, anywhere in Latin America"}, False),
        ({"location": "Colombia", "description": ""}, False),  # sem texto, não dá para saber
        ({"location": "Worldwide / Mexico"}, False),
        ({"location": "Nova Lima, MG"}, False),
        ({"location": "Santiago", "country": "BR"}, False),
        ({"location": "New Mexico, USA"}, False),
        ({"location": "Remote"}, False),
    ],
)
def test_only_other_latam_countries(fields, rejected):
    posting = make_posting(**{"country": "", "description": EN, **fields})
    assert only_other_latam(posting) == rejected


def test_other_latam_countries_are_rejected_in_any_language():
    rules = FilterRules(required=(Keyword("Python", ("python",), 1),))
    for text in (EN, "Buscamos una persona con experiencia en Python para el equipo"):
        posting = make_posting(description=text, country="", location="Lima, Perú")
        assert "Lima, Perú" in profile_rejection(posting, SearchProfile(), rules)
        assert not profile_rejection(posting, SearchProfile(english_needs_latam_or_remote=False), rules)


def test_only_english_postings_are_checked():
    rules = FilterRules(required=(Keyword("Python", ("python",), 1),))
    elsewhere = {"country": "", "location": "Remote - US"}
    profile = SearchProfile()
    assert not passes_profile(make_posting(description=EN, **elsewhere), profile, rules)
    assert passes_profile(make_posting(description=PT, **elsewhere), profile, rules)
    off = SearchProfile(english_needs_latam_or_remote=False)
    assert passes_profile(make_posting(description=EN, **elsewhere), off, rules)


@pytest.mark.parametrize(
    ("place", "in_brazil", "in_curitiba"),  # serve para quem aceita o Brasil todo? e para quem é de Curitiba?
    [
        ("", True, True),
        ("nenhum", True, True),
        ("Brasil", True, True),
        ("América Latina", True, True),
        ("Curitiba, Brasil", True, True),
        ("Região Metropolitana de Curitiba, Paraná, Brasil", True, True),
        ("Paraná, Brasil", True, True),
        ("São Paulo, Brasil; Curitiba, Brasil", True, True),
        ("São Paulo, Brasil", True, False),
        ("Maringá, Paraná, Brasil", True, False),
        ("Buenos Aires, Argentina", False, False),
        ("Estados Unidos", False, False),
    ],
)
def test_required_residence(place, in_brazil, in_curitiba):
    assert (residence_rejection(place) == "") == in_brazil
    assert (residence_rejection(place, ["Curitiba", "Paraná"]) == "") == in_curitiba
