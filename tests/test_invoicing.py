from datetime import date

import pytest

import invoicing


def test_derive_invoice_num_matches_manually_raised_invoices():
    # The three invoices raised by hand on 2026-08-21 (see invoicing.py).
    shipped = date(2026, 8, 18)
    assert invoicing.derive_invoice_num("10001993952-3840", shipped) == "TAR26081840"
    assert invoicing.derive_invoice_num("10001993952-3841", shipped) == "TAR26081841"
    assert invoicing.derive_invoice_num("10001993952-3842", shipped) == "TAR26081842"


def test_derive_invoice_num_rejects_po_without_dc_suffix():
    with pytest.raises(invoicing.DerivationError):
        invoicing.derive_invoice_num("ABC-X", date(2026, 8, 18))


def test_collision_candidates_skip_a_and_stay_alphanumeric():
    candidates = invoicing.invoice_num_candidates("TAR26082740")
    assert candidates[0] == "TAR26082740"
    assert candidates[1] == "TAR26082740B"
    assert candidates[-1] == "TAR26082740Z"
    assert len(candidates) == 26
    assert all(c.isalnum() for c in candidates)


@pytest.mark.parametrize("raw", ["08/18/26", "08/18/2026", "2026-08-18", " 08/18/26 "])
def test_parse_camelot_ship_date_formats(raw):
    assert invoicing.parse_camelot_ship_date(raw) == date(2026, 8, 18)


@pytest.mark.parametrize("raw", [None, "", "18.08.2026", "Aug 18"])
def test_parse_camelot_ship_date_rejects_missing_or_unknown(raw):
    with pytest.raises(invoicing.DerivationError):
        invoicing.parse_camelot_ship_date(raw)


def test_spring_asn_date_is_lenient():
    assert invoicing.parse_spring_asn_date("2026-08-18 18:13:25") == date(2026, 8, 18)
    assert invoicing.parse_spring_asn_date(None) is None
    assert invoicing.parse_spring_asn_date("garbage") is None


def test_ship_date_check_agrees_when_same_day_or_no_asn():
    assert invoicing.check_ship_date("08/18/26", "2026-08-18 23:59:00").agrees
    assert invoicing.check_ship_date("08/18/26", None).agrees


def test_ship_date_check_flags_disagreement():
    check = invoicing.check_ship_date("08/18/26", "2026-08-19 00:05:00")
    assert not check.agrees
    assert "2026-08-18" in check.disagreement
    assert "2026-08-19" in check.disagreement
