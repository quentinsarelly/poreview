import importlib

import pytest

import csv_po
from price_list import _parse_price

# Every top-level module, so a syntax error or broken import anywhere -- the
# listener and CLI included, which have no other tests -- fails CI.
MODULES = [
    "camelot_client", "compare", "compare_shipment", "config", "csv_po",
    "invoice_digest", "invoicing", "main", "odoo_client", "price_list", "socket_watchdog",
    "slack_listener", "slack_notify", "spring_client", "state", "workflow",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)


@pytest.mark.parametrize(
    "raw, expected",
    [("$12.00 ", 12.0), ("1,234.50", 1234.5), ("7", 7.0), ("", None), (None, None), ("n/a", None)],
)
def test_parse_price(raw, expected):
    assert _parse_price(raw) == expected


def test_load_pos_from_csv_groups_rows_into_pos(tmp_path):
    path = tmp_path / "po.csv"
    path.write_text(
        "po.po_num,retailer.tp_name,po_item.po_item_qty_ordered,po_item.po_item_unit_price,"
        "product.product_vendor_item_num\n"
        "P1-3840,Target Stores,10,5.00,SKU-A\n"
        "P1-3840,Target Stores,4,2.50,SKU-B\n"
        "P2-3841,Target Stores,1,9.00,SKU-C\n"
        ",,,,\n",
        encoding="utf-8-sig",
    )
    pos = csv_po.load_pos_from_csv(str(path))
    assert [p["po_num"] for p in pos] == ["P1-3840", "P2-3841"]
    assert len(pos[0]["po_items"]["po_item"]) == 2
    assert pos[0]["po_items"]["po_item"][1]["product"]["product_vendor_item_num"] == "SKU-B"
