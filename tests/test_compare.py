from compare import LineStatus, POStatus, evaluate_po
from compare_shipment import ShipmentLineStatus, ShipmentStatus, evaluate_shipment
from helpers import make_po, make_shipment

PRICES = {"SKU-A": 5.0, "SKU-B": 2.5}


# --- pricing ---------------------------------------------------------------


def test_pricing_all_match():
    result = evaluate_po(make_po(), PRICES)
    assert result.status == POStatus.ALL_MATCH
    assert [line.status for line in result.lines] == [LineStatus.OK, LineStatus.OK]


def test_pricing_mismatch_and_unknown_sku():
    po = make_po(lines=[("SKU-A", 10, 5.25), ("SKU-NEW", 1, 9.0)])
    result = evaluate_po(po, PRICES)
    assert result.status == POStatus.NEEDS_REVIEW
    mismatch, unknown = result.lines
    assert mismatch.status == LineStatus.PRICE_MISMATCH
    assert mismatch.delta == 0.25
    assert unknown.status == LineStatus.SKU_NOT_FOUND
    assert unknown.delta is None


def test_pricing_no_line_items():
    assert evaluate_po(make_po(lines=[]), PRICES).status == POStatus.NO_LINE_ITEMS


def test_pricing_ignores_float_noise():
    po = make_po(lines=[("SKU-A", 1, 5.00000001)])
    assert evaluate_po(po, PRICES).status == POStatus.ALL_MATCH


# --- shipment quantities ----------------------------------------------------


def test_shipment_all_match():
    result = evaluate_shipment(make_po(), make_shipment([("SKU-A", 10), ("SKU-B", 4)]))
    assert result.status == ShipmentStatus.ALL_MATCH
    assert result.shipped_items == {"SKU-A": 10, "SKU-B": 4}


def test_shipment_none_is_not_yet_shipped():
    assert evaluate_shipment(make_po(), None).status == ShipmentStatus.NOT_YET_SHIPPED


def test_shipment_without_lines_is_awaiting_confirmation_not_a_mismatch():
    result = evaluate_shipment(make_po(), make_shipment([]))
    assert result.status == ShipmentStatus.AWAITING_CONFIRMATION
    assert result.lines == []


def test_shipment_partial_allows_partial_invoice_of_shipped_items_only():
    shipment = make_shipment([("SKU-A", 6), ("SKU-EXTRA", 2)])
    result = evaluate_shipment(make_po(), shipment)
    assert result.status == ShipmentStatus.NEEDS_REVIEW
    by_sku = {line.sku: line.status for line in result.lines}
    assert by_sku == {
        "SKU-A": ShipmentLineStatus.QTY_MISMATCH,
        "SKU-B": ShipmentLineStatus.NOT_SHIPPED,
        "SKU-EXTRA": ShipmentLineStatus.UNEXPECTED_ITEM,
    }
    # Unexpected items are never invoiced; short-shipped ones are, at shipped qty.
    assert result.shipped_items == {"SKU-A": 6}
    assert result.partial_invoice_possible


def test_shipment_sums_duplicate_skus():
    po = make_po(lines=[("SKU-A", 3, 5.0), ("SKU-A", 7, 5.0)])
    result = evaluate_shipment(po, make_shipment([("SKU-A", 10)]))
    assert result.status == ShipmentStatus.ALL_MATCH
