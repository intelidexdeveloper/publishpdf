"""What strangers can reach or fill in: spreadsheets made from other people's words, domains someone
only says are theirs, the public server's memory and its certificate check, and the preview's sync marks."""

from __future__ import annotations

import csv
import io
import os
import re
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import csv_safe, db, domain_jobs, domains, public
from app.config import get_settings
from app.main import app
from app.models import Domain
from app.tenancy import Role, system_context, worker_context
from tests.conftest import add_member, make_tenant, make_user, sign_in, uniq

# ------------------------------------------------------------------ 37: CSV files


@pytest.mark.parametrize("bad", ["=1+41", "+1+1", "-1+1", "@SUM(A1)", "=HYPERLINK(\"http://x\",\"y\")", "\t=1", "\r=1", " =1+1",
                                 "\n@A1", "＝1+1", "-cmd|' /C calc'!A0", "\x00=1", "+A1", "-(1)"])
def test_a_formula_is_written_as_text(bad):
    assert csv_safe.cell(bad) == "'" + bad


@pytest.mark.parametrize("good", ["-12.5", "+3%", "-1,234.50", "(1,234)", "-", "--", "", "Revenue", "a=b", "- 5", "12", 5, -3.2, None, True])
def test_numbers_and_words_stay_as_they_are(good):
    assert csv_safe.cell(good) == good


def test_every_csv_the_app_makes_goes_through_it():
    from pathlib import Path
    made = [str(p) for p in Path(csv_safe.__file__).parent.rglob("*.py")
            if p.name != "csv_safe.py" and re.search(r"(?<!\w)csv\.(writer|DictWriter)\(", p.read_text())]
    assert made == []


def test_the_dict_writer_guards_its_cells():
    out = io.StringIO()
    w = csv_safe.DictWriter(out, fieldnames=["a", "b"])
    w.writeheader()
    w.writerow({"a": "=1+41", "b": "-5"})
    assert list(csv.reader(io.StringIO(out.getvalue()))) == [["a", "b"], ["'=1+41", "-5"]]


def test_a_company_named_like_a_formula_stays_text_in_the_usage_exports(monkeypatch):
    from app import ai_usage
    row = {"at": "2026-01-01", "report": "=1+41 Q2", "version_no": 1, "label": "Checks", "provider": "p", "model": "@m",
           "input_tokens": 1, "output_tokens": 1, "usd": 0.1, "credits": 1, "ok": True}
    for made in ("history", "request_log"):
        monkeypatch.setattr(ai_usage, made, lambda *a, **k: {"rows": [row], "total": 1})
    for body in (ai_usage.history_csv(None), ai_usage.request_log_csv(None, start=None, end=None, filters={})):
        cells = list(csv.reader(io.StringIO(body)))[1]
        assert cells[1] == "'=1+41 Q2" and cells[5] == "'@m"


# ------------------------------------------------------------------ 21: domains


def _claim(host: str, status: str = "pending"):
    t, u = make_tenant(), make_user()
    add_member(t, u, Role.client_admin)
    with db.session(system_context()) as s:
        s.execute(text("UPDATE tenants SET plan = 'pro' WHERE id = :t"), {"t": t.id})
    c = TestClient(app, headers={"x-ppdf-csrf": "1"})
    sign_in(c, u)
    r = c.post(f"/api/tenants/{t.id}/domain", json={"hostname": host})
    return t, c, r


def _dns(monkeypatch, *tokens):
    """The hostname's records: the CNAME, and a TXT value for each of these workspaces' tokens."""
    target = get_settings().platform_target_hostname
    monkeypatch.setattr(domain_jobs, "RESOLVER", lambda h: domains.DnsView(target, None, [domains.txt_value(x) for x in tokens], []))
    monkeypatch.setattr(domain_jobs, "TLS_PROBE", lambda h: (True, None, None))


def _dom(t) -> Domain:
    with db.session(system_context()) as s:
        d = s.query(Domain).filter(Domain.tenant_id == t.id, Domain.status != "removed").one()
        s.expunge(d)
        return d


def test_entering_someone_elses_domain_doesnt_keep_them_out(monkeypatch):
    host = f"{uniq('ir')}.example.com"
    squatter, c1, r1 = _claim(host)
    owner, c2, r2 = _claim(host)
    assert r1.status_code == 201 and r2.status_code == 201, r2.text
    _dns(monkeypatch, _dom(owner).verify_token)
    assert c2.post(f"/api/tenants/{owner.id}/domain/check").json()["status"] == "live"
    assert c1.post(f"/api/tenants/{squatter.id}/domain/check").json()["status"] == "failed"
    # once it is proven, nobody else can enter it, and its site is the owner's
    _, _, r3 = _claim(host)
    assert r3.status_code == 409 and "another PublishPDF workspace" in r3.json()["detail"]
    public.clear_caches()
    assert public.resolve_host(host).tenant_id == owner.id


def test_two_workspaces_proving_a_domain_at_once_dont_both_get_it(monkeypatch):
    host = f"{uniq('ir')}.example.com"
    (a, _, _), (b, _, _) = _claim(host), _claim(host)
    _dns(monkeypatch, _dom(a).verify_token, _dom(b).verify_token)
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda t: domain_jobs.run_check(worker_context(t.id), _dom(t).id).status, (a, b)))
    assert sorted(got) == ["failed", "live"]
    loser = _dom(a if got[0] == "failed" else b)
    assert loser.failure_code == "taken"


def test_a_domain_whose_old_workspace_lost_it_can_move(monkeypatch):
    host = f"{uniq('ir')}.example.com"
    old, _, _ = _claim(host)
    with db.session(system_context()) as s:
        s.execute(text("UPDATE domains SET status = 'failed', verified_at = now() WHERE tenant_id = :t"), {"t": old.id})
    new, c, r = _claim(host)
    assert r.status_code == 201
    _dns(monkeypatch, _dom(new).verify_token)
    assert c.post(f"/api/tenants/{new.id}/domain/check").json()["status"] == "live"


def test_undoing_the_migration_keeps_the_proven_claim():
    from alembic import command
    from alembic.config import Config
    here = os.path.dirname(__file__)
    cfg = Config(os.path.join(here, "..", "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(here, "..", "migrations"))
    proven, unproven = f"{uniq('ir')}.example.com", f"{uniq('ir')}.example.com"
    first, _, _ = _claim(proven)
    owner, _, _ = _claim(proven)
    older, _, _ = _claim(unproven)
    newer, _, _ = _claim(unproven)
    with db.session(system_context()) as s:
        s.execute(text("UPDATE domains SET status = 'live' WHERE tenant_id = :t"), {"t": owner.id})
    try:
        command.downgrade(cfg, "0029")
        with db.session(system_context()) as s:
            rows = {r.tenant_id: (r.hostname, r.status) for r in s.execute(text("SELECT tenant_id, hostname, status FROM domains"))}
    finally:
        command.upgrade(cfg, "head")
    assert rows[owner.id] == (proven, "live") and rows[older.id] == (unproven, "pending")
    assert all(rows[t.id][1] == "removed" and ".removed-" in rows[t.id][0] for t in (first, newer))


# ------------------------------------------------------------------ 26, 27: the public server


def test_made_up_addresses_dont_fill_the_memory(monkeypatch):
    public.clear_caches()
    monkeypatch.setattr(public._HOST_CACHE, "_most", 50)
    sites = TestClient(public.app)
    for i in range(120):
        assert sites.get("/", headers={"host": f"x{i}.nowhere.example"}).status_code == 404
    assert len(public._HOST_CACHE) == 50
    before = len(public._HOST_CACHE)
    for bad in ("a b.example", "x" * 300, "ü.example", "-", "a..b"):
        assert public.resolve_host(bad) is None
    assert len(public._HOST_CACHE) == before
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: public._HOST_CACHE.keep(i, None), range(5000)))
    assert len(public._HOST_CACHE) == 50


def test_certificate_requests_need_the_token(monkeypatch):
    sites = TestClient(public.app)
    for token in (None, ""):
        monkeypatch.setattr(get_settings(), "internal_api_token", token)
        assert sites.get("/internal/tls-ask", params={"domain": "a.example.com"}).status_code == 403
        assert sites.get("/internal/tls-ask", params={"domain": "a.example.com", "token": ""}).status_code == 403
    monkeypatch.setattr(get_settings(), "internal_api_token", "right")
    assert sites.get("/internal/tls-ask", params={"domain": "a.example.com", "token": "é"}).status_code == 403
    public._HOST_CACHE.keep("other.example.com", None)
    assert sites.get("/internal/tls-ask", params={"domain": "a.example.com", "token": "right"}).status_code == 404
    assert "other.example.com" in public._HOST_CACHE           # the other sites' answers are kept


# ------------------------------------------------------------------ 29: the preview beside the PDF


@pytest.mark.parametrize("edition", ["exact", "web"])
def test_every_look_marks_its_pages_for_syncing(client, edition, monkeypatch, tmp_path):
    from app.v2 import build as v2build
    from tests.test_exact_edition import _create, _inspect
    from tests.test_pipeline_e2e import drain
    from tests.test_v2_pipeline import FakeModel, _base, _pdf, lb
    cfg = get_settings()
    for k, v in {"pipeline_v2": True, "v2_provider": "gmi", "gmi_api_key": "test-key", "gmi_model": "fake/model-1",
                 "v2_cache_dir": str(tmp_path / "cache")}.items():
        monkeypatch.setattr(cfg, k, v)
    monkeypatch.setattr(lb, "_http", FakeModel())
    v2build._dead.clear()
    t, u = make_tenant("Acme Industries Limited"), make_user()
    add_member(t, u, Role.client_admin)
    sign_in(client, u)
    rid, vid = _create(client, t, _inspect(client, t, _pdf()), edition=edition)
    drain()
    html = client.get(_base(t, rid, vid) + "/preview").text
    marks = {int(n) for n in re.findall(r'\bid="p(\d+)"', html)}
    assert {1, 2} <= marks <= {1, 2, 3}, marks
    if edition == "exact":
        assert marks == {1, 2, 3}
    assert "ppdf:'at'" in html and "ppdf!=='goto'" in html
    got = client.get(_base(t, rid, vid) + "/preview-pages").json()
    assert got["home"].endswith("index.html") and set(got["pages"].values()) <= {got["home"], *got["pages"].values()}
