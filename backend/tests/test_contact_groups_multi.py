"""Multi-group contacts: groups CRUD, bulk import into groups (country codes kept),
group recipients dedupe, search with '+', group delete keeps contacts, campaign keeps codes."""
import os
import re
import uuid
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

base_url = os.environ.get("REACT_APP_BACKEND_URL") or dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL")
BASE_URL = base_url.rstrip("/")
API = f"{BASE_URL}/api"
TAG = uuid.uuid4().hex[:4]  # unique digits suffix to avoid clashing with real data
SFX = str(int(TAG, 16) % 10000).zfill(4)

# Numbers unlikely to exist in the real account (built with random suffix)
IN_LOCAL = f"98765{SFX}1"        # 10-digit Indian local
AE_PLUS = f"+97150120{SFX}"       # own code with +
AE_NOPLUS = f"97150130{SFX}"      # own code without +
AE_00 = f"0097150140{SFX}"        # 00 prefix
UK_LOCAL = f"791112{SFX}"        # UK local digits, with Country Code column 44
US_PLUS = f"+1202555{SFX}"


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
    st = {"groups": [], "contacts": [], "campaigns": []}
    yield st
    for cid in st["campaigns"]:
        client.delete(f"{API}/campaigns/{cid}", timeout=30)
    # delete contacts we created (by id, looked up by our unique numbers)
    for cid in set(st["contacts"]):
        client.delete(f"{API}/contacts/{cid}", timeout=30)
    for gid in st["groups"]:
        client.delete(f"{API}/contacts/groups/{gid}", timeout=30)


def _mkgroup(client, state, name):
    r = client.post(f"{API}/contacts/groups", json={"name": f"TEST_{name}_{TAG}"}, timeout=30)
    assert r.status_code == 200, r.text
    gid = r.json()["group"]["id"]
    state["groups"].append(gid)
    return gid


def _find(client, phone):
    r = client.get(f"{API}/contacts", params={"search": phone, "limit": 50}, timeout=30)
    assert r.status_code == 200, r.text
    return [c for c in r.json()["contacts"] if c["phone"] == phone]


def _counts(client):
    return {g["id"]: g["contactCount"] for g in client.get(f"{API}/contacts/groups", timeout=30).json()["groups"]}


class TestMultiGroups:
    def test_01_import_into_group_a(self, client, state):
        a = _mkgroup(client, state, "A")
        state["A"] = a
        rows = [
            {"name": "TEST_in", "phone": IN_LOCAL},
            {"name": "TEST_ae1", "phone": AE_PLUS},
            {"name": "TEST_ae2", "phone": AE_NOPLUS},
            {"name": "TEST_ae3", "phone": AE_00},
            {"name": "TEST_uk", "phone": UK_LOCAL, "countryCode": "44"},
            {"name": "TEST_dup", "phone": IN_LOCAL},
            {"name": "TEST_bad", "phone": "12"},
            {"name": "", "phone": US_PLUS},
        ]
        r = client.post(f"{API}/contacts/bulk-import",
                        json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [a]}, timeout=60)
        assert r.status_code == 200, r.text
        d = r.json()
        print(d)
        assert d["imported"] == 6
        assert d["duplicatesInFile"] == 1
        assert d["invalid"] == 1
        expected = {
            f"+91{IN_LOCAL}": None, AE_PLUS: None, f"+{AE_NOPLUS}": None,
            f"+{AE_00[2:]}": None, f"+44{UK_LOCAL}": None, US_PLUS: None,
        }
        for ph in expected:
            found = _find(client, ph)
            assert len(found) == 1, f"{ph} not stored exactly once: {found}"
            assert found[0]["groupIds"] == [a]
            state["contacts"].append(found[0]["id"])
        state["phones"] = list(expected)
        assert _counts(client)[a] == 6

    def test_02_same_file_into_group_b_adds_membership(self, client, state):
        b = _mkgroup(client, state, "B")
        state["B"] = b
        rows = [{"name": "X", "phone": IN_LOCAL}, {"name": "Y", "phone": AE_PLUS},
                {"name": "Z", "phone": f"+44{UK_LOCAL}"}]
        r = client.post(f"{API}/contacts/bulk-import",
                        json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [b]}, timeout=60)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["imported"] == 0 and d["addedToGroup"] == 3, d
        c = _find(client, AE_PLUS)
        assert len(c) == 1 and set(c[0]["groupIds"]) == {state["A"], b}
        assert c[0]["name"] == "Y"  # iter19: name from the new file replaces the saved one
        # re-import again -> already there
        r2 = client.post(f"{API}/contacts/bulk-import",
                         json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [b]}, timeout=60).json()
        assert r2["imported"] == 0 and r2["addedToGroup"] == 0 and r2["skipped"] == 3
        # filter by group
        lst = client.get(f"{API}/contacts", params={"group_id": b, "limit": 200}, timeout=30).json()
        assert lst["total"] == 3

    def test_03_search_plus_no_regex_error(self, client, state):
        r = client.get(f"{API}/contacts", params={"search": "+971"}, timeout=30)
        assert r.status_code == 200, r.text
        assert any(c["phone"] == AE_PLUS for c in r.json()["contacts"]) or r.json()["total"] > 0

    def test_04_group_recipients_dedupe(self, client, state):
        before = _counts(client)
        r = client.post(f"{API}/contacts/groups/recipients", json={"groupIds": [state["A"], state["B"]]}, timeout=30)
        assert r.status_code == 200, r.text
        d = r.json()
        phones = [x["phone"] for x in d["recipients"]]
        assert len(phones) == len(set(phones)) == 6
        assert d["duplicatesRemoved"] == 3 and d["total"] == 9 and d["groupCount"] == 2
        assert set(phones) == set(state["phones"])
        assert _counts(client) == before  # groups unchanged

    def test_05_recipients_400_no_owned_groups(self, client):
        assert client.post(f"{API}/contacts/groups/recipients", json={"groupIds": []}, timeout=30).status_code == 400
        assert client.post(f"{API}/contacts/groups/recipients", json={"groupIds": ["nope"]}, timeout=30).status_code == 400

    def test_06_create_and_update_contact_groups(self, client, state):
        a, b = state["A"], state["B"]
        ph = f"+97150190{SFX}"
        r = client.post(f"{API}/contacts", json={"name": "TEST_manual", "phone": ph, "groupIds": [a, b, "foreign"]}, timeout=30)
        assert r.status_code == 200, r.text
        c = r.json()["contact"]
        state["contacts"].append(c["id"])
        assert c["phone"] == ph and set(c["groupIds"]) == {a, b}
        r = client.put(f"{API}/contacts/{c['id']}", json={"groupIds": [b]}, timeout=30)
        assert r.status_code == 200
        got = client.get(f"{API}/contacts/{c['id']}", timeout=30).json()["contact"]
        assert got["groupIds"] == [b]

    def test_07_campaign_keeps_country_codes(self, client, state):
        recips = [{"phone": p, "name": "TEST"} for p in state["phones"]]
        r = client.post(f"{API}/messages/send", json={
            "campaignName": f"TEST_groups_{TAG}", "templateName": "test_template",
            "recipients": recips, "countryCode": "+91",
            "scheduledAt": "2030-01-01T08:00:00+00:00"}, timeout=60)
        assert r.status_code == 200, r.text
        cid = r.json()["campaignId"]
        state["campaigns"].append(cid)
        rr = client.get(f"{API}/campaigns/{cid}/recipients", params={"limit": 50}, timeout=30)
        assert rr.status_code == 200, rr.text
        body = rr.json()
        lst = body.get("recipients") or body.get("items") or []
        got = {x["phone"].lstrip("+") for x in lst}
        assert got == {p.lstrip("+") for p in state["phones"]}, got

    def test_08_delete_group_keeps_contacts(self, client, state):
        b = state["B"]
        assert client.delete(f"{API}/contacts/groups/{b}", timeout=30).status_code == 200
        state["groups"].remove(b)
        c = _find(client, AE_PLUS)
        assert len(c) == 1 and c[0]["groupIds"] == [state["A"]]
