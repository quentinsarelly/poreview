import json
from xml.etree import ElementTree

import pytest

import spring_client
from helpers import make_po

PO_XML = """
<po>
  <po_id>555</po_id>
  <po_num>10000000001-3840</po_num>
  <po_acknowledge_status>1</po_acknowledge_status>
  <po_last_asn_date>2026-12-16 12:38:57</po_last_asn_date>
  <po_ship_status>1</po_ship_status>
  <po_invoice_status>0</po_invoice_status>
  <retailer_id>135</retailer_id>
  <retailer><tp_name>Target Stores</tp_name></retailer>
  <po_items>
    <po_item>
      <po_item_id>1000</po_item_id>
      <po_item_qty_ordered>10</po_item_qty_ordered>
      <po_item_unit_price>5.00</po_item_unit_price>
      <po_item_buyer_item_num>342000001</po_item_buyer_item_num>
      <product><product_vendor_item_num>SKU-A</product_vendor_item_num></product>
    </po_item>
    <po_item/>
  </po_items>
</po>
"""


def test_parse_po_element_reads_fields_and_skips_empty_placeholder_items():
    po = spring_client._parse_po_element(ElementTree.fromstring(PO_XML))
    assert po["po_num"] == "10000000001-3840"
    assert po["po_last_asn_date"] == "2026-12-16 12:38:57"
    assert po["po_ship_status"] == "1"
    assert po["po_invoice_status"] == "0"
    assert po["retailer"]["retailer_name"] == "Target Stores"
    items = spring_client.get_line_items(po)
    assert len(items) == 1
    assert items[0]["product"]["product_vendor_item_num"] == "SKU-A"


def test_get_line_items_normalizes_single_dict():
    po = {"po_items": {"po_item": {"po_item_id": "1"}}}
    assert spring_client.get_line_items(po) == [{"po_item_id": "1"}]
    assert spring_client.get_line_items({}) == []


def test_parse_shipments_json_single_object_and_po_link():
    payload = {
        "shipments": {
            "shipment": {
                "ship_info": {
                    "ship_info_id": 4777289,
                    "ship_info_carrier_code": "National Retail Transportation",
                    "ship_info_tracking": "08500586710000239",
                    "ship_info_ship_date": "2026-12-16 00:00:00",
                    "ship_info_additional": {
                        "attributes": {
                            "carrier_scac_code": "NRCL",
                            "master_bol": "",
                            "weight": {"value": 149, "unit_of_measure": "LB"},
                        }
                    },
                },
                "po": {"po_num": "10000000001-3842"},
            }
        }
    }
    [ship] = spring_client._parse_shipments_json(json.dumps(payload))
    assert ship["ship_info_id"] == 4777289
    assert ship["po_nums"] == ["10000000001-3842"]
    assert ship["carrier_scac"] == "NRCL"
    assert ship["weight"] == 149


def _invoice_items(xml: ElementTree.Element) -> dict[str, tuple[str, str]]:
    return {
        el.findtext("po_item_id"): (
            el.findtext("invoice_po_item_qty"),
            el.findtext("invoice_po_item_price"),
        )
        for el in xml.iter("invoice_po_item")
    }


def test_build_invoice_xml_full_po():
    xml = spring_client.build_invoice_request_xml(make_po(), "TAR26121640", "33145", "2026-12-16")
    invoice = xml.find("invoice")
    assert invoice.findtext("invoice_num") == "TAR26121640"
    assert invoice.findtext("invoice_amount") == "60.00"  # 10*5 + 4*2.5
    assert invoice.findtext("vendor/tp_id") == "33145"
    assert invoice.findtext("retailer/tp_id") == "135"
    assert invoice.findtext("invoice_additional/attributes/invoice_date") == "2026-12-16"
    assert invoice.findtext("invoice_po/po_id") == "555"
    assert _invoice_items(xml) == {"1000": ("10", "5.0"), "1001": ("4", "2.5")}
    assert invoice.find("invoice_ship_infos") is None


def test_build_invoice_xml_partial_with_shipment_link():
    shipment = {
        "ship_info_id": 4777289,
        "ship_date": "2026-12-16 00:00:00",
        "carrier_name": "NRT",
        "tracking_number": "08500586710000239",
        "weight": 149,
    }
    xml = spring_client.build_invoice_request_xml(
        make_po(), "TAR26121640", "33145", "2026-12-16",
        qty_overrides={"SKU-A": 6.0}, shipment_data=shipment,
    )
    invoice = xml.find("invoice")
    assert invoice.findtext("invoice_amount") == "30.00"
    assert _invoice_items(xml) == {"1000": ("6", "5.0")}  # SKU-B dropped, qty as integer
    attrs = invoice.find("invoice_additional/attributes")
    assert attrs.findtext("ship_info_ship_date") == "2026-12-16"
    assert attrs.findtext("weight/unit_of_measure") == "LB"
    assert invoice.findtext("invoice_ship_infos/invoice_ship_info/ship_info_id") == "4777289"


def test_build_invoice_xml_refuses_lines_without_po_item_id():
    po = make_po()
    po["po_items"]["po_item"][0]["po_item_id"] = None
    with pytest.raises(ValueError, match="po_item_id"):
        spring_client.build_invoice_request_xml(po, "TAR1", "33145", None)


def test_build_invoice_xml_refuses_empty_po_and_unmatched_overrides():
    with pytest.raises(ValueError):
        spring_client.build_invoice_request_xml(make_po(lines=[]), "TAR1", "33145", None)
    with pytest.raises(ValueError):
        spring_client.build_invoice_request_xml(
            make_po(), "TAR1", "33145", None, qty_overrides={"NOPE": 1}
        )


def test_parse_invoice_send_response_json_and_xml():
    ok_json = json.dumps({"invoices": {"invoice": {"invoice_id": 9, "invoice_num": "TAR1",
                                                   "invoice_amount": 60, "invoice_status": 1}}})
    assert spring_client._parse_invoice_send_response(ok_json)["invoice_id"] == "9"

    ok_xml = "<response><invoice><invoice_id>9</invoice_id><invoice_num>TAR1</invoice_num></invoice></response>"
    assert spring_client._parse_invoice_send_response(ok_xml)["invoice_num"] == "TAR1"


@pytest.mark.parametrize(
    "body",
    [
        json.dumps({"errors": ["bad po_item_id"]}),
        json.dumps({"invoices": {"invoice": []}}),
        "<response><errors>bad po_item_id</errors></response>",
        "<response/>",
        "not xml at all",
    ],
)
def test_parse_invoice_send_response_raises_on_errors(body):
    with pytest.raises(RuntimeError):
        spring_client._parse_invoice_send_response(body)


def test_next_page_url():
    assert spring_client._next_page_url({}) is None
    assert spring_client._next_page_url({"X-Pagination": "not json"}) is None
    assert spring_client._next_page_url({"X-Pagination": '{"next_page": "u2"}'}) == "u2"
