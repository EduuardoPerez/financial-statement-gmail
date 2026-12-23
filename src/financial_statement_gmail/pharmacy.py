"""Minimal itemized pharmacy evidence from bounded PDF attachments."""

import io
import logging
import re
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any

from .contract import amount, digest, validate_candidate

VERSION = "pharmacy-1.0"
MONEY = r"-?\d+(?:[.,]\d+)?"
LINE = re.compile(
    rf"^ITEM\s+({MONEY})\s+(.+?)\s+({MONEY})\s+({MONEY})\s+({MONEY})$",
    re.IGNORECASE,
)


def _decimal(value: str) -> str:
    return value.replace(",", ".")


def _field(source: str, name: str) -> str | None:
    matches = re.findall(rf"(?im)^\s*{name}\s*:\s*([^\n]+)$", source)
    return matches[0].strip() if len(matches) == 1 else None


def _value(source: str, name: str) -> str | None:
    value = _field(source, name)
    return _decimal(value) if value and re.fullmatch(MONEY, value) else None


def reconcile(invoice: dict[str, Any], paid: str | None) -> dict[str, Any]:
    lines = invoice["lines"]
    adjustments = invoice["invoice_adjustments"]
    if not lines or paid is None or None in adjustments.values():
        return {"state": "incomplete", "difference": None}
    if any(line["charged"] is None for line in lines):
        return {"state": "incomplete", "difference": None}
    net = sum((amount(line["charged"]) for line in lines), Decimal(0))
    net -= sum((amount(value) for value in adjustments.values()), Decimal(0))
    difference = amount(paid) - net
    return {
        "state": "balanced" if difference == 0 else "discrepancy",
        "difference": format(difference, "f"),
    }


def extract_pharmacy(
    reference: dict[str, Any], data: bytes, *, provider: str, retrieved_at: datetime
) -> dict[str, Any] | None:
    if provider != "farmacity" or retrieved_at.tzinfo is None:
        raise ValueError("invalid pharmacy extraction context")
    if reference["mime_type"] not in {"application/pdf", "application/octet-stream"}:
        return None
    content_hash = sha256(data).hexdigest()
    if reference.get("sha256") != content_hash:
        raise ValueError("source digest mismatch")
    limitations = set()
    source = ""
    if not data.startswith(b"%PDF-"):
        limitations.add("unreadable_attachment")
    else:
        try:
            import pdfplumber

            # Parser diagnostics can contain source text. Keep the parse silent.
            previous_disable = logging.root.manager.disable
            logging.disable(logging.CRITICAL)
            try:
                with pdfplumber.open(io.BytesIO(data)) as pdf:
                    if len(pdf.pages) > 20:
                        limitations.add("page_limit")
                    else:
                        source = "\n".join(
                            page.extract_text() or "" for page in pdf.pages
                        )
            finally:
                logging.disable(previous_disable)
        except ImportError:
            limitations.add("pdf_provider_unavailable")
        except Exception:
            # Parser errors may contain private document text; expose only a code.
            limitations.add("unreadable_attachment")
    if not source:
        limitations.add("missing_invoice_text")
    lines = []
    for raw in source.splitlines():
        match = LINE.fullmatch(raw.strip())
        if match:
            quantity, _, retail, promotion, charged = match.groups()
            line = {
                "quantity": _decimal(quantity),
                "retail": _decimal(retail),
                "promotion": _decimal(promotion),
                "charged": _decimal(charged),
            }
            if amount(line["retail"]) - amount(line["promotion"]) != amount(
                line["charged"]
            ):
                limitations.add("line_discrepancy")
            lines.append(line)
        elif raw.strip().upper().startswith("ITEM "):
            limitations.add("unreadable_item")
    day = _field(source, "fecha")
    if day:
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            day = None
    coupon = _field(source, "cup[oó]n")
    payment_method = _field(source, "medio de pago")
    # Allow only coarse payment instrument labels; never retain an account number.
    if payment_method not in {"Tarjeta", "Efectivo", "Billetera", "Débito", "Crédito"}:
        payment_method = None
    paid = _value(source, "total pagado")
    invoice: dict[str, Any] = {
        "coupon": coupon
        if coupon and re.fullmatch(r"[0-9A-Za-z-]{1,40}", coupon)
        else None,
        "payment_method": payment_method,
        "lines": lines,
        "invoice_adjustments": {
            "promotion": _value(source, "descuento factura"),
            "coverage": _value(source, "cobertura"),
        },
        "identity_state": "unresolved",
    }
    invoice["reconciliation"] = reconcile(invoice, paid)
    if invoice["reconciliation"]["state"] != "balanced":
        limitations.add("invoice_" + invoice["reconciliation"]["state"])
    if not day or not invoice["coupon"] or not payment_method:
        limitations.add("incomplete_invoice_reference")
    candidate = {
        "evidence_id": digest([provider, reference["part_ref"], content_hash, VERSION]),
        "provider": provider,
        "source_reference": reference["part_ref"],
        "content_sha256": content_hash,
        "retrieved_at": retrieved_at.isoformat(),
        "extractor_version": VERSION,
        "merchant": "Farmacity",
        "receipt_date": day,
        "currency": "ARS" if _field(source, "moneda") == "ARS" else None,
        "total": paid,
        "limitations": sorted(limitations),
        "items": [
            {
                "description": f"Invoice line {index}",
                "total": line["charged"],
                "kind": "item",
            }
            for index, line in enumerate(lines, 1)
        ],
        "pharmacy": invoice,
    }
    validate_candidate(candidate)
    return candidate


def compare_statement(candidate: dict[str, Any], request: dict[str, Any]) -> str | None:
    """A difference is evidence for review and never adjusts the invoice."""
    if candidate["total"] is None or candidate["currency"] != request["currency"]:
        return None
    return format(abs(amount(request["amount"])) - amount(candidate["total"]), "f")
