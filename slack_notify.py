import json
import time

import requests

from compare import LineStatus, POResult, POStatus
from compare_shipment import ShipmentLineStatus, ShipmentResult, ShipmentStatus

# action_id of the /po-invoice confirmation button, shared with slack_listener.
INVOICE_CONFIRM_ACTION = "po_invoice_confirm"
PARTIAL_INVOICE_CONFIRM_ACTION = "po_partial_invoice_confirm"
SPRING_INVOICE_CONFIRM_ACTION = "po_spring_invoice_confirm"
DATE_OVERRIDE_ASN_ACTION = "po_date_override_asn"
DATE_OVERRIDE_CAMELOT_ACTION = "po_date_override_camelot"

_MAX_ATTEMPTS = 3
_RETRY_BACKOFF_SECONDS = 2

_STATUS_EMOJI = {
    LineStatus.OK: ":white_check_mark:",
    LineStatus.PRICE_MISMATCH: ":warning:",
    LineStatus.SKU_NOT_FOUND: ":question:",
}

_SHIPMENT_STATUS_EMOJI = {
    ShipmentStatus.ALL_MATCH: ":white_check_mark:",
    ShipmentStatus.NEEDS_REVIEW: ":rotating_light:",
    ShipmentStatus.NOT_YET_SHIPPED: ":hourglass_flowing_sand:",
    ShipmentStatus.AWAITING_CONFIRMATION: ":package:",
}

_SHIPMENT_LINE_EMOJI = {
    ShipmentLineStatus.OK: ":white_check_mark:",
    ShipmentLineStatus.QTY_MISMATCH: ":warning:",
    ShipmentLineStatus.NOT_SHIPPED: ":x:",
    ShipmentLineStatus.UNEXPECTED_ITEM: ":question:",
}


def format_summary(result: POResult) -> str:
    header_emoji = ":white_check_mark:" if result.status == POStatus.ALL_MATCH else ":rotating_light:"
    lines = [
        f"{header_emoji} *PO {result.po_num}* ({result.retailer_name}) — {result.status.value}",
    ]
    if result.status == POStatus.NO_LINE_ITEMS:
        lines.append(
            "_No line item data synced from Spring Systems yet — nothing to compare. "
            "Re-run once the PO has line items._"
        )
        return "\n".join(lines)
    for line in result.lines:
        emoji = _STATUS_EMOJI[line.status]
        if line.status == LineStatus.SKU_NOT_FOUND:
            lines.append(
                f"{emoji} SKU `{line.sku or '(blank)'}` (retailer item# `{line.retailer_item_num}`) "
                f"— not found in price list (PO price: {line.price_ordered:.2f}, qty {line.qty_ordered})"
            )
        elif line.status == LineStatus.PRICE_MISMATCH:
            lines.append(
                f"{emoji} SKU `{line.sku}` — PO price {line.price_ordered:.2f} "
                f"vs expected {line.price_expected:.2f} (delta {line.delta:+.2f}), "
                f"qty {line.qty_ordered}"
            )
        else:
            lines.append(
                f"{emoji} SKU `{line.sku}` — {line.price_ordered:.2f}, qty {line.qty_ordered}"
            )
    return "\n".join(lines)


def format_shipment_summary(result: ShipmentResult) -> str:
    header_emoji = _SHIPMENT_STATUS_EMOJI[result.status]
    lines = [f"{header_emoji} *PO {result.po_num}* shipment check — {result.status.value}"]

    if result.status == ShipmentStatus.NOT_YET_SHIPPED:
        lines.append("_No Camelot shipment found for that shipment ID._")
        return "\n".join(lines)

    if result.status == ShipmentStatus.AWAITING_CONFIRMATION:
        lines.append(
            f"Shipment `{result.shipment_id}` exists in Camelot (status "
            f"`{result.order_status}`) but has no line-level quantities yet — "
            "the warehouse hasn't run ship-confirm. Nothing to compare until "
            "that's done. :point_right: ping the warehouse to confirm this "
            "shipment in Camelot."
        )
        return "\n".join(lines)

    lines.append(
        f"Shipment `{result.shipment_id}` — status `{result.order_status}`, "
        f"shipped {result.ship_date or '(no ship date)'}"
    )
    for line in result.lines:
        emoji = _SHIPMENT_LINE_EMOJI[line.status]
        if line.status == ShipmentLineStatus.NOT_SHIPPED:
            lines.append(
                f"{emoji} SKU `{line.sku}` — ordered {line.qty_ordered:g}, "
                f"not found in the shipment"
            )
        elif line.status == ShipmentLineStatus.UNEXPECTED_ITEM:
            lines.append(
                f"{emoji} SKU `{line.sku}` — shipped {line.qty_shipped:g}, not on the PO"
            )
        elif line.status == ShipmentLineStatus.QTY_MISMATCH:
            lines.append(
                f"{emoji} SKU `{line.sku}` — ordered {line.qty_ordered:g}, "
                f"shipped {line.qty_shipped:g} (delta {line.delta:+g})"
            )
        else:
            lines.append(f"{emoji} SKU `{line.sku}` — qty {line.qty_shipped:g}")
    return "\n".join(lines)


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text}}


def format_invoice_preparation(prep) -> tuple[str, list[dict]]:
    """Renders a workflow.InvoicePreparation as (fallback_text, blocks).

    The confirm button is only attached when nothing is blocking. Its value
    carries the derived number and date, but the handler re-derives them from
    scratch rather than trusting the payload -- see slack_listener.
    """
    ready = prep.ready
    header = (
        f":white_check_mark: *PO {prep.po_num}* passed all checks — ready to invoice"
        if ready
        else f":rotating_light: *PO {prep.po_num}* is not ready to invoice"
    )
    blocks = [
        _section(header),
        _section(format_summary(prep.pricing)),
        _section(format_shipment_summary(prep.shipment)),
    ]

    if prep.invoice_num and prep.ship_date:
        detail = [
            f"*Invoice number* `{prep.invoice_num}`  _(derived)_",
            f"*Invoice date* `{prep.invoice_date}`  _(Camelot ship date)_",
            f"*Total* {prep.total:,.2f}",
        ]
        skipped = prep.number_resolution.skipped if prep.number_resolution else []
        if skipped:
            detail.append(
                ":information_source: _"
                + "; ".join(skipped)
                + f" — using `{prep.invoice_num}` instead. Another PO shipped to the "
                "same DC on the same day._"
            )
        check = prep.ship_date_check
        if check and check.spring_asn_date:
            detail.append(
                f"_Ship date cross-checked against Spring's ASN "
                f"({check.spring_asn_raw}) — agrees._"
            )
        else:
            detail.append(
                "_Spring has no ASN date to cross-check against; using Camelot's "
                "ship date alone._"
            )
        blocks.append(_section("\n".join(detail)))

    if prep.blockers:
        blocks.append(
            _section(
                "*Blocking:*\n" + "\n".join(f"• {b}" for b in prep.blockers)
            )
        )

    # Date override buttons: shown when Camelot and Spring dates disagree.
    # Allows user to choose which date to use for the invoice.
    if prep.date_override_available and prep.ship_date_check and prep.invoice_num:
        camelot_date = prep.ship_date_check.ship_date.strftime("%Y-%m-%d")
        spring_date = prep.ship_date_check.spring_asn_date.strftime("%Y-%m-%d")
        spring_invoice_num = prep.invoice_num  # pre-derived using Spring date
        from invoicing import derive_invoice_num
        camelot_invoice_num = derive_invoice_num(prep.po_num, prep.ship_date_check.ship_date)
        blocks.append(
            _section(
                f":calendar: *Select invoice date:*\n"
                f"• *ASN date (recommended):* {spring_date} → invoice `{spring_invoice_num}`\n"
                f"• *Camelot date:* {camelot_date} → invoice `{camelot_invoice_num}`"
            )
        )
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "action_id": DATE_OVERRIDE_ASN_ACTION,
                        "style": "primary",
                        "text": {"type": "plain_text", "text": f"Use ASN date ({spring_date})"},
                        "value": json.dumps(
                            {
                                "po_num": prep.po_num,
                                "shipment_id": prep.shipment_id,
                                "invoice_num": spring_invoice_num,
                                "invoice_date": spring_date,
                                "date_source": "spring_asn",
                            }
                        ),
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Use ASN date?"},
                            "text": {
                                "type": "mrkdwn",
                                "text": (
                                    f"Creates invoice *{spring_invoice_num}* dated `{spring_date}` "
                                    f"for *{prep.po_num}* using the Spring ASN date."
                                ),
                            },
                            "confirm": {"type": "plain_text", "text": "Create"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    },
                    {
                        "type": "button",
                        "action_id": DATE_OVERRIDE_CAMELOT_ACTION,
                        "text": {"type": "plain_text", "text": f"Use Camelot date ({camelot_date})"},
                        "value": json.dumps(
                            {
                                "po_num": prep.po_num,
                                "shipment_id": prep.shipment_id,
                                "invoice_num": camelot_invoice_num,
                                "invoice_date": camelot_date,
                                "date_source": "camelot",
                            }
                        ),
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Use Camelot date?"},
                            "text": {
                                "type": "mrkdwn",
                                "text": (
                                    f"Creates invoice *{camelot_invoice_num}* dated `{camelot_date}` "
                                    f"for *{prep.po_num}* using the Camelot ship date."
                                ),
                            },
                            "confirm": {"type": "plain_text", "text": "Create"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    },
                ],
            }
        )

    # Partial invoice button: shown when pricing passes but shipment has
    # missing items. Allows invoicing only the items that were shipped.
    if prep.partial_shipment_allowed and prep.invoice_num and prep.partial_total is not None:
        shipped_items = prep.shipment.shipped_items
        shipped_count = len(shipped_items)
        total_lines = len(prep.shipment.lines)
        not_shipped_skus = [
            line.sku for line in prep.shipment.lines
            if line.status == ShipmentLineStatus.NOT_SHIPPED
        ]
        blocks.append(
            _section(
                f":package: *Partial invoice available* — {shipped_count}/{total_lines} line items shipped\n"
                f"*Partial total* {prep.partial_total:,.2f}"
            )
        )
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "action_id": PARTIAL_INVOICE_CONFIRM_ACTION,
                        "style": "primary",
                        "text": {"type": "plain_text", "text": "Invoice shipped items only"},
                        "value": json.dumps(
                            {
                                "po_num": prep.po_num,
                                "shipment_id": prep.shipment_id,
                                "invoice_num": prep.invoice_num,
                                "invoice_date": prep.invoice_date,
                                "partial_total": prep.partial_total,
                            }
                        ),
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Invoice shipped items only?"},
                            "text": {
                                "type": "mrkdwn",
                                "text": (
                                    f"Creates a *partial* invoice for *{prep.po_num}* "
                                    f"as `{prep.invoice_num}` dated `{prep.invoice_date}` "
                                    f"for *{prep.partial_total:,.2f}*.\n\n"
                                    f"*Skipped (not shipped):* {', '.join(not_shipped_skus) or 'none'}\n\n"
                                    "The Spring step may transmit an EDI 810 to Target "
                                    "and cannot be undone."
                                ),
                            },
                            "confirm": {"type": "plain_text", "text": "Create partial"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    }
                ],
            }
        )

    # invoice_num is always set when nothing blocks, but attaching a confirm
    # button with a null number would be worse than showing none at all.
    if ready and prep.invoice_num:
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "action_id": INVOICE_CONFIRM_ACTION,
                        "style": "primary",
                        "text": {"type": "plain_text", "text": "Create invoices"},
                        "value": json.dumps(
                            {
                                "po_num": prep.po_num,
                                "shipment_id": prep.shipment_id,
                                "invoice_num": prep.invoice_num,
                                "invoice_date": prep.invoice_date,
                            }
                        ),
                        "confirm": {
                            "title": {"type": "plain_text", "text": "Create invoices?"},
                            "text": {
                                "type": "mrkdwn",
                                "text": (
                                    f"Creates a draft invoice in Odoo for *{prep.po_num}* "
                                    f"as `{prep.invoice_num}` dated `{prep.invoice_date}`, "
                                    "and submits it to Spring if that leg is enabled. "
                                    "The Spring step may transmit an EDI 810 to Target "
                                    "and cannot be undone."
                                ),
                            },
                            "confirm": {"type": "plain_text", "text": "Create"},
                            "deny": {"type": "plain_text", "text": "Cancel"},
                        },
                    }
                ],
            }
        )

    fallback = f"PO {prep.po_num} — {'ready to invoice' if ready else 'not ready to invoice'}"
    return fallback, blocks


def format_invoicing_outcome(outcome) -> str:
    """Renders a workflow.InvoicingOutcome."""
    lines = [
        f":white_check_mark: *{outcome.invoice_num}* dated `{outcome.invoice_date}`",
        f":page_facing_up: Odoo DRAFT invoice created (account.move `{outcome.odoo_move_id}`) "
        "— not posted, review and post it in Odoo.",
    ]
    if outcome.spring_skipped:
        lines.append(f":pause_button: Spring skipped — {outcome.spring_skipped}")
    elif outcome.spring_error:
        lines.append(
            f":rotating_light: Spring invoice FAILED — {outcome.spring_error}\n"
            "The Odoo draft above was still created; the Spring invoice was not."
        )
    elif outcome.spring_result:
        result = outcome.spring_result
        lines.append(
            f":outbox_tray: Spring invoice created — id `{result.get('invoice_id')}`, "
            f"status `{result.get('invoice_status')}`, amount {result.get('invoice_amount')}"
        )
    return "\n".join(lines)


def format_pending_invoices(pending) -> str:
    """The daily digest: workflow.PendingInvoice list -> Slack text. Only called
    when there's at least one; an empty day posts nothing."""
    noun = "PO is" if len(pending) == 1 else "POs are"
    lines = [f":receipt: *{len(pending)} Target {noun} ready to invoice* (ASN sent, not invoiced in Spring)"]
    for p in pending:
        asn = (p.asn_date or "")[:10] or "unknown"
        lines.append(f"• `{p.po_num}` — ASN {asn} — ${p.order_value:,.2f}")
    lines.append(
        "Get the Camelot shipment ID, then use `/po-invoice PO_NUMBER SHIPMENT_ID`."
    )
    return "\n".join(lines)


def post_text(text: str, webhook_url: str) -> None:
    last_error: Exception | None = None
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            response = requests.post(webhook_url, json={"text": text}, timeout=15)
            response.raise_for_status()
            return
        except requests.exceptions.RequestException as e:
            last_error = e
            if attempt < _MAX_ATTEMPTS:
                time.sleep(_RETRY_BACKOFF_SECONDS * attempt)
    raise last_error


def post_summary(result: POResult, webhook_url: str) -> None:
    post_text(format_summary(result), webhook_url)


def post_shipment_summary(result: ShipmentResult, webhook_url: str) -> None:
    post_text(format_shipment_summary(result), webhook_url)
