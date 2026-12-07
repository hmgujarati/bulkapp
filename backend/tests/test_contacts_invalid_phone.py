"""Iteration 16: bulk-import / create contact reject numbers that aren't real (is_deliverable);
group recipients count == group contact count after a mixed import."""
import re
import uuid
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

BASE_URL = dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL").rstrip("/")
API = f"{BASE_URL}/api"
TAG = uuid.uuid4().hex[:4]
SFX = str(int(TAG, 16) % 10000).zfill(4)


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
    st = {"groups": [], "contacts": []}
    yield st
    for cid in set(st["contacts"]):
        client.delete(f"{API}/contacts/{cid}", timeout=30)
    for gid in st["groups"]:
        client.delete(f"{API}/contacts/groups/{gid}", timeout=30)


def _find(client, phone):
    r = client.get(f"{API}/contacts", params={"search": phone, "limit": 50}, timeout=30)
    return [c for c in r.json()["contacts"] if c["phone"] == phone]


class TestInvalidPhones:
    def test_01_mixed_import_rejects_invalid(self, client, state):
        r = client.post(f"{API}/contacts/groups", json={"name": f"TEST_inv_{TAG}"}, timeout=30)
        gid = r.json()["group"]["id"]
        state["groups"].append(gid)
        state["g"] = gid
        good = [f"+97150220{SFX}", f"0044791112{SFX}", f"98764{SFX}1"]
        bad = [f"+9715021{SFX[:3]}", "12", "abc", "+4412"]
        rows = [{"name": f"TEST_g{i}", "phone": p} for i, p in enumerate(good)] + \
               [{"name": f"TEST_b{i}", "phone": p} for i, p in enumerate(bad)]
        r = client.post(f"{API}/contacts/bulk-import",
                        json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [gid]}, timeout=60)
        assert r.status_code == 200, r.text
        d = r.json()
        print(d)
        # track everything saved into the group first so cleanup never leaks
        for c in client.get(f"{API}/contacts", params={"group_id": gid, "limit": 200}, timeout=30).json()["contacts"]:
            state["contacts"].append(c["id"])
        # bad[0] '+9715021xxx' (10 digits, invalid UAE) must NOT be re-read as Indian +919715021xxx
        assert d["imported"] == 3, d
        assert d["invalid"] == 4, d
        assert len(d.get("errors") or []) >= 4
        exp = [good[0], f"+44791112{SFX}", f"+9198764{SFX}1"]
        for ph in exp:
            f = _find(client, ph)
            assert len(f) == 1, ph
            state["contacts"].append(f[0]["id"])
        assert _find(client, bad[0]) == []
        state["exp"] = exp

    def test_02_group_count_matches_recipients(self, client, state):
        counts = {g["id"]: g["contactCount"] for g in client.get(f"{API}/contacts/groups", timeout=30).json()["groups"]}
        r = client.post(f"{API}/contacts/groups/recipients", json={"groupIds": [state["g"]]}, timeout=30)
        assert r.status_code == 200
        phones = {x["phone"] for x in r.json()["recipients"]}
        assert counts[state["g"]] == 3 == len(phones)
        assert phones == set(state["exp"])

    @pytest.mark.parametrize("ph", ["+97150214821", "12", "abc", "+4412", "+9715021305"])
    def test_03_create_contact_invalid_400(self, client, state, ph):
        r = client.post(f"{API}/contacts", json={"name": "TEST_bad", "phone": ph}, timeout=30)
        if r.status_code == 200:
            state["contacts"].append(r.json()["contact"]["id"])
        assert r.status_code == 400, r.text
        assert "invalid" in r.json().get("detail", "").lower()

    def test_04_create_contact_valid_00(self, client, state):
        r = client.post(f"{API}/contacts", json={"name": "TEST_00", "phone": f"0097150230{SFX}"}, timeout=30)
        assert r.status_code == 200, r.text
        c = r.json()["contact"]
        state["contacts"].append(c["id"])
        assert c["phone"] == f"+97150230{SFX}"
