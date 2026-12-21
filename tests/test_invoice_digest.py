from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import invoice_digest
import workflow
from slack_notify import format_pending_invoices

LA = ZoneInfo("America/Los_Angeles")


@pytest.mark.parametrize(
    "now, expected",
    [
        (datetime(2026, 12, 21, 8, 59, tzinfo=LA), "2026-12-21T09:00:00-08:00"),  # Mon, before 9
        (datetime(2026, 12, 21, 9, 0, tzinfo=LA), "2026-12-22T09:00:00-08:00"),   # Mon, at 9
        (datetime(2026, 12, 25, 10, 0, tzinfo=LA), "2026-12-28T09:00:00-08:00"),  # Fri after 9
        (datetime(2026, 12, 19, 12, 0, tzinfo=LA), "2026-12-21T09:00:00-08:00"),  # Saturday
        (datetime(2027, 3, 12, 10, 0, tzinfo=LA), "2027-03-15T09:00:00-07:00"),   # over DST
        (datetime(2026, 12, 21, 18, 0, tzinfo=ZoneInfo("UTC")), "2026-12-22T09:00:00-08:00"),
    ],
)
def test_next_run(now, expected):
    assert invoice_digest.next_run(now).isoformat() == expected


def test_format_pending_invoices():
    text = format_pending_invoices([
        workflow.PendingInvoice("P1-3840", "2026-12-16 12:38:57", 51620.0),
        workflow.PendingInvoice("P2-3841", None, 0.0),
    ])
    assert "2 Target POs are ready to invoice" in text
    assert "`P1-3840` — ASN 2026-12-16 — $51,620.00" in text
    assert "`P2-3841` — ASN unknown — $0.00" in text
    assert "/po-invoice PO_NUMBER SHIPMENT_ID" in text


def test_format_pending_invoices_singular():
    text = format_pending_invoices([workflow.PendingInvoice("P1-3840", None, 1.0)])
    assert "1 Target PO is ready" in text


def test_run_once_posts_only_when_something_is_pending(monkeypatch):
    posted = []
    monkeypatch.setattr(invoice_digest, "post_text", lambda text, url: posted.append(url))

    monkeypatch.setattr(workflow, "find_pending_invoices", lambda clients, rid: [])
    assert invoice_digest.run_once(None, "135", "https://hook") == 0
    assert posted == []

    pending = [workflow.PendingInvoice("P1-3840", None, 1.0)]
    monkeypatch.setattr(workflow, "find_pending_invoices", lambda clients, rid: pending)
    assert invoice_digest.run_once(None, "135", "https://hook") == 1
    assert posted == ["https://hook"]
