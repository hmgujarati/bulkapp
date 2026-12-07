"""Duplicate-number handling: bulk-import in-file dedupe, manual create/edit 409, invalid edit 400."""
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
_n = int(uuid.uuid4().hex[:6], 16) % 1000000
IN1 = f"98{_n:06d}"[:8] + "41"     # 10-digit Indian mobile
IN2 = f"97{_n:06d}"[:8] + "52"
AE1 = f"50{_n:06d}"[:8] + "7"     # 9-digit UAE mobile
IN3 = f"96{_n:06d}"[:8] + "63"
AE2 = f"55{_n:06d}"[:8] + "8"


def _login():
    m = re.search(r"QA Test User.*?Email:\s*(\S+).*?Password:\s*(\S+)", CREDS, re.S)
    s = requests.Session()
    r = s.post(f"{API}/auth/login", json={"email": m.group(1), "password": m.group(2)}, timeout=30)
    assert r.status_code == 200, r.text
    s.headers.update({"Authorization": f"Bearer {r.json().get('token') or r.json().get('access_token')}"})
    return s


@pytest.fixture(scope="module")
def c():
    return _login()


@pytest.fixture(scope="module")
def st(c):
    s = {"groups": []}
    yield s
    # delete groups -> deletes contacts only in those groups; then any leftovers by id
    for gid in s["groups"]:
        c.delete(f"{API}/contacts/groups/{gid}")
    for ph in (IN1, IN2, AE1, IN3, AE2):
        for x in c.get(f"{API}/contacts", params={"search": ph, "limit": 200}).json()["contacts"]:
            if x["phone"].endswith(ph) and (x.get("name") or "").startswith("TEST_"):
                c.delete(f"{API}/contacts/{x['id']}")


def _group(c, st, name):
    r = c.post(f"{API}/contacts/groups", json={"name": f"TEST_{name}_{SFX}"})
    assert r.status_code == 200
    gid = r.json()["group"]["id"]
    st["groups"].append(gid)
    return gid


def _members(c, gid):
    r = c.get(f"{API}/contacts", params={"group_id": gid, "limit": 200})
    assert r.status_code == 200
    return r.json()["contacts"]


def _count(c, gid):
    return next(g["contactCount"] for g in c.get(f"{API}/contacts/groups").json()["groups"] if g["id"] == gid)


# bulk-import: backend dedupes repeated numbers in different formats within one chunk
def test_bulk_import_dedupes_formats(c, st):
    gid = _group(c, st, "dup")
    rows = [
        {"name": f"TEST_First_{SFX}", "phone": IN1},
        {"name": "", "phone": f"+91 {IN1[:5]} {IN1[5:]}"},
        {"name": "", "phone": f"0{IN1}"},
        {"name": f"TEST_Last_{SFX}", "phone": f"91{IN1}"},
        {"name": f"TEST_AE_{SFX}", "phone": AE1, "countryCode": "971"},
        {"name": "", "phone": f"+971{AE1}"},
    ]
    r = c.post(f"{API}/contacts/bulk-import", json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [gid]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["imported"] == 2
    assert d["duplicatesInFile"] == 4
    m = _members(c, gid)
    phones = sorted(x["phone"] for x in m)
    assert phones == sorted([f"+91{IN1}", f"+971{AE1}"])
    assert _count(c, gid) == 2
    st["gid"] = gid


# backend merge: later non-blank wins, later blank keeps earlier value (iteration_21 fix)
def test_backend_last_row_blank_name_behaviour(c, st):
    m = {x["phone"]: x for x in _members(c, st["gid"])}
    assert m[f"+91{IN1}"]["name"] == f"TEST_Last_{SFX}"
    assert m[f"+971{AE1}"]["name"] == f"TEST_AE_{SFX}"


# backend merge of company + name across duplicate rows (new contact numbers)
def test_backend_merge_company(c, st):
    gid = _group(c, st, "merge")
    rows = [
        {"name": f"TEST_A_{SFX}", "phone": IN3, "company": f"TEST_CoA_{SFX}"},
        {"name": "", "phone": f"+91{IN3}", "company": ""},           # blank -> keep
        {"name": "", "phone": f"0{IN3}", "company": f"TEST_CoB_{SFX}"},  # non-blank company wins
        {"name": "", "phone": AE2, "countryCode": "971", "company": ""},
        {"name": f"TEST_AE2_{SFX}", "phone": f"+971{AE2}", "company": f"TEST_AECo_{SFX}"},
        {"name": "", "phone": f"+971 {AE2}", "company": ""},
    ]
    r = c.post(f"{API}/contacts/bulk-import", json={"contacts": rows, "defaultCountryCode": "+91", "groupIds": [gid]})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["imported"] == 2 and d["duplicatesInFile"] == 4 and d["invalid"] == 0
    m = {x["phone"]: x for x in _members(c, gid)}
    assert m[f"+91{IN3}"]["name"] == f"TEST_A_{SFX}"
    assert m[f"+91{IN3}"]["company"] == f"TEST_CoB_{SFX}"
    assert m[f"+971{AE2}"]["name"] == f"TEST_AE2_{SFX}"
    assert m[f"+971{AE2}"]["company"] == f"TEST_AECo_{SFX}"


# re-import across "chunks": second request with same number in another format -> no new contact
def test_cross_chunk_duplicate(c, st):
    gid = st["gid"]
    r = c.post(f"{API}/contacts/bulk-import", json={
        "contacts": [{"name": "", "phone": f"+91-{IN1}"}], "defaultCountryCode": "+91", "groupIds": [gid]})
    assert r.status_code == 200
    assert r.json()["imported"] == 0
    assert _count(c, gid) == 2
    assert _members(c, gid) and next(x for x in _members(c, gid) if x["phone"] == f"+91{IN1}")["name"] == f"TEST_Last_{SFX}"


# manual create of already saved number (any format) -> 409 with message
@pytest.mark.parametrize("fmt", [lambda p: p, lambda p: f"+91 {p[:5]} {p[5:]}", lambda p: f"0{p}", lambda p: f"91{p}"])
def test_create_duplicate_409(c, st, fmt):
    r = c.post(f"{API}/contacts", json={"name": f"TEST_dup_{SFX}", "phone": fmt(IN1)})
    assert r.status_code == 409, r.text
    assert "is already saved as" in r.json()["detail"]
    assert f"TEST_Last_{SFX}" in r.json()["detail"]


def test_create_duplicate_uae_409(c, st):
    r = c.post(f"{API}/contacts", json={"name": f"TEST_dup_{SFX}", "phone": AE1, "countryCode": "971"})
    assert r.status_code == 409, r.text


# edit: change phone to another saved number -> 409; own number -> 200; invalid -> 400
def test_edit_phone_rules(c, st):
    r = c.post(f"{API}/contacts", json={"name": f"TEST_Edit_{SFX}", "phone": IN2, "groupIds": [st["gid"]]})
    assert r.status_code == 200, r.text
    cid = r.json()["contact"]["id"]
    r = c.put(f"{API}/contacts/{cid}", json={"phone": f"+91 {IN1}"})
    assert r.status_code == 409, r.text
    assert "is already saved as" in r.json()["detail"]
    assert c.get(f"{API}/contacts/{cid}").json()["contact"]["phone"] == f"+91{IN2}"
    r = c.put(f"{API}/contacts/{cid}", json={"phone": f"0{IN2}", "name": f"TEST_Edit2_{SFX}"})
    assert r.status_code == 200, r.text
    g = c.get(f"{API}/contacts/{cid}").json()["contact"]
    assert g["phone"] == f"+91{IN2}" and g["name"] == f"TEST_Edit2_{SFX}"
    r = c.put(f"{API}/contacts/{cid}", json={"phone": "12345"})
    assert r.status_code == 400, r.text
    assert c.get(f"{API}/contacts/{cid}").json()["contact"]["phone"] == f"+91{IN2}"
    # total in DB for IN1 is exactly one
    hits = [x for x in c.get(f"{API}/contacts", params={"search": IN1, "limit": 200}).json()["contacts"]
            if x["phone"].endswith(IN1)]
    assert len(hits) == 1
