"""Tesztek a Kontrolling modulhoz, RBAC-hoz, biztonsági korlátokhoz és értesítésekhez."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import httpx

from ado_agent.classifier import TaxClassifier, classify_multi_module
from ado_agent.config import AppConfig, get_default_sources
from ado_agent.models import RawCandidate, SourceConfig
from ado_agent.notifier import notify_comment, notify_digest_now, notify_scan_digest, send_test_notification
from ado_agent.storage import Database
from ado_agent.web.server import LoginRateLimiter, create_app


def _make_auth_app(tmp_path: Path, monkeypatch=None, rate_limiter: LoginRateLimiter | None = None):
    cfg = AppConfig(data_dir=tmp_path, sources=get_default_sources())
    db = Database(cfg.db_path)
    db.create_user("admin", "adminpass", "Admin", is_admin=True, allowed_modules=["ado", "kontrolling"])
    db.create_user("ados", "adopass1", "Adó User", is_admin=False, allowed_modules=["ado"])
    db.create_user("kontroller", "ctrlpass", "Kontroller", is_admin=False, allowed_modules=["kontrolling"])
    app = create_app(cfg, db, auth_enabled=True, rate_limiter=rate_limiter)
    app.config["TESTING"] = True
    return app, cfg, db


def test_login_module_toggle_rbac_and_no_auth_mode(tmp_path: Path):
    app, cfg, db = _make_auth_app(tmp_path)
    client_ado = app.test_client()
    client_ctrl = app.test_client()
    client_admin = app.test_client()

    # /login kétállapotú modulválasztót mutat
    login_html = client_ado.get("/login").get_data(as_text=True)
    assert "Adó Agent" in login_html
    assert "Kontrolling Agent" in login_html

    # Adó-only felhasználó belépése -> /ado-ra irányít, /kontrolling -> 403
    r_login = client_ado.post(
        "/login",
        data={"username": "ados", "password": "adopass1", "module": "kontrolling"},
        follow_redirects=False,
    )
    assert r_login.status_code == 302
    assert r_login.headers["Location"].endswith("/ado")
    assert client_ado.get("/ado").status_code == 200
    assert client_ado.get("/kontrolling").status_code == 403
    assert client_ado.get("/api/state?module=kontrolling").status_code == 403
    assert client_ado.get("/api/export/csv?module=kontrolling").status_code == 403

    # Kontroller felhasználó belépése -> /kontrolling-ra irányít, /ado -> 403
    r_ctrl_login = client_ctrl.post(
        "/login",
        data={"username": "kontroller", "password": "ctrlpass", "module": "ado"},
        follow_redirects=False,
    )
    assert r_ctrl_login.status_code == 302
    assert r_ctrl_login.headers["Location"].endswith("/kontrolling")
    assert client_ctrl.get("/kontrolling").status_code == 200
    assert client_ctrl.get("/ado").status_code == 403
    assert client_ctrl.get("/api/state?module=ado").status_code == 403

    # Admin belépés és Csoport jogosultság szerkesztése (PATCH /api/users/<id>)
    assert client_admin.post("/api/auth/login", json={"username": "admin", "password": "adminpass", "module": "kontrolling"}).status_code == 200
    assert client_admin.get("/ado").status_code == 200
    assert client_admin.get("/kontrolling").status_code == 200

    ados_user = next(u for u in db.list_users() if u["username"] == "ados")
    r_patch = client_admin.patch(
        f"/api/users/{ados_user['id']}",
        json={"allowed_modules": ["ado", "kontrolling"]},
    )
    assert r_patch.status_code == 200
    assert r_patch.get_json()["user"]["allowed_modules"] == ["ado", "kontrolling"]
    assert client_ado.get("/kontrolling").status_code == 200

    # Admin új kontrolling felhasználót vehet fel
    r_create = client_admin.post(
        "/api/users",
        json={
            "username": "ujctrl",
            "password": "secret99",
            "display_name": "Új Kontroller",
            "is_admin": False,
            "allowed_modules": ["kontrolling"],
        },
    )
    assert r_create.status_code == 201
    assert r_create.get_json()["user"]["allowed_modules"] == ["kontrolling"]

    # --no-auth (desktop) módban mindkét modul szabadon elérhető és látszik a váltó
    noauth_app = create_app(cfg, db, auth_enabled=False)
    noauth_app.config["TESTING"] = True
    noauth_client = noauth_app.test_client()
    r_ado = noauth_client.get("/ado")
    r_ktr = noauth_client.get("/kontrolling")
    assert r_ado.status_code == 200
    assert r_ktr.status_code == 200
    assert 'href="/kontrolling"' in r_ado.get_data(as_text=True)
    assert 'href="/ado"' in r_ktr.get_data(as_text=True)


def test_change_password_session_lifetime_and_rate_limiter(tmp_path: Path, monkeypatch):
    fake_now = [1000.0]
    limiter = LoginRateLimiter(window_sec=600.0, max_pair_failures=5, max_ip_failures=20, clock=lambda: fake_now[0])
    monkeypatch.setenv("ADO_SESSION_DAYS", "7")
    app, _, db = _make_auth_app(tmp_path, rate_limiter=limiter)
    assert app.config["PERMANENT_SESSION_LIFETIME"] == timedelta(days=7)

    client = app.test_client()

    # 5 sikertelen kísérlet (ip, ados) párra -> 6. kísérlet 429-et ad (még jó jelszóval is!)
    for _ in range(5):
        r_bad = client.post("/api/auth/login", json={"username": "ados", "password": "wrong"})
        assert r_bad.status_code == 401

    r_blocked = client.post("/api/auth/login", json={"username": "ados", "password": "adopass1"})
    assert r_blocked.status_code == 429
    assert "Túl sok" in r_blocked.get_json()["error"]

    # Ugyanarról az IP-ről MÁSIK felhasználó (kontroller) még beléphet (irodai NAT védelem!)
    with client.session_transaction() as sess:
        sess.clear()
    r_other = client.post("/api/auth/login", json={"username": "kontroller", "password": "ctrlpass"})
    assert r_other.status_code == 200
    with client.session_transaction() as sess:
        assert sess.permanent is True

    # /api/health SOHA nem kerül rate-limit alá
    assert client.get("/api/health").status_code == 200

    # Saját jelszócsere teszt (/api/auth/change-password)
    r_bad_pw = client.post(
        "/api/auth/change-password",
        json={"current_password": "wrong", "new_password": "newpass123"},
    )
    assert r_bad_pw.status_code == 400

    r_short_pw = client.post(
        "/api/auth/change-password",
        json={"current_password": "ctrlpass", "new_password": "abc"},
    )
    assert r_short_pw.status_code == 400

    r_ok_pw = client.post(
        "/api/auth/change-password",
        json={"current_password": "ctrlpass", "new_password": "newctrlpass"},
    )
    assert r_ok_pw.status_code == 200
    assert db.authenticate_user("kontroller", "ctrlpass") is None
    assert db.authenticate_user("kontroller", "newctrlpass") is not None

    # 10 perc után felold a rate limiter
    fake_now[0] += 601.0
    r_unblocked = client.post("/api/auth/login", json={"username": "ados", "password": "adopass1"})
    assert r_unblocked.status_code == 200


def test_notifications_admin_rbac_masking_and_mocked_dispatch(tmp_path: Path):
    app, cfg, db = _make_auth_app(tmp_path)
    admin_client = app.test_client()
    user_client = app.test_client()

    admin_client.post("/api/auth/login", json={"username": "admin", "password": "adminpass"})
    user_client.post("/api/auth/login", json={"username": "ados", "password": "adopass1"})

    # Alapértelmezésben az értesítések ki vannak kapcsolva és nem okoznak hibát
    assert cfg.notify_enabled is False
    assert notify_scan_digest(cfg, [])["sent"] is False

    # Nem-admin nem módosíthat értesítéseket és nem indíthat teszt küldést
    assert user_client.put(
        "/api/settings",
        json={"notifications": {"notify_enabled": True, "notify_webhook_url": "https://evil.example/hook"}},
    ).status_code == 403
    assert user_client.post("/api/notifications/test").status_code == 403
    assert user_client.get("/api/state").get_json()["notifications"] is None

    # Admin menti a webhookot és SMTP adatokat -> JSON válaszban maszkolt titkok!
    secret_hook = "https://outlook.office.com/webhook/secret-token-1234567890"
    r_save = admin_client.put(
        "/api/settings",
        json={
            "notifications": {
                "notify_enabled": True,
                "notify_on_scan": True,
                "notify_on_comments": True,
                "notify_min_relevance": 10,
                "notify_webhook_url": secret_hook,
                "smtp_host": "smtp.example.hu",
                "smtp_port": 587,
                "smtp_user": "bot@example.hu",
                "smtp_pass": "super-secret-smtp-pass",
                "notify_emails": "ado@example.hu, ctrl@example.hu",
            }
        },
    )
    assert r_save.status_code == 200
    saved_text = r_save.get_data(as_text=True)
    assert secret_hook not in saved_text
    assert "super-secret-smtp-pass" not in saved_text
    notif_meta = r_save.get_json()["notifications"]
    assert notif_meta["notify_enabled"] is True
    assert notif_meta["has_webhook"] is True
    assert notif_meta["has_smtp_pass"] is True

    # Mockolt Webhook (httpx.MockTransport) és mockolt SMTP
    webhook_requests: list[dict] = []
    sent_emails: list[dict] = []

    def webhook_handler(request: httpx.Request) -> httpx.Response:
        webhook_requests.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, text="1")

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: int = 15):
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def ehlo(self):
            pass

        def has_extn(self, name: str) -> bool:
            return name.lower() == "starttls"

        def starttls(self):
            pass

        def login(self, user: str, pw: str):
            sent_emails.append({"login_user": user})

        def send_message(self, msg):
            sent_emails.append({"subject": msg["Subject"], "to": msg["To"], "body": msg.get_body(preferencelist=("plain",)).get_content()})

    transport = httpx.MockTransport(webhook_handler)
    test_res = send_test_notification(cfg, requester_name="Bálint", transport=transport, smtp_factory=FakeSMTP)
    assert test_res["ok"] is True
    assert set(test_res["channels"]) == {"webhook", "smtp"}
    assert len(webhook_requests) == 1
    assert "Teszt értesítés" in webhook_requests[0]["title"]
    assert any("Teszt értesítés" in str(e.get("subject", "")) for e in sent_emails)

    # Scan digest: új T/ javaslat & magas relevanciájú elem -> értesítés
    ado_clf = TaxClassifier(module="ado")
    ctrl_clf = TaxClassifier(module="kontrolling")
    parl_src = next(s for s in cfg.sources if s.id == "parlament_hu")
    bill_item = classify_multi_module(
        RawCandidate(
            title="T/14001 Egyes adótörvények és a számviteli törvény módosítása",
            url="https://www.parlament.hu/iromanyok/T_14001",
            summary="ÁFA és 2000. évi C. tv. (Szt.) mérleg szabályok.",
        ),
        parl_src,
        ado_clf,
        ctrl_clf,
    )
    assert bill_item is not None
    bill_item.is_new = True
    digest_res = notify_scan_digest(cfg, [bill_item], transport=transport, smtp_factory=FakeSMTP)
    assert digest_res["sent"] is True
    assert digest_res["matched_count"] == 1
    assert "T/14001" in webhook_requests[-1]["text"]

    # Megjegyzés értesítés
    cmt_res = notify_comment(
        cfg,
        {"title": bill_item.title, "url": bill_item.url, "modules": bill_item.modules},
        {"author_name": "Bálint", "body": "Sürgős átnézés szükséges!"},
        transport=transport,
        smtp_factory=FakeSMTP,
    )
    assert cmt_res["sent"] is True
    assert "Sürgős átnézés szükséges!" in webhook_requests[-1]["text"]


def test_api_state_timeframe_days_and_kontrolling_export(tmp_path: Path):
    app, cfg, db = _make_auth_app(tmp_path)
    admin_client = app.test_client()
    admin_client.post("/api/auth/login", json={"username": "admin", "password": "adminpass"})

    ado_clf = TaxClassifier(module="ado")
    ctrl_clf = TaxClassifier(module="kontrolling")
    mnb_src = next(s for s in cfg.sources if s.id == "mnb_hu")
    today = date.today()

    recent_it = classify_multi_module(
        RawCandidate(
            title="MNB alapkamat friss döntés 2026",
            url="https://www.mnb.hu/sajtoszoba/1",
            summary="Jegybanki alapkamat és infláció.",
            published_at=(today - timedelta(days=5)).isoformat(),
        ),
        mnb_src,
        ado_clf,
        ctrl_clf,
    )
    old_it = classify_multi_module(
        RawCandidate(
            title="Régi MNB inflációs jelentés",
            url="https://www.mnb.hu/sajtoszoba/2",
            summary="MNB alapkamat és fogyasztói árindex.",
            published_at=(today - timedelta(days=120)).isoformat(),
        ),
        mnb_src,
        ado_clf,
        ctrl_clf,
    )
    assert recent_it and old_it
    db.upsert_items([recent_it, old_it])

    r_30 = admin_client.get("/api/state", query_string={"module": "kontrolling", "days": "30"})
    assert r_30.status_code == 200
    assert len(r_30.get_json()["items"]) == 1

    r_all = admin_client.get("/api/state", query_string={"module": "kontrolling"})
    assert len(r_all.get_json()["items"]) == 2

    # Kontrolling CSV / HTML export
    r_csv = admin_client.get("/api/export/csv", query_string={"module": "kontrolling", "days": "30"})
    assert r_csv.status_code == 200
    csv_text = r_csv.data.decode("utf-8-sig")
    assert "MNB alapkamat friss" in csv_text
    assert "Régi MNB" not in csv_text

    r_html = admin_client.get("/api/export/html", query_string={"module": "kontrolling"})
    assert "Kontrolling Agent" in r_html.data.decode("utf-8")

    # Kontrolling egyéni kulcsszó mentése külön marad az Adó egyéni kulcsszavaktól
    admin_client.put("/api/settings", json={"module": "kontrolling", "custom_keywords": ["fedezeti számítás"]})
    assert cfg.controlling_custom_keywords == ["fedezeti számítás"]
    assert cfg.custom_keywords == []


def test_digest_now_endpoint_rbac_and_real_format(tmp_path: Path, monkeypatch):
    app, cfg, db = _make_auth_app(tmp_path)
    admin_client = app.test_client()
    user_client = app.test_client()

    admin_client.post("/api/auth/login", json={"username": "admin", "password": "adminpass"})
    user_client.post("/api/auth/login", json={"username": "ados", "password": "adopass1"})

    # Nem admin -> 403
    assert user_client.post("/api/notifications/digest-now", json={"days": 30}).status_code == 403

    # Nincs csatorna beállítva -> 400, sem webhook, sem SMTP hívás nem történik
    r_no_channel = admin_client.post("/api/notifications/digest-now", json={"days": 30})
    assert r_no_channel.status_code == 400
    assert "értesítési csatorna" in r_no_channel.get_json()["message"]

    # Friss tétel tárolása mindkét modulra szűrt forrásból
    mnb_src = next(s for s in cfg.sources if s.id == "mnb_hu")
    ado_clf = TaxClassifier(module="ado")
    ctrl_clf = TaxClassifier(module="kontrolling")
    sample = classify_multi_module(
        RawCandidate(
            title="MNB alapkamat friss döntés 2026",
            url="https://www.mnb.hu/sajtoszoba/77",
            summary="Jegybanki alapkamat és infláció.",
            published_at=date.today().isoformat(),
        ),
        mnb_src,
        ado_clf,
        ctrl_clf,
    )
    assert sample is not None
    db.upsert_items([sample])

    # A végpont átadja a tételeket a notifiernek (monkeypatchelt), 200 + sent
    captured: dict = {}

    def fake_notify_digest_now(config, items, requester_name="", **kwargs):
        captured["items"] = list(items)
        captured["requester"] = requester_name
        return {
            "sent": True,
            "channels": ["smtp"],
            "errors": [],
            "matched_count": len(items),
            "message": f"Kézi összefoglaló elküldve ({len(items)} tétel, smtp).",
        }

    monkeypatch.setattr("ado_agent.web.server.notify_digest_now", fake_notify_digest_now)
    r_ok = admin_client.post("/api/notifications/digest-now", json={"days": 90})
    assert r_ok.status_code == 200
    assert r_ok.get_json()["sent"] is True
    assert captured["items"], "A végpontnak át kell adnia a tárolt tételeket"
    assert any("MNB alapkamat" in it.title for it in captured["items"])
    assert captured["requester"] == "Admin"

    # Éles formátum: a notify_digest_now notify_enabled nélkül is küld, ha van csatorna (mockolt webhook)
    monkeypatch.setattr("ado_agent.web.server.notify_digest_now", notify_digest_now)
    webhook_payloads: list[dict] = []

    def webhook_handler(request: httpx.Request) -> httpx.Response:
        webhook_payloads.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, text="ok")

    assert cfg.notify_enabled is False  # kézi küldés explicit admin akció, nem kell a master kapcsoló
    cfg.notify_webhook_url = "https://hooks.slack.com/services/T000/B000/XXXX"
    res = notify_digest_now(
        cfg,
        captured["items"],
        transport=httpx.MockTransport(webhook_handler),
        requester_name="Admin",
    )
    assert res["sent"] is True
    assert res["matched_count"] == len(captured["items"])
    assert webhook_payloads
    assert "kézi összefoglaló" in webhook_payloads[0].get("text", "")
    assert "MNB alapkamat" in webhook_payloads[0].get("text", "")

    # Üres tétellistával nem küld, de kezelhető üzenetet ad
    res_empty = notify_digest_now(cfg, [], transport=httpx.MockTransport(webhook_handler))
    assert res_empty["sent"] is False
    assert res_empty["matched_count"] == 0
