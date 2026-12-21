"""Roadmap #34: Maps query formatting and missing-location card builders."""

import re
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

import pytest

from pipeline.claim_data import (
    COMMENT_TYPES,
    ClaimData,
    ClaimType,
    build_card_comment,
    build_card_description,
    build_card_name,
)


def _claim(**overrides) -> ClaimData:
    values = {
        "year": "2026",
        "claim_number": "417",
        "subject": "Declaración de siniestro a colaborador 2026/417",
        "email_body": "cuerpo",
        "type": ClaimType.DECLARACION_SINIESTRO,
        "insurance_company": "Aseguradora Ficticia",
        "nif": "X0000000T",
        "address": "AVENIDA FICTICIA 8 2º DCHA",
        "phone_number": "600000000",
        "town": "VILLANUEVA",
        "postal_code": "34997",
        "province": "PALENCIA",
        "description": "rotura de tubería",
        "owner_name": "Nombre Apellido",
    }
    values.update(overrides)
    return ClaimData(**values)


def _maps_query(claim: ClaimData) -> str:
    description = build_card_description(claim)
    links = re.findall(r"\[Google Maps\]\(([^)]+)\)", description)
    assert len(links) == 1, description
    url = urlsplit(links[0])
    assert (url.scheme, url.netloc, url.path) == ("https", "www.google.com", "/maps/search/")
    params = parse_qs(url.query)
    assert params["api"] == ["1"]
    assert len(params["query"]) == 1
    return params["query"][0]


@pytest.mark.parametrize(
    ("postal_code", "province", "expected"),
    [
        ("34997", "PALENCIA", "AVENIDA FICTICIA 8, 34997 VILLANUEVA, PALENCIA"),
        (None, "PALENCIA", "AVENIDA FICTICIA 8, VILLANUEVA, PALENCIA"),
        ("34997", None, "AVENIDA FICTICIA 8, 34997 VILLANUEVA"),
        (None, None, "AVENIDA FICTICIA 8, VILLANUEVA"),
        (" ", "", "AVENIDA FICTICIA 8, VILLANUEVA"),
        (" None ", "nUlL", "AVENIDA FICTICIA 8, VILLANUEVA"),
        ("null", "NONE", "AVENIDA FICTICIA 8, VILLANUEVA"),
        ("04997", "ÁVILA", "AVENIDA FICTICIA 8, 04997 VILLANUEVA, ÁVILA"),
    ],
)
def test_maps_composes_optional_location_fields(postal_code, province, expected):
    assert _maps_query(_claim(postal_code=postal_code, province=province)) == expected


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("AVENIDA FICTICIA 8 2º DCHA", "AVENIDA FICTICIA 8"),
        ("CALLE MAYOR 12 3º IZDA", "CALLE MAYOR 12"),
        ("AVENIDA FICTICIA 8, 2ª B", "AVENIDA FICTICIA 8"),
        ("AVENIDA FICTICIA 8 2°", "AVENIDA FICTICIA 8"),
        ("Calle Ficticia 8 piso 2", "Calle Ficticia 8"),
        ("Calle Ficticia 8 planta 2 puerta B", "Calle Ficticia 8"),
        ("Calle Ficticia 8 puerta B", "Calle Ficticia 8"),
        ("Calle Ficticia 8 pta. B", "Calle Ficticia 8"),
        ("Calle Ficticia 8 bajo izquierda", "Calle Ficticia 8"),
        ("Calle Ficticia 12B 2º A", "Calle Ficticia 12B"),
        ("Calle Ficticia 12 bis, 2º A", "Calle Ficticia 12 bis"),
        ("Avenida 12 de Octubre 8 2º DCHA", "Avenida 12 de Octubre 8"),
    ],
)
def test_maps_removes_only_recognizable_floor_and_door_suffix(address, expected):
    claim = _claim(address=address, postal_code=None, province=None)
    assert _maps_query(claim) == f"{expected}, VILLANUEVA"
    assert f"Dirección: {address}\n" in build_card_description(claim)
    assert claim.address == address


@pytest.mark.parametrize(
    "address",
    [
        "Calle Ficticia 12B",
        "Calle Ficticia 12 bis",
        "Avenida 12 de Octubre 8",
        "Calle 1º de Mayo 12",
        "Calle Ficticia",
        "Calle Ficticia S/N",
        "Calle Ficticia s/n",
        "Calle Ficticia 8 2 B",
        "Calle Ficticia 8/2 B",
        "Calle Ficticia 8-2 B",
        "Calle Ficticia 12-14",
        "Calle Ficticia 8 Edificio 2",
        "Calle Ficticia 8 Anexo B",
        "Residencial 2º DCHA",
        "Calle Ficticia 8 2º DCHA Anexo",
    ],
)
def test_maps_preserves_buildings_street_numbers_and_ambiguous_text(address):
    assert _maps_query(_claim(address=address, postal_code=None, province=None)) == (
        f"{address}, VILLANUEVA"
    )


def test_maps_encodes_accents_spaces_and_punctuation_without_changing_values():
    claim = _claim(
        address="  C/ Peña & Olmo (Anexo), 12B  ",
        town="  Rincón de la Victoria  ",
        postal_code=" 04997 ",
        province="  Ávila  ",
    )
    assert _maps_query(claim) == ("C/ Peña & Olmo (Anexo), 12B, 04997 Rincón de la Victoria, Ávila")
    description = build_card_description(claim)
    url = re.search(r"\[Google Maps\]\(([^)]+)\)", description)[1]
    assert " " not in url and "ñ" not in url and "Á" not in url
    assert "%26" in url and "%28" in url and "%29" in url
    assert f"Dirección: {claim.address}\n" in description
    assert f"Población: {claim.town}\n" in description


def test_maps_line_is_near_location_and_existing_description_lines_are_unchanged():
    claim = _claim()
    description = build_card_description(claim)
    assert _maps_query(claim) == "AVENIDA FICTICIA 8, 34997 VILLANUEVA, PALENCIA"
    without_link = "".join(
        line for line in description.splitlines(keepends=True) if "[Google Maps](" not in line
    )
    assert without_link == (
        "Empresa de seguros: Aseguradora Ficticia\n"
        "NIF: X0000000T\n"
        "Dirección: AVENIDA FICTICIA 8 2º DCHA\n"
        "Teléfono: 600000000\n"
        "Población: VILLANUEVA\n"
        "Descripción: rotura de tubería\n"
    )
    assert description.index("Población:") < description.index("[Google Maps]")
    assert description.index("[Google Maps]") < description.index("Descripción:")


@pytest.mark.parametrize("field", ["address", "town"])
@pytest.mark.parametrize("missing", [None, "", "  \t", "None", " null "])
def test_maps_is_omitted_when_street_or_town_is_missing(field, missing):
    claim = _claim(**{field: missing})
    description = build_card_description(claim)
    assert "Google Maps" not in description
    assert f"Dirección: {claim.address}\n" in description
    assert f"Población: {claim.town}\n" in description


@pytest.mark.parametrize("claim_type", [kind for kind in ClaimType if kind not in COMMENT_TYPES])
def test_missing_town_does_not_break_new_card_title_or_comment(claim_type):
    claim = _claim(type=claim_type, town=None)
    title = build_card_name(claim)
    comment = build_card_comment(claim)
    assert "2026/417 Nombre Apellido" in title
    assert comment.startswith("@board ")
    assert "None" not in title + comment
    assert "NULL" not in title + comment


@pytest.mark.parametrize("claim_type", list(COMMENT_TYPES))
def test_comment_only_notices_keep_their_existing_comment(claim_type):
    claim = _claim(type=claim_type, town=None, observaciones="Mensaje original")
    assert build_card_comment(claim) == "@board Mensaje original"


def test_whitespace_heavy_address_finishes_without_regex_backtracking():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from pipeline.claim_data import ClaimData, ClaimType, build_card_description; "
            "address = 'Calle ' + ' ' * 100_000 + 'x'; "
            "claim = ClaimData(year='2026', claim_number='1', subject='s', email_body='b', "
            "type=ClaimType.DECLARACION_SINIESTRO, address=address, town='Madrid'); "
            "description = build_card_description(claim); "
            "assert 'Dirección: ' + address + '\\n' in description; "
            "assert '[Google Maps](' in description",
        ],
        check=True,
        timeout=5,
    )
