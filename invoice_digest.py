"""Daily "ready to invoice" digest, run inside the Slack listener.

At 9:00 America/Los_Angeles on weekdays, finds Target POs whose ASN has been
sent but that Spring doesn't show as invoiced (workflow.find_pending_invoices)
and posts one message listing them to SLACK_WEBHOOK_URL. Posts nothing when
there's nothing to invoice.

Keeps no state: a PO stays in the digest every weekday until it's invoiced in
Spring, then drops out by itself. That also means a restart loses nothing --
the trade-off is that if the process restarts after 9:00, that day's digest
is skipped (run `python main.py --pending-invoices` to post it by hand).

It only proposes. Invoicing still goes through /po-invoice, which needs the
Camelot shipment ID: no Camelot call returns Target shipments by PO or date
(see camelot_client.py), so the digest can't fill it in.
"""

import logging
import threading
import time
from datetime import datetime, timedelta
from datetime import time as dt_time
from zoneinfo import ZoneInfo

import workflow
from slack_notify import format_pending_invoices, post_text

TZ = ZoneInfo("America/Los_Angeles")
RUN_AT = dt_time(9, 0)
# Wake at least this often while waiting, so a suspended or skewed clock can't
# make one long sleep overshoot the target by hours.
_MAX_SLEEP_SECONDS = 300

log = logging.getLogger(__name__)


def next_run(now: datetime) -> datetime:
    """The next weekday 9:00 Pacific strictly after `now` (timezone-aware)."""
    local = now.astimezone(TZ)
    candidate = local.replace(
        hour=RUN_AT.hour, minute=RUN_AT.minute, second=0, microsecond=0
    )
    if candidate <= local:
        candidate += timedelta(days=1)
    while candidate.weekday() >= 5:  # Sat, Sun
        candidate += timedelta(days=1)
    # Adding days to a ZoneInfo datetime keeps the wall-clock time, so this is
    # 9:00 local on either side of a DST change.
    return candidate


def run_once(clients: workflow.Clients, retailer_id: str, webhook_url: str) -> int:
    """Check Spring and post the digest if anything is pending. Returns the count."""
    pending = workflow.find_pending_invoices(clients, retailer_id)
    if pending:
        post_text(format_pending_invoices(pending), webhook_url)
    return len(pending)


def start(clients: workflow.Clients, retailer_id: str, webhook_url: str) -> None:
    """Run the digest on a daemon thread for the life of the process."""

    def loop() -> None:
        while True:
            target = next_run(datetime.now(TZ))
            log.info("Next pending-invoice digest at %s", target.isoformat())
            while (remaining := (target - datetime.now(TZ)).total_seconds()) > 0:
                time.sleep(min(remaining, _MAX_SLEEP_SECONDS))
            try:
                count = run_once(clients, retailer_id, webhook_url)
                log.info("Pending-invoice digest: %d PO(s) ready to invoice", count)
            except Exception:
                # Never let one bad run (Spring down, webhook error) kill the
                # thread -- tomorrow's run should still happen.
                log.exception("Pending-invoice digest failed")

    threading.Thread(target=loop, name="invoice-digest", daemon=True).start()
