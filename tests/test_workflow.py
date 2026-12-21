"""workflow.py with fake Spring/Odoo clients -- nothing here touches a network."""

from types import SimpleNamespace

import pytest

import workflow
from helpers import make_po


class FakeSpring:
    def __init__(self, pos=None, invoices=None):
        self.pos = pos or []
        self.invoices = invoices or {}  # invoice_num -> invoice dict

    def get_pos_for_retailer(self, retailer_id):
        return self.pos

    def get_invoices(self, attr, op, value):
        assert (attr, op) == ("invoice_num", "eq")
        return [self.invoices[value]] if value in self.invoices else []


class FakeOdoo:
    def __init__(self, invoices=None):
        self.invoices = invoices or {}  # invoice_num -> move dict

    def find_invoice_by_reference(self, invoice_num):
        return self.invoices.get(invoice_num)


def make_clients(spring=None, odoo=None):
    return workflow.Clients(
        config=SimpleNamespace(),
        _spring=spring or FakeSpring(),
        _odoo=odoo or FakeOdoo(),
    )


# --- find_pending_invoices --------------------------------------------------


def test_find_pending_invoices_only_shipped_and_uninvoiced_oldest_first():
    pos = [
        make_po("P-NOT-SHIPPED-40", po_ship_status="0", po_invoice_status="0"),
        make_po("P-CANCELLED-40", po_ship_status="-2", po_invoice_status="0"),
        make_po("P-DONE-40", po_ship_status="1", po_invoice_status="1"),
        make_po("P-NEWER-41", po_ship_status="1", po_invoice_status="0",
                po_last_asn_date="2026-12-17 09:00:00"),
        make_po("P-OLDER-42", po_ship_status="1", po_invoice_status="0",
                po_last_asn_date="2026-12-16 12:00:00",
                lines=[("SKU-A", 3, 10.0), ("SKU-B", 2, 1.25)]),
    ]
    pending = workflow.find_pending_invoices(make_clients(FakeSpring(pos)), "135")
    assert [p.po_num for p in pending] == ["P-OLDER-42", "P-NEWER-41"]
    assert pending[0].order_value == pytest.approx(32.5)
    assert pending[0].asn_date == "2026-12-16 12:00:00"


def test_find_pending_invoices_empty():
    assert workflow.find_pending_invoices(make_clients(), "135") == []


# --- resolve_invoice_num ----------------------------------------------------


def test_resolve_invoice_num_free_base():
    res = workflow.resolve_invoice_num(make_clients(), "P1-3840", "TAR26121640")
    assert res.invoice_num == "TAR26121640"
    assert res.already_invoiced_as is None
    assert res.skipped == []


def test_resolve_invoice_num_skips_numbers_owned_by_other_pos():
    spring = FakeSpring(invoices={"TAR26121640": {"po_num": "OTHER-3840", "invoice_id": 1}})
    odoo = FakeOdoo({"TAR26121640B": {"ref": "THIRD-3840", "id": 2, "state": "draft"}})
    res = workflow.resolve_invoice_num(make_clients(spring, odoo), "P1-3840", "TAR26121640")
    assert res.invoice_num == "TAR26121640C"
    assert len(res.skipped) == 2


def test_resolve_invoice_num_rerun_finds_existing_instead_of_allocating_new():
    # The property that makes re-runs safe: a PO that already owns a number
    # must never be handed the next free one.
    spring = FakeSpring(invoices={"TAR26121640": {"po_num": "OTHER-3840", "invoice_id": 1}})
    odoo = FakeOdoo({"TAR26121640B": {"ref": "P1-3840", "id": 2, "state": "draft"}})
    res = workflow.resolve_invoice_num(make_clients(spring, odoo), "P1-3840", "TAR26121640")
    assert res.invoice_num is None
    assert res.already_invoiced_as == "TAR26121640B"


def test_resolve_invoice_num_gives_up_after_z():
    base = "TAR26121640"
    taken = {
        c: {"po_num": "OTHER", "invoice_id": i}
        for i, c in enumerate(workflow.invoicing.invoice_num_candidates(base))
    }
    with pytest.raises(workflow.WorkflowError):
        workflow.resolve_invoice_num(make_clients(FakeSpring(invoices=taken)), "P1-3840", base)


def test_missing_env_is_reported_all_at_once():
    config = SimpleNamespace(spring_base_url=None, spring_api_user="u", spring_api_key=None)
    with pytest.raises(workflow.WorkflowError, match="SPRING_API_BASE_URL, SPRING_API_KEY"):
        workflow.require_spring_env(config)
