"""Tables from PDFs and scans: read correctly, doubtful values marked, nothing used without review."""
import io

import pytest
from PIL import Image, ImageDraw, ImageFont
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle

from src import documents
from src.ingest import IngestError
from tests.conftest import make_token

HEADER = ["Date", "Narration", "Debit", "Credit", "Balance"]
ROWS = [["01/03/2024", "Salary March", "", "50,000.00", "60,000.00"],
        ["03/03/2024", "Rent", "15,000.00", "", "45,000.00"],
        ["05/03/2024", "Electricity bill", "2,500.00", "", "42,500.00"],
        ["09/03/2024", "UPI grocery store", "1,200.00", "", "41,300.00"]]
X = [40, 130, 320, 400, 480]


def _text_pdf(rows=ROWS, password=None, pages=1):
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, encrypt=password)
    for page in range(pages):
        c.setFont("Helvetica", 10)
        c.drawString(40, 800, "Example Bank - statement of account")
        for i, row in enumerate([HEADER] + rows):
            for x, value in zip(X, row):
                c.drawString(x, 770 - 20 * i, value)
        c.drawString(280, 30, f"Page {page + 1} of {pages}")
        c.showPage()
    c.save()
    return buf.getvalue()


def _ruled_pdf():
    buf = io.BytesIO()
    table = Table([HEADER] + ROWS)
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    SimpleDocTemplate(buf, pagesize=A4).build([table])
    return buf.getvalue()


def _picture(rows=ROWS):
    image = Image.new("RGB", (1500, 100 + 70 * (len(rows) + 1)), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=30)
    for i, row in enumerate([HEADER] + rows):
        for x, value in zip([40, 300, 730, 970, 1220], row):
            draw.text((x, 50 + 70 * i), value, fill="black", font=font)
    return image


def _png(image, fmt="PNG"):
    buf = io.BytesIO()
    image.save(buf, format=fmt)
    return buf.getvalue()


@pytest.mark.parametrize("make", [_text_pdf, _ruled_pdf], ids=["positions", "ruled"])
def test_digital_pdf_is_read_exactly(make):
    doc = documents.read_document(make(), "statement.pdf")
    assert list(doc.table.columns) == HEADER
    assert doc.table.values.tolist() == ROWS
    assert doc.flags == [] and any("4" not in n and "3 of 3 rows add up" in n for n in doc.notes)


def test_repeated_headings_and_page_numbers_across_pages():
    doc = documents.read_document(_text_pdf(pages=3), "statement.pdf")
    assert len(doc.table) == 12 and set(doc.table["Date"]) == {r[0] for r in ROWS}


def test_password_protected_pdf():
    locked = _text_pdf(password="s3cret")
    with pytest.raises(documents.PasswordRequired, match="password protected"):
        documents.read_document(locked, "a.pdf")
    with pytest.raises(documents.PasswordRequired, match="did not open"):
        documents.read_document(locked, "a.pdf", "wrong")
    assert documents.read_document(locked, "a.pdf", "s3cret").table.values.tolist() == ROWS


def _compact(values):
    return [["".join(c.split()) for c in row] for row in values]


@pytest.mark.parametrize("name,make", [
    ("scan.png", lambda: _png(_picture())),
    ("photo.jpg", lambda: _png(_picture(), "JPEG")),
    ("scan.pdf", lambda: _png(_picture(), "PDF")),
])
def test_scans_are_read_with_ocr(name, make):
    doc = documents.read_document(make(), name)
    assert [c.strip() for c in doc.table.columns] == HEADER
    # OCR may lose a space inside words; the figures and dates must be exact.
    assert _compact(doc.table.values.tolist()) == _compact(ROWS)
    assert any("OCR" in n for n in doc.notes)


def test_a_wrong_figure_is_caught_by_the_balance_check():
    wrong = [list(r) for r in ROWS]
    wrong[2][4] = "43,500.00"
    doc = documents.read_document(_text_pdf(wrong), "a.pdf")
    assert {f["row"] for f in doc.flags if f["column"] == "Balance"} == {2, 3}
    newest_first = documents.read_document(_text_pdf(ROWS[::-1]), "a.pdf")
    assert newest_first.flags == []


@pytest.mark.parametrize("raw,name", [
    (b"", "a.pdf"), (b"not a pdf", "a.pdf"), (b"not an image", "a.png"), (_png(Image.new("RGB", (200, 200), "white")), "a.png"),
])
def test_unreadable_documents_give_a_clear_error(raw, name):
    with pytest.raises(IngestError):
        documents.read_document(raw, name)


def test_api_returns_documents_for_review_and_training_refuses_them(client):
    user = {"Authorization": f"Bearer {make_token('doc-user')}"}
    r = client.post("/ingest", headers=user, files={"file": ("s.pdf", _text_pdf(), "application/pdf")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["needs_review"] is True and body["rows"] == 4 and body["csv"].startswith("Date,Narration")

    locked = {"file": ("s.pdf", _text_pdf(password="pw1"), "application/pdf")}
    r = client.post("/ingest", headers=user, files=locked)
    assert r.status_code == 422 and "password" in r.json()["detail"]
    assert client.post("/ingest", headers=user, files=locked, data={"password": "pw1"}).status_code == 200

    r = client.post("/train", headers=user, files={"file": ("s.pdf", _text_pdf(), "application/pdf")},
                    data={"target_column": "Balance"})
    assert r.status_code == 400
    assert client.post("/ingest", files={"file": ("s.pdf", _text_pdf(), "application/pdf")}).status_code == 401


def test_tilted_scans_are_straightened():
    for angle in (3, -4):
        tilted = _picture().rotate(angle, expand=True, fillcolor="white")
        doc = documents.read_document(_png(tilted), "a.png")
        # Dates and amounts must be exact; OCR can misread a letter in free text ("bill" as "bi!!").
        figures = lambda rows: [[r[0], *r[2:]] for r in _compact(rows)]
        assert figures(doc.table.values.tolist()) == figures(ROWS), angle


def test_split_values_are_rejoined_and_odd_ones_flagged():
    assert documents._join("03/03/", "/2024") == "03/03/2024" and documents._join("Card", "payment") == "Card payment"
    rows = [list(r) for r in ROWS] + [[f"1{i}/03/2024", "x", "1.00", "", ""] for i in range(6)]
    rows[1][0] = "O3/O3/2024"
    doc = documents.read_document(_text_pdf(rows), "a.pdf")
    assert {"row": 1, "column": "Date", "reason": "expected a date"} in doc.flags
