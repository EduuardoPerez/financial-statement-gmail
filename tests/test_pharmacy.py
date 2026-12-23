from datetime import UTC, datetime
from hashlib import sha256

import pytest

from financial_statement_gmail.pharmacy import extract_pharmacy

NOW = datetime(2026, 2, 1, tzinfo=UTC)


def pdf(lines):
    """Build a small synthetic text PDF without another dependency."""
    stream = "BT /F1 10 Tf 50 750 Td 14 TL "
    stream += " T* ".join(f"({line}) Tj" for line in lines) + " ET"
    data = stream.encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
        b"/Encoding /WinAnsiEncoding >>",
        b"<< /Length "
        + str(len(data)).encode()
        + b" >>\nstream\n"
        + data
        + b"\nendstream",
    ]
    result = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(result))
        result.extend(f"{index} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(result)
    result.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        result.extend(f"{offset:010d} 00000 n \n".encode())
    result.extend(
        f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(result)


def extract(data, mime="application/pdf"):
    return extract_pharmacy(
        {
            "part_ref": "synthetic-pdf",
            "mime_type": mime,
            "sha256": sha256(data).hexdigest(),
        },
        data,
        provider="farmacity",
        retrieved_at=NOW,
    )


@pytest.mark.parametrize("paid,difference", [("75.00", "0.00"), ("75.01", "0.01")])
def test_mixed_invoice_precision_and_discrepancy(paid, difference):
    pytest.importorskip("pdfplumber")
    data = pdf(
        [
            "Fecha: 2026-01-12",
            "Cupon: 000123",
            "Medio de pago: Tarjeta",
            "Moneda: ARS",
            "ITEM 1 Example private description A 60.000 10.000 50.000",
            "ITEM 2 Example private description B 40.00 5.00 35.00",
            "Descuento factura: 5.00",
            "Cobertura: 5.00",
            f"Total pagado: {paid}",
        ]
    )
    candidate = extract(data, "application/octet-stream")
    invoice = candidate["pharmacy"]
    assert invoice["lines"][0]["retail"] == "60.000"
    assert invoice["lines"][0]["charged"] == "50.000"
    assert invoice["reconciliation"]["difference"] == difference + "0"
    assert invoice["reconciliation"]["state"] == (
        "balanced" if difference == "0.00" else "discrepancy"
    )
    assert candidate["total"] == paid
    assert "private description" not in str(candidate)


def test_unreadable_attachment_is_partial():
    candidate = extract(b"invalid")
    assert "unreadable_attachment" in candidate["limitations"]
    assert candidate["pharmacy"]["reconciliation"]["state"] == "incomplete"


def test_statement_difference_preserves_amount():
    from financial_statement_gmail.pharmacy import compare_statement

    candidate = {"total": "75.00", "currency": "ARS"}
    assert (
        compare_statement(candidate, {"amount": "-75.01", "currency": "ARS"}) == "0.01"
    )
    assert candidate["total"] == "75.00"
    assert compare_statement(candidate, {"amount": "75.00", "currency": "USD"}) is None
