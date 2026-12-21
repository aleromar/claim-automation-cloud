"""Black-box acceptance contract for roadmap #35 (REQ-1 through REQ-6)."""

import base64
import io
import json
import re
from datetime import UTC, datetime

import pytest
from azure.core.exceptions import ResourceNotFoundError
from PIL import Image
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

from app.metrics_routes import ClaimOut
from core.config import Settings
from core.state_store import ClaimRecord, StateStore
from pipeline.claim_data import ClaimData, ClaimType, build_card_description, build_card_name
from pipeline.entry import process_mailbox
from pipeline.extraction import ExtractorUsed, RegexFieldExtractor
from pipeline.llm_extraction import LlmFieldExtractor

SUBJECT = "Declaración de siniestro a colaborador 2099/100001"


def email(body, subject=SUBJECT):
    return {
        "id": "claim-one",
        "internalDate": "1",
        "payload": {
            "headers": [
                {"name": "Subject", "value": subject},
                {"name": "From", "value": "claims@example.com"},
            ],
            "body": {"data": base64.urlsafe_b64encode(body.encode()).decode()},
        },
    }


def body(location, before="", after=""):
    return (
        f"Compañía: Reale\nNif: 00000001A\nTomador: PERSONA FICTICIA\n{before}"
        "Datos del Siniestro:\nDirección: CALLE FICTICIA 12 2º A\n"
        f"{location}\nDescripción: Daño ficticio\nTipo: Reparable\n"
        f"Implicados:\nAsegurado: PERSONA FICTICIA\nTfno: 600000001\n{after}"
    )


@pytest.mark.parametrize(
    "location,postal,province,town",
    [
        (
            "Localidad: VILLANUEVA Código Postal: 04997 Provincia: ÁVILA",
            "04997",
            "ÁVILA",
            "VILLANUEVA",
        ),
        (
            "Localidad: VILLANUEVA\nCódigo Postal: 04997\nProvincia: ÁVILA",
            "04997",
            "ÁVILA",
            "VILLANUEVA",
        ),
        (
            "localidad: VILLANUEVA\ncódigo postal : 04997\nprovincia : ÁVILA",
            "04997",
            "ÁVILA",
            "VILLANUEVA",
        ),
        ("Localidad: VILLANUEVA Provincia: ÁVILA", None, "ÁVILA", "VILLANUEVA"),
        ("Localidad: VILLANUEVA Código Postal: 04997", "04997", None, "VILLANUEVA"),
        ("Localidad: VILLANUEVA\nCódigo Postal:\nProvincia:", None, None, "VILLANUEVA"),
        ("Localidad: VILLANUEVA", None, None, "VILLANUEVA"),
        (
            "Localidad: VILLANUEVA\nCódigo Postal: 04997\nProvincia: Santa Cruz de\n Tenerife",
            "04997",
            "Santa Cruz de Tenerife",
            "VILLANUEVA",
        ),
    ],
)
def test_req_1_2_3_location_fields_are_extracted_without_label_leakage(
    location, postal, province, town
):
    claim = ClaimData.from_msg_data(email(body(location)), RegexFieldExtractor())
    assert claim.postal_code == postal
    assert claim.province == province
    assert claim.town == town
    assert claim.address == "CALLE FICTICIA 12 2º A"
    assert claim.owner_name == "PERSONA FICTICIA"


@pytest.mark.parametrize(
    "message_body",
    [
        body(
            "Localidad: VILLANUEVA",
            before="Código Postal: 99999 Provincia: OTRA\n",
            after="Código Postal: 88888 Provincia: TERCERA\n",
        ),
        body(
            "Localidad: VILLANUEVA\nCódigo Postal:\nProvincia:",
            after="Código Postal: 88888 Provincia: TERCERA\n",
        ),
        "Localidad: VILLANUEVA\nImplicados:\nCódigo Postal: 88888 Provincia: TERCERA\n",
    ],
)
def test_req_2_new_fields_never_borrow_another_sections_location(message_body):
    fields = RegexFieldExtractor().extract(
        ClaimType.DECLARACION_SINIESTRO, SUBJECT, message_body, message_body
    )
    assert fields.postal_code is None
    assert fields.province is None


async def token():
    return "DUMMY"


def llm(answer=None, fail=False):
    def respond(messages, info):
        if fail:
            raise ModelHTTPError(503, "fake-model", {"error": "unavailable"})
        allowed = info.model_request_parameters.output_object.json_schema["properties"]
        payload = {key: value for key, value in answer.items() if key in allowed}
        return ModelResponse(parts=[TextPart(json.dumps(payload))], finish_reason="stop")

    return LlmFieldExtractor(
        Settings(
            field_extractor_backend="llm", foundry_endpoint="https://foundry.example/openai/v1/"
        ),
        token=token,
        model=FunctionModel(respond),
    )


@pytest.mark.parametrize(
    "postal,province,expected", [("04997", "ÁVILA", ("04997", "ÁVILA")), ("  ", "\t", (None, None))]
)
def test_req_1_2_4_llm_output_reaches_claim_data_and_blanks_are_missing(postal, province, expected):
    extractor = llm({"postal_code": postal, "province": province, "town": "VILLANUEVA"})
    try:
        claim = ClaimData.from_msg_data(email(body("Localidad: VILLANUEVA")), extractor)
        assert (claim.postal_code, claim.province) == expected
        assert claim.extractor_used == ExtractorUsed.LLM
    finally:
        extractor.close()


def test_req_4_regex_fallback_propagates_both_fields():
    extractor = llm(fail=True)
    try:
        claim = ClaimData.from_msg_data(
            email(body("Localidad: VILLANUEVA Código Postal: 04997 Provincia: ÁVILA")), extractor
        )
        assert (claim.postal_code, claim.province) == ("04997", "ÁVILA")
        assert claim.extractor_used == ExtractorUsed.REGEX_FALLBACK
    finally:
        extractor.close()


@pytest.mark.parametrize(
    "kind,subject",
    [
        (ClaimType.COMUNICACION_A_COLABORADOR, "Comunicación a colaborador 2099/100001"),
        (ClaimType.GESTION_CON_PERITO, "Gestión con Perito 2099/100001"),
    ],
)
@pytest.mark.parametrize("mode", ["regex", "llm"])
def test_req_4_comment_only_claims_do_not_gain_location_fields(kind, subject, mode):
    extractor = (
        RegexFieldExtractor() if mode == "regex" else llm({"observaciones": "Aviso ficticio"})
    )
    try:
        claim = ClaimData.from_msg_data(
            email(body("Localidad: VILLANUEVA Código Postal: 04997 Provincia: ÁVILA"), subject),
            extractor,
        )
        assert claim.type is kind
        assert claim.postal_code is None
        assert claim.province is None
    finally:
        extractor.close()


class MemoryTables:
    def __init__(self):
        self.rows = {}

    def get_table_client(self, name):
        return self

    def get_entity(self, partition_key, row_key):
        try:
            return self.rows[partition_key, row_key].copy()
        except KeyError:
            error = ResourceNotFoundError("missing entity")
            error.error_code = "ResourceNotFound"
            raise error from None

    def upsert_entity(self, entity, mode):
        self.rows[entity["PartitionKey"], entity["RowKey"]] = entity.copy()


class Gmail:
    def __init__(self, message):
        self.message = message
        self.labels = []

    def get_or_create_label_id(self, name):
        return name

    def list_unread_message_ids(self, query=None):
        return [self.message["id"]]

    def get_message(self, message_id):
        return self.message

    def modify_labels(self, message_id, add_label_ids, remove_label_ids):
        self.labels.append((add_label_ids, remove_label_ids))

    def count_messages_with_label(self, label_id):
        return 0


class Trello:
    def __init__(self):
        self.cards = []

    def create_full_card(self, **card):
        self.cards.append(card)
        return "https://trello.com/c/fake"


class Membretes:
    def get(self, name):
        buffer = io.BytesIO()
        Image.new("RGB", (60, 8), "white").save(buffer, format="PNG")
        return buffer.getvalue()


def test_req_5_6_real_mailbox_processing_persists_location_and_keeps_card_format():
    tables = MemoryTables()
    store = StateStore(tables)
    message = email(body("Localidad: VILLANUEVA Código Postal: 04997 Provincia: ÁVILA"))
    gmail, trello = Gmail(message), Trello()
    counts = process_mailbox(
        gmail,
        trello,
        Membretes(),
        store,
        float("inf"),
        RegexFieldExtractor(),
        allowed_domains=frozenset({"example.com"}),
    )
    assert counts.processed == 1
    assert counts.failed == 0
    record = store.get_claim("2099/100001")
    assert (record.postal_code, record.province) == ("04997", "ÁVILA")
    entity = next(iter(tables.rows.values()))
    assert entity["postal_code"] == "04997"
    assert entity["province"] == "ÁVILA"
    assert trello.cards[0]["name"] == "VILLANUEVA 2099/100001 PERSONA FICTICIA"
    # Roadmap #34 permits one Maps link; #35 still preserves every original field.
    description = trello.cards[0]["description"]
    maps_line = re.compile(
        r"^\[Google Maps\]\(https://www\.google\.com/maps/search/\?api=1&query=[^\s]+\)\n?$"
    )
    lines = description.splitlines(keepends=True)
    assert sum(bool(maps_line.fullmatch(line)) for line in lines) <= 1
    assert "".join(line for line in lines if not maps_line.fullmatch(line)) == (
        "Empresa de seguros: Reale\nNIF: 00000001A\nDirección: CALLE FICTICIA 12 2º A\n"
        "Teléfono: 600000001\nPoblación: VILLANUEVA\nDescripción: Daño ficticio\n"
    )
    assert trello.cards[0]["pdf_bytes"].startswith(b"%PDF-")
    assert set(ClaimOut(**record.model_dump()).model_dump()) == {
        "at",
        "claim_ref",
        "type",
        "town",
        "owner",
        "card_url",
    }
    previous = entity.copy()
    again = process_mailbox(
        gmail,
        trello,
        Membretes(),
        store,
        float("inf"),
        RegexFieldExtractor(),
        allowed_domains=frozenset({"example.com"}),
    )
    assert again.processed == 1
    assert len(trello.cards) == 1
    assert next(iter(tables.rows.values())) == previous


def test_req_5_old_records_default_to_none_and_none_is_not_written():
    tables = MemoryTables()
    store = StateStore(tables)
    old_record = ClaimRecord(
        at=datetime(2099, 1, 1, tzinfo=UTC),
        claim_ref="2099/100002",
        subject=SUBJECT,
        type="DECLARACION_SINIESTRO",
        card_url="https://trello.com/c/old",
    )
    store.record_claim(old_record)
    entity = next(iter(tables.rows.values()))
    assert "postal_code" not in entity
    assert "province" not in entity
    loaded = store.get_claim("2099/100002")
    assert loaded.postal_code is None
    assert loaded.province is None


def test_req_1_6_old_claim_input_remains_valid_without_new_values():
    claim = ClaimData(
        year="2099",
        claim_number="100003",
        subject=SUBJECT,
        email_body="",
        type=ClaimType.DECLARACION_SINIESTRO,
        address="CALLE FICTICIA 12",
        town="VILLANUEVA",
    )
    assert claim.postal_code is None
    assert claim.province is None
    assert build_card_name(claim).startswith("VILLANUEVA ")
    assert "Código Postal" not in build_card_description(claim)
    assert "Provincia" not in build_card_description(claim)
