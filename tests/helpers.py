"""Synthetic fixtures shared by the tests. No real PO data: the real CSV
exports are gitignored on purpose and must stay out of the repo."""

from typing import Any


def make_po(
    po_num: str = "10000000001-3840",
    lines: list[tuple[str, float, float]] | None = None,
    **fields: Any,
) -> dict[str, Any]:
    """A PO dict shaped like spring_client._parse_po_element's output.
    lines: (sku, qty_ordered, unit_price)."""
    if lines is None:
        lines = [("SKU-A", 10, 5.0), ("SKU-B", 4, 2.5)]
    items = [
        {
            "po_item_id": str(1000 + i),
            "po_item_qty_ordered": str(qty),
            "po_item_unit_price": str(price),
            "po_item_buyer_item_num": f"DPCI-{i}",
            "product": {"product_vendor_item_num": sku},
        }
        for i, (sku, qty, price) in enumerate(lines)
    ]
    po = {
        "po_id": "555",
        "po_num": po_num,
        "po_acknowledge_status": "1",
        "po_last_asn_date": None,
        "po_ship_status": "0",
        "po_invoice_status": "0",
        "retailer_id": "135",
        "retailer": {"retailer_name": "Target Stores"},
        "po_items": {"po_item": items},
    }
    po.update(fields)
    return po


def make_shipment(
    lines: list[tuple[str, float]] | None,
    shipment_id: str = "S0000001",
    ship_date: str = "12/16/26",
) -> dict[str, Any]:
    """A shipment dict shaped like camelot_client._parse_shipment_advice's output.
    lines: (sku, qty_shipped); None or [] means not yet ship-confirmed."""
    return {
        "shipment_id": shipment_id,
        "order_ref_number": "10000000001-3840",
        "order_status": "Shipped",
        "ship_date": ship_date,
        "lines": [
            {"item_number": sku, "qty_ordered": qty, "qty_shipped": qty}
            for sku, qty in (lines or [])
        ],
    }
