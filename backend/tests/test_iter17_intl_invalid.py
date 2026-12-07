"""Iteration 17: explicit +/00 numbers that are invalid are NOT re-coded into the default country;
valid numbers keep their own country code (contacts create, bulk import, campaign send)."""
import re
import sys
import uuid
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

sys.path.insert(0, "/app/backend")
from utils.helpers import normalize_phone_number  # noqa: E402

BASE_URL = dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
TAG = uuid.uuid4().hex[:6]


@pytest.fixture(scope="module")
def client():
    content = Path("/app/memory/test_credentials.md").read_text()
    m = re.search(r"QA Test User.*?Email:\s*(\S+).*?Password:\s*(\S+)", content, re.S)
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": m.group(1), "password": m.group(2)}, timeout=30)
    assert r.status_code == 200, r.text
    s.headers.update({"Authorization": f"Bearer {r.json().get('token') or r.json().get('access_token')}"})
    return s


@pytest.fixture(scope="module")
def state(client):
    st = {"contacts": [], "groups": [], "campaigns": []}
    yield st
    for cid in set(st["contacts"]):
        client.delete(f"{API}/contacts/{cid}", timeout=30)
    for gid in st["groups"]:
        client.delete(f"{API}/contacts/groups/{gid}", timeout=30)
    for cid in st["campaigns"]:
        client.post(f"{API}/campaigns/{cid}/cancel", timeout=30)
        client.delete(f"{API}/campaigns/{cid}", timeout=30)


def _find(client, phone):
    r = client.get(f"{API}/contacts", params={"search": phone, "limit": 50}, timeout=30)
    return [c for c in r.json()["contacts"] if c["phone"] == phone]


# Unit: helper
@pytest.mark.parametrize("raw,cc,exp", [
    ("+9715021305", "+91", "+9715021305"),
    ("009715021305", "+91", "+9715021305"),
    ("+971502130500", "+91", "+971502130500"),
    ("971502130500", "+91", "+971502130500"),
    ("9876543210", "+91", "+919876543210"),
    ("+447911123456", "+91", "+447911123456"),
    ("+14155550123", "+91", "+14155550123"),
])
def test_helper(raw, cc, exp):
    assert normalize_phone_number(raw, cc) == exp


def test_create_invalid_plus_400(client, state):
    r = client.post(f"{API}/contacts", json={"name": f"TEST_bad_{TAG}", "phone": "+9715021305"}, timeout=30)
    if r.status_code == 200:
        state["contacts"].append(r.json()["contact"]["id"])
    assert r.status_code == 400, r.text
    assert _find(client, "+919715021305") == []


def test_bulk_import_mixed(client, state):
    # these 3 valid numbers may already exist for qatest; record pre-existing so we don't delete them
    valid = {"+971502130500": "+971502130500", "971502130500": None, "9876543210": "+919876543210"}
    pre = {p for p in ("+971502130500", "+919876543210") if _find(client, p)}
    r = client.post(f"{API}/contacts/groups", json={"name": f"TEST_i17_{TAG}"}, timeout=30)
    gid = r.json()["group"]["id"]
    state["groups"].append(gid)
    rows = [{"name": f"TEST_{i}", "phone": p} for i, p in
            enumerate(["+9715021305", "009715021305", "+971502130500", "971502130500", "9876543210"])]
    r = client.post(f"{API}/contacts/bulk-import",
                    json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [gid]}, timeout=60)
    assert r.status_code == 200, r.text
    d = r.json()
    print(d)
    for p in ("+971502130500", "+919876543210"):
        if p not in pre:
            for c in _find(client, p):
                state["contacts"].append(c["id"])
    assert d["invalid"] == 2, d
    assert _find(client, "+919715021305") == []
    assert _find(client, "+9715021305") == []
    phones = {x["phone"] for x in client.post(f"{API}/contacts/groups/recipients",
                                              json={"groupIds": [gid]}, timeout=30).json()["recipients"]}
    assert phones == {"+971502130500", "+919876543210"}, phones
    state["pre"] = pre


def test_send_keeps_country(client, state):
    nums = ["+971502130500", "+447911123456", "+14155550123"]
    r = client.post(f"{API}/messages/send", json={
        "recipients": [{"phone": p, "name": "TEST_r"} for p in nums],
        "templateName": "hello_world", "campaignName": f"TEST_i17_{TAG}",
        "countryCode": "+91", "scheduledAt": "2030-01-01T10:00:00Z"}, timeout=60)
    assert r.status_code == 200, r.text
    cid = r.json()["campaignId"]
    state["campaigns"].append(cid)
    assert r.json()["status"] == "scheduled"
    rr = client.get(f"{API}/campaigns/{cid}/recipients", params={"limit": 50}, timeout=30)
    assert rr.status_code == 200, rr.text
    body = rr.json()
    lst = body.get("recipients") if isinstance(body, dict) else body
    assert {x["phone"] for x in lst} == set(nums), lst
