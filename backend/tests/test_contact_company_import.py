"""Contact company field (create/update/search) + bulk-import name/company update for existing numbers."""
import os
import re
import uuid
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

base_url = os.environ.get("REACT_APP_BACKEND_URL") or dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL")
API = f"{base_url.rstrip('/')}/api"
SFX = uuid.uuid4().hex[:6]
CREDS = Path("/app/memory/test_credentials.md").read_text()
# unique valid Indian mobile numbers per run
_n = int(uuid.uuid4().hex[:6], 16) % 900000
P1 = f"98{_n:06d}11"[:10]
P2 = f"97{_n:06d}22"[:10]
P3 = f"96{_n:06d}33"[:10]


def _login(label):
    m = re.search(label + r".*?Email:\s*(\S+).*?Password:\s*(\S+)", CREDS, re.S)
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": m.group(1), "password": m.group(2)}, timeout=30)
    assert r.status_code == 200, r.text
    s.headers.update({"Authorization": f"Bearer {r.json().get('token') or r.json().get('access_token')}"})
    return s


@pytest.fixture(scope="module")
def c():
    return _login("QA Test User")


@pytest.fixture(scope="module")
def st(c):
    s = {"contacts": [], "groups": []}
    yield s
    for cid in s["contacts"]:
        c.delete(f"{API}/contacts/{cid}")
    for gid in s["groups"]:
        c.delete(f"{API}/contacts/groups/{gid}")


def _find(c, phone_digits):
    r = c.get(f"{API}/contacts", params={"search": phone_digits, "limit": 200})
    assert r.status_code == 200
    return [x for x in r.json()["contacts"] if x["phone"].endswith(phone_digits)]


# Contact CRUD with company
def test_create_contact_with_company(c, st):
    r = c.post(f"{API}/contacts", json={"name": f"TEST_A_{SFX}", "phone": P1, "company": f"  TEST_Co_{SFX}  "})
    assert r.status_code == 200, r.text
    ct = r.json()["contact"]
    st["contacts"].append(ct["id"])
    st["c1"] = ct["id"]
    assert ct["company"] == f"TEST_Co_{SFX}"
    g = c.get(f"{API}/contacts/{ct['id']}").json()["contact"]
    assert g["company"] == f"TEST_Co_{SFX}"


def test_update_company_and_search(c, st):
    r = c.put(f"{API}/contacts/{st['c1']}", json={"company": f"TEST_NewCo_{SFX}"})
    assert r.status_code == 200
    g = c.get(f"{API}/contacts/{st['c1']}").json()["contact"]
    assert g["company"] == f"TEST_NewCo_{SFX}"
    assert g["name"] == f"TEST_A_{SFX}"
    s = c.get(f"{API}/contacts", params={"search": f"newco_{SFX}"}).json()
    assert any(x["id"] == st["c1"] for x in s["contacts"])


# Bulk import: update existing name/company, blank keeps, no duplicates, groups, in-file last-wins
def test_bulk_import_new_and_update(c, st):
    g = c.post(f"{API}/contacts/groups", json={"name": f"TEST_G_{SFX}"}).json()["group"]
    st["groups"].append(g["id"])
    st["g"] = g["id"]
    r = c.post(f"{API}/contacts/bulk-import", json={
        "defaultCountryCode": "+91", "groupIds": [g["id"]],
        "contacts": [
            {"name": f"TEST_A2_{SFX}", "phone": P1, "company": ""},              # existing: name changes, company blank keeps
            {"name": f"TEST_B_{SFX}", "phone": P2, "company": f"TEST_BCo_{SFX}"},  # new
            {"name": f"TEST_C1_{SFX}", "phone": P3},                           # repeated in file
            {"name": f"TEST_C2_{SFX}", "phone": P3, "company": f"TEST_CCo_{SFX}"},
        ]})
    assert r.status_code == 200, r.text
    d = r.json()
    for p in (P2, P3):
        for x in _find(c, p):
            if x["id"] not in st["contacts"]:
                st["contacts"].append(x["id"])
    assert d["imported"] == 2, d
    assert d["updated"] == 1, d
    assert d["addedToGroup"] == 1, d
    assert d["duplicatesInFile"] == 1, d
    a = _find(c, P1)
    assert len(a) == 1
    assert a[0]["name"] == f"TEST_A2_{SFX}"
    assert a[0]["company"] == f"TEST_NewCo_{SFX}"
    assert g["id"] in a[0]["groupIds"]
    b = _find(c, P2)
    assert len(b) == 1 and b[0]["company"] == f"TEST_BCo_{SFX}"
    cc = _find(c, P3)
    assert len(cc) == 1 and cc[0]["name"] == f"TEST_C2_{SFX}" and cc[0]["company"] == f"TEST_CCo_{SFX}"


def test_reimport_company_only_and_unchanged(c, st):
    r = c.post(f"{API}/contacts/bulk-import", json={
        "defaultCountryCode": "+91", "groupIds": [st["g"]],
        "contacts": [
            {"name": "", "phone": P2, "company": f"TEST_BCo2_{SFX}"},  # company-only update, name kept
            {"name": f"TEST_C2_{SFX}", "phone": P3, "company": f"TEST_CCo_{SFX}"},  # same -> unchanged
        ]})
    d = r.json()
    assert d["imported"] == 0 and d["updated"] == 1 and d["skipped"] == 1 and d["addedToGroup"] == 0, d
    b = _find(c, P2)
    assert len(b) == 1 and b[0]["name"] == f"TEST_B_{SFX}" and b[0]["company"] == f"TEST_BCo2_{SFX}"


def test_reimport_with_plus_format_matches_existing(c, st):
    # Same number written with +91 / spaces must still match existing (no duplicate)
    r = c.post(f"{API}/contacts/bulk-import", json={
        "defaultCountryCode": "+91", "groupIds": [],
        "contacts": [{"name": f"TEST_A3_{SFX}", "phone": f"+91 {P1[:5]} {P1[5:]}"}]})
    d = r.json()
    assert d["imported"] == 0 and d["updated"] == 1, d
    a = _find(c, P1)
    assert len(a) == 1 and a[0]["name"] == f"TEST_A3_{SFX}"
