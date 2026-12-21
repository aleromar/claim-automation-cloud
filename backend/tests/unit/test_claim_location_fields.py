"""Issue 35: internal location fields, section boundaries and persistence."""

import base64
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.metrics_routes import ClaimOut
from core.state_store import ClaimRecord, StateStore, _to_claim_record
from pipeline.claim_data import ClaimData, ClaimType, build_card_description
from pipeline.extraction import ClaimFields, RegexFieldExtractor

SUBJECT = "Declaración de siniestro a colaborador 2099/417"


def _extract(body):
    return RegexFieldExtractor().extract(ClaimType.DECLARACION_SINIESTRO, SUBJECT, body, body)


def _claim(**fields):
    return ClaimData(
        year="2099",
        claim_number="417",
        subject=SUBJECT,
        email_body="",
        type=ClaimType.DECLARACION_SINIESTRO,
        **fields,
    )


def _record(**fields):
    return ClaimRecord(
        at=datetime(2099, 1, 1, tzinfo=UTC),
        claim_ref="2099/417",
        subject=SUBJECT,
        type="DECLARACION_SINIESTRO",
        card_url="https://trello.com/c/example",
        **fields,
    )


@pytest.mark.parametrize("model", [ClaimFields, _claim, _record])
def test_location_fields_default_to_none_for_legacy_inputs(model):
    value = model()
    assert value.postal_code is None
    assert value.province is None


@pytest.mark.parametrize("raw", [None, "", " \t\n "])
def test_extracted_fields_normalize_blank_location_values(raw):
    fields = ClaimFields(postal_code=raw, province=raw)
    assert fields.postal_code is None
    assert fields.province is None


def test_extracted_fields_preserve_zero_prefix_and_normalize_wrapped_province():
    fields = ClaimFields(postal_code=" 04997 ", province="  Santa\n Cruz de\tTenerife  ")
    assert fields.postal_code == "04997"
    assert fields.province == "Santa Cruz de Tenerife"


def test_postcode_does_not_coerce_numeric_input_with_unknown_leading_zeros():
    with pytest.raises(ValidationError):
        ClaimFields(postal_code=4997)


@pytest.mark.parametrize(
    "location",
    [
        "Localidad: VILLANUEVA Código Postal: 04997 Provincia: ÁVILA",
        "Localidad: VILLANUEVA\nCódigo Postal: 04997\nProvincia: ÁVILA",
        "localidad : VILLANUEVA\ncódigo postal : 04997\nprovincia : ÁVILA",
        "Localidad: VILLANUEVA\nCódigo Postal:\n04997\nProvincia:\nÁVILA",
    ],
)
def test_regex_reads_location_labels_on_same_or_separate_lines(location):
    fields = _extract(
        f"Datos del Siniestro:\nDirección: CALLE FICTICIA 8\n{location}\nTipo: Reparación\n"
    )
    assert fields.postal_code == "04997"
    assert fields.province == "ÁVILA"
    assert fields.town == "VILLANUEVA"


def test_regex_joins_hard_wrapped_province_until_next_label():
    fields = _extract(
        "Datos del Siniestro:\nLocalidad: LUGAR\nProvincia: Santa Cruz\n de Tenerife\nTipo: Reparación\n"
    )
    assert fields.province == "Santa Cruz de Tenerife"
    assert fields.postal_code is None
    assert fields.town == "LUGAR"


@pytest.mark.parametrize(
    "location,postal,province",
    [
        ("Localidad: MADRID Provincia: MADRID", None, "MADRID"),
        ("Localidad: MADRID Código Postal: 04997", "04997", None),
        ("Localidad: MADRID Código Postal: Provincia:", None, None),
        ("Localidad: MADRID\nCódigo Postal:\nProvincia:\n", None, None),
        ("Localidad: MADRID", None, None),
    ],
)
def test_regex_missing_values_do_not_consume_neighboring_labels(location, postal, province):
    fields = _extract(f"Datos del Siniestro:\n{location}\nDescripción: rotura\nTipo: Reparación\n")
    assert fields.postal_code == postal
    assert fields.province == province
    assert fields.town == "MADRID"


def test_regex_new_fields_only_use_claim_location_section():
    fields = _extract(
        "Datos del Asegurado:\nCódigo Postal: 99999 Provincia: OTRA\nDatos del Siniestro:\nLocalidad: MADRID\nCódigo Postal: 04997 Provincia: ÁVILA\nImplicados:\nCódigo Postal: 88888 Provincia: AJENA\n"
    )
    assert fields.postal_code == "04997"
    assert fields.province == "ÁVILA"


@pytest.mark.parametrize("prefix", ["", "Datos del Siniestro:\nLocalidad: MADRID\n"])
def test_regex_does_not_borrow_new_fields_from_third_party_sections(prefix):
    fields = _extract(
        f"{prefix}Implicados:\nAsegurado: EJEMPLO\nCódigo Postal: 99999 Provincia: AJENA\n"
    )
    assert fields.postal_code is None
    assert fields.province is None


@pytest.mark.parametrize("label", ["Descripción: rotura", "Provincia: MADRID", "Tipo: Reparación"])
def test_headerless_town_does_not_absorb_later_fields(label):
    fields = _extract(f"Localidad: MADRID\n{label}\n")
    assert fields.town == "MADRID"
    assert fields.postal_code is None
    assert fields.province is None


def test_claim_construction_propagates_extracted_location_values():
    body = "Datos del Siniestro:\nLocalidad: MADRID\nCódigo Postal: 04997 Provincia: ÁVILA\nTipo: Reparación\n"
    msg = {
        "payload": {
            "headers": [{"name": "Subject", "value": SUBJECT}],
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        }
    }
    claim = ClaimData.from_msg_data(msg)
    assert claim.postal_code == "04997"
    assert claim.province == "ÁVILA"


@pytest.mark.parametrize(
    "claim_type", [ClaimType.COMUNICACION_A_COLABORADOR, ClaimType.GESTION_CON_PERITO]
)
def test_comment_only_extraction_keeps_location_fields_empty(claim_type):
    body = "Observaciones: visita\nDatos del Siniestro:\nCódigo Postal: 04997 Provincia: ÁVILA\n"
    fields = RegexFieldExtractor().extract(claim_type, SUBJECT, body, body)
    assert fields.postal_code is None
    assert fields.province is None


def test_state_store_location_roundtrip_and_legacy_defaults():
    restored = _to_claim_record(_record(postal_code="04997", province="ÁVILA").model_dump())
    assert restored.postal_code == "04997"
    assert restored.province == "ÁVILA"
    legacy = _to_claim_record(_record().model_dump(exclude={"postal_code", "province"}))
    assert legacy.postal_code is None
    assert legacy.province is None


def test_state_store_omits_absent_properties_and_writes_present_values():
    class Table:
        def __init__(self):
            self.entities = []

        def upsert_entity(self, entity, mode=None):
            self.entities.append(entity)

    class Service:
        def get_table_client(self, name):
            return table

    table = Table()
    store = StateStore(Service())
    store.record_claim(_record())
    store.record_claim(_record(postal_code="04997", province="ÁVILA"))
    empty, populated = table.entities
    assert "postal_code" not in empty
    assert "province" not in empty
    assert populated["postal_code"] == "04997"
    assert populated["province"] == "ÁVILA"


def test_new_fields_only_enrich_maps_and_do_not_change_dashboard_payload():
    old_claim = _claim(address="CALLE FICTICIA 8 2º DCHA", town="MADRID")
    new_claim = _claim(
        address=old_claim.address, town=old_claim.town, postal_code="04997", province="ÁVILA"
    )
    new_description = build_card_description(new_claim)
    old_description = build_card_description(old_claim)
    assert "query=CALLE+FICTICIA+8%2C+04997+MADRID%2C+%C3%81VILA" in new_description
    assert [
        line for line in new_description.splitlines() if not line.startswith("[Google Maps]")
    ] == [line for line in old_description.splitlines() if not line.startswith("[Google Maps]")]
    old_payload = ClaimOut(**_record().model_dump(exclude={"subject"})).model_dump()
    new_payload = ClaimOut(
        **_record(postal_code="04997", province="ÁVILA").model_dump(exclude={"subject"})
    ).model_dump()
    assert new_payload == old_payload
    assert "postal_code" not in new_payload
    assert "province" not in new_payload


# Review regressions: multiline values must not look like new labels.
def test_regex_accepts_town_wrapped_before_inline_postcode_and_province():
    fields = _extract(
        "Datos del Siniestro:\nLocalidad:\n"
        "MADRID Código Postal: 04997 Provincia: ÁVILA\nTipo: Reparación\n"
    )
    assert fields.town == "MADRID"
    assert fields.postal_code == "04997"
    assert fields.province == "ÁVILA"


def test_regex_accepts_postcode_wrapped_before_inline_province():
    fields = _extract(
        "Datos del Siniestro:\nLocalidad: MADRID\n"
        "Código Postal:\n04997 Provincia: ÁVILA\nTipo: Reparación\n"
    )
    assert fields.postal_code == "04997"
    assert fields.province == "ÁVILA"


@pytest.mark.parametrize(
    "following_field",
    [
        "País: España",
        "Fecha efecto: 01/10/2020",
        "Causa Siniestro: fuga",
    ],
)
def test_regex_province_stops_before_other_inline_insurer_fields(following_field):
    fields = _extract(
        f"Datos del Siniestro:\nLocalidad: MADRID\nProvincia: ÁVILA {following_field}\n"
    )
    assert fields.province == "ÁVILA"


def test_regex_long_indented_continuation_completes_within_bounded_time():
    # Keep a pathological regex from hanging the entire test worker. Five
    # seconds leaves ample startup headroom for this 128 KiB email fragment.
    body = "Datos del Siniestro:\nProvincia: ÁVILA\n" + " " * 131_072 + "x\n"
    script = (
        "import sys\n"
        "from pipeline.claim_data import ClaimType\n"
        "from pipeline.extraction import RegexFieldExtractor\n"
        "body = sys.stdin.read()\n"
        "fields = RegexFieldExtractor().extract(ClaimType.DECLARACION_SINIESTRO, '', body, body)\n"
        "assert fields.province is not None\n"
        "print('completed')\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            input=body,
            text=True,
            capture_output=True,
            check=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        pytest.fail("Parsing a 128 KiB indented email did not complete within five seconds")
    assert result.stdout.strip() == "completed"


def test_regex_malformed_section_header_completes_within_bounded_time():
    # A short malformed section header must not stall the mailbox worker.
    # Isolate parsing so a regression cannot hang the rest of the test suite.
    body = "Datos del Siniestro:\nProvincia: ÁVILA\nDatos del " + " " * 8_192 + "x\n"
    script = (
        "import sys\n"
        "from pipeline.claim_data import ClaimType\n"
        "from pipeline.extraction import RegexFieldExtractor\n"
        "body = sys.stdin.read()\n"
        "fields = RegexFieldExtractor().extract(ClaimType.DECLARACION_SINIESTRO, '', body, body)\n"
        "assert fields.province is not None\n"
        "print('completed')\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            input=body,
            text=True,
            capture_output=True,
            check=True,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            "Parsing an 8 KiB malformed section header did not complete within five seconds"
        )
    assert result.stdout.strip() == "completed"


def test_regex_province_stops_at_unknown_label_on_next_line():
    fields = _extract(
        "Datos del Siniestro:\nLocalidad: MADRID\nProvincia: ÁVILA\nGarantía: fontanería\n"
    )
    assert fields.province == "ÁVILA"
