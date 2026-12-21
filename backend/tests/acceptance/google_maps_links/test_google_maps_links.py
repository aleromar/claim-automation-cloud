"""Independent black-box acceptance coverage for Google Maps REQ-1–5.

Given structured claims, when the public builders/mailbox entry are called,
then only their observable output and injected service submissions are asserted.
"""

import base64
import io
import re
import socket
from time import monotonic
from urllib.parse import parse_qs, urlsplit

import pytest
from PIL import Image

from pipeline.claim_data import ClaimData, ClaimType, build_card_description
from pipeline.entry import process_mailbox
from pipeline.extraction import ClaimFields


LOCATION = dict(
    address="AVENIDA FICTICIA 8", town="VILLANUEVA", postal_code="34997", province="PALENCIA"
)


def claim(**changes):
    return ClaimData(
        **(
            dict(
                year="2026",
                claim_number="12345",
                subject="Declaración de siniestro a colaborador 2026/12345",
                email_body="An unrelated location: Sevilla 99",
                type=ClaimType.DECLARACION_SINIESTRO,
                owner_name="Persona de Prueba",
                **LOCATION,
            )
            | changes
        )
    )


def query(description):
    links = re.findall(r"\[Google Maps\]\(([^\s]+)\)", description)
    assert len(links) == 1, "Expected exactly one Markdown Google Maps link"
    url = links[0]
    assert url.startswith("https://www.google.com/maps/search/?api=1&query=")
    parts = urlsplit(url)
    assert parts.fragment == ""
    values = parse_qs(parts.query)
    assert set(values) == {"api", "query"}
    assert values["api"] == ["1"]
    assert len(values["query"]) == 1
    assert all(ord(char) < 128 for char in url), "Non-ASCII query text must be encoded"
    return values["query"][0]


def test_req1_complete_location_link_is_near_location_fields():
    # Given a full location, when rendered, then the query and local placement are correct.
    description = build_card_description(claim())
    assert query(description) == "AVENIDA FICTICIA 8, 34997 VILLANUEVA, PALENCIA"
    lines = description.splitlines()
    location_lines = [
        i for i, line in enumerate(lines) if line.startswith(("Dirección:", "Población:"))
    ]
    maps_line = next(i for i, line in enumerate(lines) if "[Google Maps]" in line)
    assert min(abs(maps_line - i) for i in location_lines) <= 2


@pytest.mark.parametrize(
    "postal,province,expected",
    [
        (None, None, "AVENIDA FICTICIA 8, VILLANUEVA"),
        ("34997", None, "AVENIDA FICTICIA 8, 34997 VILLANUEVA"),
        (None, "PALENCIA", "AVENIDA FICTICIA 8, VILLANUEVA, PALENCIA"),
        (" ", " NuLl ", "AVENIDA FICTICIA 8, VILLANUEVA"),
        ("nOnE", "", "AVENIDA FICTICIA 8, VILLANUEVA"),
    ],
)
def test_req1_req2_optional_location_parts_are_omitted(postal, province, expected):
    assert query(build_card_description(claim(postal_code=postal, province=province))) == expected


@pytest.mark.parametrize("field", ["address", "town"])
@pytest.mark.parametrize("missing", [None, "", " \t ", "None", " null ", "nOnE", "NULL"])
def test_req2_unusable_required_location_omits_link(field, missing):
    description = build_card_description(claim(**{field: missing}))
    assert "[Google Maps]" not in description
    assert "google.com/maps" not in description


def test_req2_query_trims_only_outer_whitespace_and_preserves_visible_fields():
    original = claim(
        address="  Calle  Mayor 12B  ",
        town="  Ávila ",
        postal_code=" 05001 ",
        province=" ÁVILA  ",
        insurance_company="  Empresa  ",
        nif="  X  ",
        phone_number=" 600 000 000 ",
        description=" descripción original ",
    )
    description = build_card_description(original)
    assert query(description) == "Calle  Mayor 12B, 05001 Ávila, ÁVILA"
    for label, field in [
        ("Empresa de seguros", "insurance_company"),
        ("NIF", "nif"),
        ("Dirección", "address"),
        ("Teléfono", "phone_number"),
        ("Población", "town"),
        ("Descripción", "description"),
    ]:
        assert f"{label}: {getattr(original, field)}\n" in description


@pytest.mark.parametrize(
    "address,expected",
    [
        ("AVENIDA FICTICIA 8 2º DCHA", "AVENIDA FICTICIA 8"),
        ("CALLE MAYOR 12 3º IZDA", "CALLE MAYOR 12"),
    ],
)
def test_req3_confident_floor_door_is_removed_only_from_query(address, expected):
    description = build_card_description(claim(address=address))
    assert query(description) == f"{expected}, 34997 VILLANUEVA, PALENCIA"
    assert f"Dirección: {address}\n" in description


@pytest.mark.parametrize(
    "address",
    [
        "CALLE MAYOR 12B",
        "CALLE MAYOR 12 bis",
        "CALLE 2 DE MAYO 14",
        "AVENIDA FICTICIA",
        "CAMINO RURAL S/N",
        "CALLE MAYOR 12 2",
        "CALLE MAYOR 12 A",
        "CALLE MAYOR 12 ANEXO",
        "CALLE MAYOR DCHA",
        "CALLE 2º CENTENARIO 8",
        "CALLE MAYOR 12 LOCAL 2",
    ],
)
def test_req4_building_numbers_street_numbers_and_ambiguity_are_preserved(address):
    assert query(build_card_description(claim(address=address))) == (
        f"{address}, 34997 VILLANUEVA, PALENCIA"
    )


@pytest.mark.parametrize(
    "address,town,province",
    [
        ("C/ Peña & Niño 12, (esquina #1)", "San José", "Ávila"),
        ("Paseo de la Constitución 4/6", "L'Hospitalet", "Barcelona"),
        ("CALLE A+B? 7", "Muñoz", "Córdoba"),
    ],
)
def test_req5_accents_spaces_and_punctuation_round_trip(address, town, province):
    assert query(build_card_description(claim(address=address, town=town, province=province))) == (
        f"{address}, 34997 {town}, {province}"
    )


def test_req5_builder_uses_structured_fields_without_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Location rendering attempted a network connection")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    description = build_card_description(
        claim(email_body="Calle Falsa 99, Sevilla", subject="Location override: Madrid")
    )
    assert query(description) == "AVENIDA FICTICIA 8, 34997 VILLANUEVA, PALENCIA"


class Mailbox:
    def __init__(self, subject, body):
        self.message = dict(
            id="message-1",
            internalDate="1",
            payload=dict(
                headers=[
                    dict(name="Subject", value=subject),
                    dict(name="From", value="claims@example.test"),
                ],
                body=dict(data=base64.urlsafe_b64encode(body.encode()).decode()),
            ),
        )
        self.labels = []

    def list_unread_message_ids(self, query=None):
        return ["message-1"]

    def get_message(self, message_id):
        return self.message

    def get_or_create_label_id(self, name):
        return name

    def modify_labels(self, message_id, add_label_ids, remove_label_ids):
        self.labels.append((message_id, add_label_ids, remove_label_ids))

    def count_messages_with_label(self, label_id):
        return sum(label_id in added for _, added, _ in self.labels)


class Board:
    def __init__(self):
        self.created = []
        self.comments = []

    def create_full_card(self, **card):
        self.created.append(card)
        return "https://trello.com/c/acceptance"

    def find_card_by_claim_ref(self, ref):
        return {"id": "existing"}

    def add_comment(self, card_id, text):
        self.comments.append((card_id, text))


class History:
    def __init__(self):
        self.rows = []

    def get_claim(self, ref):
        return None

    def record_claim(self, record):
        self.rows.append(record)


class Extractor:
    def __init__(self, fields):
        self.fields = fields

    def extract(self, *args):
        return ClaimFields(**self.fields)


class Letterheads:
    def get(self, name):
        data = io.BytesIO()
        Image.new("RGB", (60, 8), "white").save(data, format="PNG")
        return data.getvalue()


def run_mailbox(
    subject="Declaración de siniestro a colaborador 2026/12345",
    body="Unrelated location: Sevilla 99",
    **fields,
):
    mailbox, board, history = Mailbox(subject, body), Board(), History()
    counts = process_mailbox(
        mailbox,
        board,
        Letterheads(),
        history,
        deadline=monotonic() + 30,
        extractor=Extractor(LOCATION | dict(owner_name="Persona") | fields),
        allowed_domains=frozenset({"example.test"}),
    )
    return counts, mailbox, board, history


def test_req1_new_card_submission_contains_maps_link_and_original_address():
    counts, mailbox, board, history = run_mailbox(address="AVENIDA FICTICIA 8 2º DCHA")
    assert (counts.processed, counts.failed) == (1, 0)
    assert len(board.created) == len(history.rows) == 1
    card = board.created[0]
    assert query(card["description"]) == "AVENIDA FICTICIA 8, 34997 VILLANUEVA, PALENCIA"
    assert "Dirección: AVENIDA FICTICIA 8 2º DCHA\n" in card["description"]
    assert card["pdf_bytes"].startswith(b"%PDF")
    assert mailbox.labels == [("message-1", ["procesado"], ["UNREAD"])]


@pytest.mark.parametrize(
    "subject,body",
    [
        ("Declaración de siniestro a colaborador 2026/12345", "claim"),
        ("Declaración de siniestro a colaborador urgente 2026/12345", "claim"),
        ("Solicitud de asistencia a colaborador 2026/12345", "SERVICIO BRICO HOGAR"),
        ("Solicitud de asistencia a colaborador 2026/12345", "ENVÍO DE PROFESIONALES"),
        ("Solicitud de asistencia a colaborador 2026/12345", "ELECTRICIDAD DE EMERGENCIA"),
    ],
)
@pytest.mark.parametrize("town", [None, ""])
def test_req2_missing_town_still_creates_each_card_type(subject, body, town):
    counts, mailbox, board, history = run_mailbox(subject=subject, body=body, town=town)
    assert (counts.processed, counts.failed) == (1, 0)
    assert len(board.created) == len(history.rows) == 1
    card = board.created[0]
    assert "google.com/maps" not in card["description"]
    assert card["name"].strip() == "2026/12345 Persona"
    assert "None" not in card["comment"]
    assert "VILLANUEVA" not in card["comment"]
    assert mailbox.labels == [("message-1", ["procesado"], ["UNREAD"])]


@pytest.mark.parametrize(
    "subject", ["Comunicación a colaborador 2026/12345", "Gestión con Perito 2026/12345"]
)
def test_req2_comment_only_branch_keeps_notice_without_requiring_town(subject):
    counts, mailbox, board, history = run_mailbox(
        subject=subject,
        town=None,
        observaciones="Aviso original",
        body="Aviso original AVISO LEGAL",
    )
    assert (counts.processed, counts.failed) == (1, 0)
    assert board.created == history.rows == []
    assert board.comments == [("existing", "@board Aviso original")]
    assert mailbox.labels == [("message-1", ["procesado"], ["UNREAD"])]
