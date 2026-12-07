"""Group delete semantics (only-in-group deleted, multi-group kept), delete-preview,
ungrouped count/delete, route order for DELETE /contacts/{id}, cross-user isolation."""
import os
import re
import uuid
from pathlib import Path

import pytest
import requests
from dotenv import dotenv_values

base_url = os.environ.get("REACT_APP_BACKEND_URL") or dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL")
API = f"{base_url.rstrip('/')}/api"
SFX = str(int(uuid.uuid4().hex[:4], 16) % 10000).zfill(4)
CREDS = Path("/app/memory/test_credentials.md").read_text()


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
def admin():
    return _login("QA Admin")


@pytest.fixture(scope="module")
def st(c, admin):
    s = {"groups": [], "contacts": [], "admin_contacts": [], "admin_groups": []}
    yield s
    for cid in s["contacts"]:
        c.delete(f"{API}/contacts/{cid}", timeout=30)
    for gid in s["groups"]:
        c.delete(f"{API}/contacts/groups/{gid}", timeout=30)
    for cid in s["admin_contacts"]:
        admin.delete(f"{API}/contacts/{cid}", timeout=30)
    for gid in s["admin_groups"]:
        admin.delete(f"{API}/contacts/groups/{gid}", timeout=30)


def _group(cl, name, bucket):
    r = cl.post(f"{API}/contacts/groups", json={"name": name}, timeout=30)
    assert r.status_code == 200, r.text
    gid = r.json()["group"]["id"]
    bucket.append(gid)
    return gid


def _contact(cl, name, phone, gids, bucket):
    r = cl.post(f"{API}/contacts", json={"name": name, "phone": phone, "groupIds": gids}, timeout=30)
    assert r.status_code == 200, r.text
    cid = r.json()["contact"]["id"]
    bucket.append(cid)
    return cid


def _get(cl, cid):
    return cl.get(f"{API}/contacts/{cid}", timeout=30)


def test_group_delete_flow(c, admin, st):
    ga = _group(c, f"TEST_A_{SFX}", st["groups"])
    gb = _group(c, f"TEST_B_{SFX}", st["groups"])
    gc = _group(c, f"TEST_C_{SFX}", st["groups"])
    only_a1 = _contact(c, "TEST_onlyA1", f"98761{SFX}1", [ga], st["contacts"])
    only_a2 = _contact(c, "TEST_onlyA2", f"98761{SFX}2", [ga], st["contacts"])
    ab = _contact(c, "TEST_AB", f"98761{SFX}3", [ga, gb], st["contacts"])
    abc = _contact(c, "TEST_ABC", f"98761{SFX}4", [ga, gb, gc], st["contacts"])
    only_c = _contact(c, "TEST_onlyC", f"98761{SFX}5", [gc], st["contacts"])
    nog = _contact(c, "TEST_nogroup", f"98761{SFX}6", [], st["contacts"])

    # preview
    p = c.get(f"{API}/contacts/groups/{ga}/delete-preview", timeout=30)
    assert p.status_code == 200, p.text
    assert p.json() == {"contactsDeleted": 2, "contactsKept": 2}
    # 404s
    assert c.get(f"{API}/contacts/groups/nope-{SFX}/delete-preview", timeout=30).status_code == 404
    assert admin.get(f"{API}/contacts/groups/{ga}/delete-preview", timeout=30).status_code == 404
    assert admin.delete(f"{API}/contacts/groups/{ga}", timeout=30).status_code == 404

    d = c.delete(f"{API}/contacts/groups/{ga}", timeout=30)
    assert d.status_code == 200, d.text
    assert d.json()["contactsDeleted"] == 2 and d.json()["contactsKept"] == 2
    st["groups"].remove(ga)

    assert _get(c, only_a1).status_code == 404
    assert _get(c, only_a2).status_code == 404
    r = _get(c, ab); assert r.status_code == 200
    body = r.json().get("contact", r.json())
    assert body["groupIds"] == [gb]
    body = _get(c, abc).json(); body = body.get("contact", body)
    assert sorted(body["groupIds"]) == sorted([gb, gc])
    body = _get(c, only_c).json(); body = body.get("contact", body)
    assert body["groupIds"] == [gc]
    assert _get(c, nog).status_code == 200
    assert c.delete(f"{API}/contacts/groups/{ga}", timeout=30).status_code == 404

    groups = {g["id"]: g["contactCount"] for g in c.get(f"{API}/contacts/groups", timeout=30).json()["groups"]}
    assert ga not in groups and groups[gb] == 2 and groups[gc] == 2
    st["ids"] = dict(ab=ab, abc=abc, only_c=only_c, nog=nog, gb=gb, gc=gc)


def test_ungrouped_count_delete_and_isolation(c, admin, st):
    ids = st["ids"]
    nog2 = _contact(c, "TEST_nogroup2", f"98761{SFX}7", [], st["contacts"])
    # another user's ungrouped contact must survive
    adm = _contact(admin, "TEST_admin_nog", f"98762{SFX}1", [], st["admin_contacts"])
    r = c.get(f"{API}/contacts/ungrouped/count", timeout=30)
    assert r.status_code == 200 and r.json()["count"] == 2, r.text
    d = c.delete(f"{API}/contacts/ungrouped", timeout=30)
    assert d.status_code == 200 and d.json()["deleted"] == 2, d.text
    assert _get(c, ids["nog"]).status_code == 404
    assert _get(c, nog2).status_code == 404
    for k in ("ab", "abc", "only_c"):
        assert _get(c, ids[k]).status_code == 200
    assert _get(admin, adm).status_code == 200
    assert c.get(f"{API}/contacts/ungrouped/count", timeout=30).json()["count"] == 0
    d2 = c.delete(f"{API}/contacts/ungrouped", timeout=30)
    assert d2.status_code == 200 and d2.json()["deleted"] == 0


def test_contact_left_ungrouped_after_group_delete_then_ungrouped_delete(c, st):
    """Contact AB (now only in B) ... single delete route still works."""
    ids = st["ids"]
    r = c.delete(f"{API}/contacts/{ids['only_c']}", timeout=30)
    assert r.status_code == 200, r.text
    assert _get(c, ids["only_c"]).status_code == 404
    # update AB to have no groups -> becomes ungrouped
    u = c.put(f"{API}/contacts/{ids['ab']}", json={"groupIds": []}, timeout=30)
    assert u.status_code == 200, u.text
    assert c.get(f"{API}/contacts/ungrouped/count", timeout=30).json()["count"] == 1


def test_unauth(st):
    assert requests.get(f"{API}/contacts/ungrouped/count", timeout=30).status_code in (401, 403)
    assert requests.delete(f"{API}/contacts/ungrouped", timeout=30).status_code in (401, 403)
