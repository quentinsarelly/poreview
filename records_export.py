#!/usr/bin/env python3
"""Export Target EDI purchase orders and shipment/BOL history from Spring to CSV.

Built for finance / lender due-diligence requests, and meant to be re-run
monthly to keep a record. Read-only: only Spring export (GET) endpoints are
called, nothing is created or sent.

Usage:
    python records_export.py                    # full history Spring holds
    python records_export.py --month 2026-11    # one calendar month
    python records_export.py --since 2026-09-01 --until 2026-11-30
    python records_export.py --out ~/Desktop/target-records

Writes three CSVs (UTF-8 with BOM so Excel opens accents correctly):
    target_pos.csv           one row per PO (EDI 850 header + totals)
    target_po_lines.csv      one row per PO line item
    target_shipments.csv     one row per shipment (EDI 856 ASN), with BOL

Date filters: POs by po_created (when Spring received the original 850 --
not edi_po_created, which moves forward when an 860 change arrives) and
shipments by ship_info_ship_date. Shipments with no ship date yet (unsent
draft ASNs) only appear in a full-history export.

What "BOL" means here: these are the BOL *numbers* sent to Target on the
ASN, not the signed BOL documents. Spring holds no BOL PDFs -- those come from
Camelot or the carrier. Spring's own master_bol field is empty on most of our
shipments; for LTL/truckload the 17-digit VICS BOL number is what we put in
ship_info_tracking instead. bol_number therefore takes master_bol when set,
otherwise ship_info_tracking when it's a 17-digit VICS number, and is left
blank for parcel shipments (FedEx/UPS), whose tracking numbers are not BOLs.
"""

import argparse
import calendar
import csv
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from config import Config
from spring_client import SpringSystemsClient

_VICS_BOL = re.compile(r"^\d{17}$")

PO_COLUMNS = [
    "po_num", "po_original_num", "po_type", "po_rel_num", "po_id",
    "po_created", "po_updated", "edi_po_created", "updated_by_860",
    "ship_not_before_date", "ship_no_later_date",
    "ship_to_dc_code", "ship_to_dc_name", "ship_to_city", "ship_to_state",
    "department", "vendor_number",
    "line_count", "total_units_ordered", "total_value_ordered",
    "payment_terms_net_days", "payment_terms_basis", "fob_location",
    "shipping_pay_method",
    "po_acknowledge_status", "po_ship_status", "po_invoice_status",
    "po_last_asn_date", "po_last_invoice_date",
    "edi_interchange_control_num", "edi_transaction_control_num",
]

LINE_COLUMNS = [
    "po_num", "po_created", "line_num", "vendor_sku", "target_dpci", "gtin",
    "description", "color", "qty_ordered", "qty_confirmed", "uom",
    "unit_cost", "line_value", "retail_price", "pack", "line_status",
]

SHIPMENT_COLUMNS = [
    "ship_info_id", "po_nums", "ship_date", "asn_status", "carrier",
    "carrier_scac", "bol_number", "master_bol", "tracking_or_pro",
    "ship_to_dc_code", "ship_to_dc_name", "cartons", "units",
    "weight", "weight_uom", "asn_created", "asn_sent_to_target",
]


def main() -> int:
    args = _parse_args()
    since, until = _date_range(args)
    config = Config.load()
    missing = [
        n for n, v in [
            ("SPRING_API_BASE_URL", config.spring_base_url),
            ("SPRING_API_USER", config.spring_api_user),
            ("SPRING_API_KEY", config.spring_api_key),
        ] if not v
    ]
    retailer_id = args.retailer_id or config.spring_retailer_id
    if not retailer_id:
        missing.append("SPRING_RETAILER_ID")
    if missing:
        print(f"Missing in .env: {', '.join(missing)}", file=sys.stderr)
        return 2

    client = SpringSystemsClient(
        config.spring_base_url, config.spring_api_user, config.spring_api_key
    )

    po_rows: list[dict[str, Any]] = []
    line_rows: list[dict[str, Any]] = []
    for el in client.get_po_elements("retailer_id", "eq", retailer_id):
        po, lines = po_rows_from_element(el)
        if _in_range(po["po_created"], since, until):
            po_rows.append(po)
            line_rows.extend(lines)
    po_rows.sort(key=lambda r: (r["po_created"] or "", r["po_num"] or ""))
    line_rows.sort(key=lambda r: (r["po_created"] or "", r["po_num"] or "", _int(r["line_num"])))

    ship_rows = [
        shipment_row(s["_raw"])
        for s in client.get_shipments("retailer_id", "eq", retailer_id)
    ]
    if since or until:
        ship_rows = [r for r in ship_rows if r["ship_date"] and _in_range(r["ship_date"], since, until)]
    ship_rows.sort(key=lambda r: (r["ship_date"] or "9999", r["ship_info_id"]))

    out_dir = Path(args.out).expanduser() if args.out else _default_out_dir(since, until)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "target_pos.csv", PO_COLUMNS, po_rows)
    _write_csv(out_dir / "target_po_lines.csv", LINE_COLUMNS, line_rows)
    _write_csv(out_dir / "target_shipments.csv", SHIPMENT_COLUMNS, ship_rows)

    no_bol = sum(1 for r in ship_rows if not r["bol_number"])
    # A PO that shipped but has no lines in Spring would read as $0 ordered --
    # flag it so nobody totals that column without knowing.
    shipped_no_lines = [
        r["po_num"] for r in po_rows if r["line_count"] == 0 and r["po_last_asn_date"]
    ]
    span = f"{since or 'start'} → {until or 'today'}"
    print(f"Range: {span}")
    print(f"  {len(po_rows)} POs, {len(line_rows)} PO lines")
    print(f"  {len(ship_rows)} shipments ({no_bol} without a VICS BOL number -- see tracking_or_pro)")
    if shipped_no_lines:
        print(
            "  WARNING: shipped but no line items in Spring (value shows 0.00): "
            + ", ".join(shipped_no_lines)
        )
    print(f"Written to {out_dir}/")
    return 0


def po_rows_from_element(po: ElementTree.Element) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    attrs = po.find("po_additional/attributes")
    ship_to = po.find("ship_to_location")
    po_num = _t(po, "po_num")
    po_created = _t(po, "po_created")

    lines: list[dict[str, Any]] = []
    for item in po.findall("po_items/po_item"):
        if len(item) == 0:
            continue  # empty placeholder Spring returns when lines haven't synced
        qty = _float(_t(item, "po_item_qty_ordered"))
        price = _float(_t(item, "po_item_unit_price"))
        item_attrs = item.find("po_item_additional/attributes")
        lines.append({
            "po_num": po_num,
            "po_created": po_created,
            "line_num": _t(item, "po_item_line_num"),
            "vendor_sku": _t(item, "product/product_vendor_item_num"),
            "target_dpci": _t(item, "po_item_buyer_item_num"),
            "gtin": _t(item, "product/product_gtin"),
            "description": _t(item_attrs, "product/product_additional/attributes/description")
                or _t(item, "product_group/product_group_description"),
            "color": _t(item, "product/product_additional/attributes/color"),
            "qty_ordered": _t(item, "po_item_qty_ordered"),
            "qty_confirmed": _t(item, "po_item_qty_confirmed"),
            "uom": _t(item, "po_item_uom"),
            "unit_cost": _t(item, "po_item_unit_price"),
            "line_value": f"{qty * price:.2f}",
            "retail_price": _t(item_attrs, "retail_price"),
            "pack": _t(item_attrs, "packing/pack"),
            "line_status": _t(item, "po_item_status"),
        })

    header = {
        "po_num": po_num,
        "po_original_num": _t(po, "po_original_num"),
        "po_type": _t(po, "po_type"),
        "po_rel_num": _t(po, "po_rel_num"),
        "po_id": _t(po, "po_id"),
        "po_created": po_created,
        "po_updated": _t(po, "po_updated"),
        "edi_po_created": _t(attrs, "edi_po_created"),
        "updated_by_860": "yes" if _t(attrs, "updated_by_860_flag") == "1" else "",
        "ship_not_before_date": _t(attrs, "ship_not_before_date") or _t(po, "po_ship_open_date"),
        # ship_no_later_date can repeat (one per date qualifier); first is enough.
        "ship_no_later_date": _t(attrs, "ship_no_later_date") or _t(po, "po_ship_close_date"),
        "ship_to_dc_code": _t(ship_to, "tp_location_code"),
        "ship_to_dc_name": _t(ship_to, "tp_location_name"),
        "ship_to_city": _t(ship_to, "tp_location_city"),
        "ship_to_state": _t(ship_to, "tp_location_state_province"),
        "department": _t(attrs, "department"),
        "vendor_number": _t(attrs, "vendor/vendor_number"),
        "line_count": len(lines),
        "total_units_ordered": _num(sum(_float(l["qty_ordered"]) for l in lines)),
        "total_value_ordered": f"{sum(float(l['line_value']) for l in lines):.2f}",
        "payment_terms_net_days": _t(attrs, "payment_terms/payment_term/payment_net_days"),
        "payment_terms_basis": _t(attrs, "payment_terms/payment_term/payment_days_basis_description"),
        "fob_location": _t(attrs, "fob_location"),
        "shipping_pay_method": _t(attrs, "shipping_pay_method"),
        "po_acknowledge_status": _t(po, "po_acknowledge_status"),
        "po_ship_status": _t(po, "po_ship_status"),
        "po_invoice_status": _t(po, "po_invoice_status"),
        "po_last_asn_date": _t(po, "po_last_asn_date"),
        "po_last_invoice_date": _t(po, "po_last_invoice_date"),
        "edi_interchange_control_num": _t(attrs, "control_numbers/interchange_control_num"),
        "edi_transaction_control_num": _t(attrs, "control_numbers/transaction_control_num"),
    }
    return header, lines


def shipment_row(raw: dict[str, Any]) -> dict[str, Any]:
    info = raw.get("ship_info", {}) or {}
    attrs = (info.get("ship_info_additional") or {}).get("attributes") or {}
    weight = attrs.get("weight") or {}
    ship_to = info.get("ship_to_location") or {}
    pos = raw.get("po") or []
    if isinstance(pos, dict):
        pos = [pos]
    master_bol = (attrs.get("master_bol") or "").strip()
    tracking = (info.get("ship_info_tracking") or "").strip()
    bol = master_bol or (tracking if _VICS_BOL.match(tracking) else "")
    return {
        "ship_info_id": info.get("ship_info_id"),
        "po_nums": "; ".join(p["po_num"] for p in pos if p.get("po_num")),
        "ship_date": (info.get("ship_info_ship_date") or "")[:10],
        "asn_status": "sent" if info.get("ship_info_status") == 1 else "not sent",
        "carrier": info.get("ship_info_carrier_code"),
        "carrier_scac": attrs.get("carrier_scac_code"),
        "bol_number": bol,
        "master_bol": master_bol,
        "tracking_or_pro": tracking,
        "ship_to_dc_code": ship_to.get("tp_location_code"),
        "ship_to_dc_name": " ".join((ship_to.get("tp_location_name") or "").split()),
        "cartons": info.get("total_cartons"),
        "units": info.get("total_po_item_pack_items"),
        "weight": weight.get("value"),
        "weight_uom": weight.get("unit_of_measure"),
        "asn_created": info.get("ship_info_created"),
        "asn_sent_to_target": attrs.get("latest_transmission_send_date"),
    }


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--month", help="YYYY-MM: export one calendar month")
    p.add_argument("--since", help="YYYY-MM-DD (inclusive)")
    p.add_argument("--until", help="YYYY-MM-DD (inclusive)")
    p.add_argument("--retailer-id", help="override SPRING_RETAILER_ID (Target is 135)")
    p.add_argument("--out", help="output folder (default: exports/<range>/)")
    args = p.parse_args()
    if args.month and (args.since or args.until):
        p.error("--month can't be combined with --since/--until")
    return args


def _date_range(args: argparse.Namespace) -> tuple[str | None, str | None]:
    if args.month:
        try:
            y, m = (int(x) for x in args.month.split("-"))
            last = calendar.monthrange(y, m)[1]
        except ValueError:
            sys.exit(f"--month must be YYYY-MM, got {args.month!r}")
        return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{last:02d}"
    for v in (args.since, args.until):
        if v:
            try:
                date.fromisoformat(v)
            except ValueError:
                sys.exit(f"Dates must be YYYY-MM-DD, got {v!r}")
    return args.since, args.until


def _in_range(timestamp: str | None, since: str | None, until: str | None) -> bool:
    d = (timestamp or "")[:10]
    if not d:
        return not (since or until)
    return (not since or d >= since) and (not until or d <= until)


def _default_out_dir(since: str | None, until: str | None) -> Path:
    if since and until and since[:7] == until[:7] and since.endswith("-01"):
        name = since[:7]
    elif since or until:
        name = f"{since or 'start'}_to_{until or date.today().isoformat()}"
    else:
        name = f"full-history_{date.today().isoformat()}"
    return Path(__file__).parent / "exports" / name


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def _t(el: ElementTree.Element | None, path: str) -> str | None:
    if el is None:
        return None
    v = " ".join((el.findtext(path) or "").split())  # Spring pads some names
    return v or None


def _float(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _num(x: float) -> str:
    return str(int(x)) if x == int(x) else str(x)


if __name__ == "__main__":
    sys.exit(main())
