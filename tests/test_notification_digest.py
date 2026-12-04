"""Modul-szűrt címzés és szép HTML e-mail tesztek."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from ado_agent.classifier import TaxClassifier, classify_multi_module
from ado_agent.config import AppConfig, get_default_sources
from ado_agent.models import RawCandidate, normalize_email
from ado_agent.notifier import (
    MODULE_THEMES,
    notify_comment,
    notify_digest_now,
    notify_scan_digest,
    send_test_notification,
)
from ado_agent.storage import Database
from ado_agent.web.server import create_app


class FakeSMTP:
    """Egyszerű SMTP helyettesítő: rögzíti a címzetteket és a HTML törzset."""

    sent: list[dict] = []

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
        pass

    def send_message(self, msg):
        FakeSMTP.sent.append(
            {
                "to": msg["To"],
                "subject": msg["Subject"],
                "plain": msg.get_body(preferencelist=("plain",)).get_content(),
                "html": msg.get_body(preferencelist=("html",)).get_content(),
            }
        )


def _cfg(tmp_path: Path) -> AppConfig:
    cfg = AppConfig(data_dir=tmp_path, sources=get_default_sources())
    cfg.notify_enabled = True
    cfg.notify_on_scan = True
    cfg.notify_on_comments = True
    cfg.notify_webhook_url = ""
    cfg.smtp_host = "smtp.gmail.com"
    cfg.smtp_port = 587
    cfg.smtp_user = "bot@ceg.hu"
    cfg.smtp_pass = "titok"
    cfg.smtp_from = ""
    cfg.notify_emails = []
    return cfg


def _items(cfg: AppConfig):
    ado_clf = TaxClassifier(module="ado")
    ctrl_clf = TaxClassifier(module="kontrolling")
    mnb = next(s for s in cfg.sources if s.id == "mnb_hu")  # kontrolling forrás
    parl = next(s for s in cfg.sources if s.id == "parlament_hu")  # ado forrás

    ctrl = classify_multi_module(
        RawCandidate(
            title="MNB alapkamat döntés – fedezeti számítás",
            url="https://www.mnb.hu/a",
            summary="Jegybanki alapkamat, likviditás, fedezeti számítás.",
            published_at=date.today().isoformat(),
        ),
        mnb,
        ado_clf,
        ctrl_clf,
    )
    ado = classify_multi_module(
        RawCandidate(
            title="T/15002 ÁFA törvény módosítása",
            url="https://www.parlament.hu/b",
            summary="ÁFA mérték és adózási szabályok változása.",
            published_at=date.today().isoformat(),
        ),
        parl,
        ado_clf,
        ctrl_clf,
    )
    for it in (ctrl, ado):
        if it:
            it.is_new = True
    return [x for x in (ctrl, ado) if x is not None]


def test_normalize_email():
    assert normalize_email("  Anna@Ceg.HU ") == "anna@ceg.hu"
    assert normalize_email("") == ""
    with pytest.raises(ValueError):
        normalize_email("nincs-kukac")
    with pytest.raises(ValueError):
        normalize_email("a@b")  # nincs pont a domainben


def test_user_email_column_and_api(tmp_path: Path):
    cfg = AppConfig(data_dir=tmp_path, sources=get_default_sources())
    db = Database(cfg.db_path)
    db.create_user("admin", "adminpass", "Admin", is_admin=True, allowed_modules=["ado", "kontrolling"])
    db.create_user("ados", "adopass1", "Adó User", is_admin=False, allowed_modules=["ado"], email="ado@ceg.hu")
    app = create_app(cfg, db, auth_enabled=True)
    app.config["TESTING"] = True
    client = app.test_client()
    client.post("/api/auth/login", json={"username": "admin", "password": "adminpass"})

    users = {u["username"]: u for u in client.get("/api/users").get_json()["users"]}
    assert users["ados"]["email"] == "ado@ceg.hu"

    # E-mail szerkesztés PATCH-csel
    r = client.patch(f"/api/users/{users['ados']['id']}", json={"email": "uj@ceg.hu"})
    assert r.status_code == 200 and r.get_json()["user"]["email"] == "uj@ceg.hu"

    # Érvénytelen e-mail -> 400
    r_bad = client.patch(f"/api/users/{users['ados']['id']}", json={"email": "hibas"})
    assert r_bad.status_code == 400

    # Modul + e-mail együtt
    r_both = client.patch(
        f"/api/users/{users['ados']['id']}",
        json={"email": "ado@ceg.hu", "allowed_modules": ["ado", "kontrolling"]},
    )
    assert r_both.status_code == 200
    assert r_both.get_json()["user"]["allowed_modules"] == ["ado", "kontrolling"]

    # Új felhasználó e-mail címmel
    r_new = client.post(
        "/api/users",
        json={
            "username": "ujuser",
            "password": "pass1234",
            "display_name": "Új User",
            "email": "ujuser@ceg.hu",
            "allowed_modules": ["kontrolling"],
        },
    )
    assert r_new.status_code == 201
    assert r_new.get_json()["user"]["email"] == "ujuser@ceg.hu"


def test_digest_is_module_scoped_per_recipient(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    items = _items(cfg)
    assert len(items) == 2

    recipients = [
        {"email": "ado@ceg.hu", "allowed_modules": ["ado"]},
        {"email": "ctrl@ceg.hu", "allowed_modules": ["kontrolling"]},
        {"email": "admin@ceg.hu", "allowed_modules": ["ado", "kontrolling"]},
    ]
    res = notify_digest_now(
        cfg, items, user_recipients=recipients, smtp_factory=FakeSMTP, requester_name="Bálint"
    )
    assert res["sent"] is True
    assert sorted(res["recipients"]) == sorted(["ado@ceg.hu", "admin@ceg.hu", "ctrl@ceg.hu"])

    by_to = {m["to"]: m for m in FakeSMTP.sent}
    # Adó-s címzett: csak az ÁFA tétel, zöld fejléc, nincs MNB
    ado_mail = by_to["ado@ceg.hu"]
    assert "ÁFA" in ado_mail["plain"] and "MNB" not in ado_mail["plain"]
    assert MODULE_THEMES["ado"]["primary"] in ado_mail["html"]
    assert "ADÓ Agent" in ado_mail["subject"]
    assert "Kontrolling" not in ado_mail["subject"]

    # Kontrolling címzett: csak az MNB tétel, kék fejléc
    ctrl_mail = by_to["ctrl@ceg.hu"]
    assert "MNB" in ctrl_mail["plain"] and "ÁFA" not in ctrl_mail["plain"]
    assert MODULE_THEMES["kontrolling"]["primary"] in ctrl_mail["html"]
    assert "Kontrolling Agent" in ctrl_mail["subject"]

    # Admin: mindkettő
    admin_mail = by_to["admin@ceg.hu"]
    assert "ÁFA" in admin_mail["plain"] and "MNB" in admin_mail["plain"]
    assert "ADÓ & Kontrolling Agent" in admin_mail["subject"]

    # A HTML nem nyers szöveg: táblázatos, márkaszínes, lábléccel
    assert "<!DOCTYPE html>" in admin_mail["html"]
    assert "border-left:4px solid" in admin_mail["html"]
    assert "kézi összefoglaló" in admin_mail["html"]
    # Admin (mindkét modul) nézet: zöld→kék színátmenetes felső sáv
    assert "linear-gradient(90deg,#15803d 0%,#2563eb 100%)" in admin_mail["html"]
    # Egy modulos nézet: tömör márkaszín sáv, nincs színátmenet
    assert "linear-gradient" not in ado_mail["html"]


def test_scan_digest_and_test_mail_are_styled_and_scoped(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    items = _items(cfg)
    recipients = [
        {"email": "ado@ceg.hu", "allowed_modules": ["ado"]},
        {"email": "ctrl@ceg.hu", "allowed_modules": ["kontrolling"]},
    ]
    res = notify_scan_digest(cfg, items, smtp_factory=FakeSMTP, user_recipients=recipients)
    assert res["sent"] is True
    assert len(FakeSMTP.sent) == 2

    FakeSMTP.sent = []
    t = send_test_notification(cfg, requester_name="Bálint", smtp_factory=FakeSMTP, user_recipients=recipients)
    assert t["sent"] is True
    # Csapatpostafiók hiányában a felhasználói címekre megy a teszt
    assert FakeSMTP.sent and "ado@ceg.hu" in FakeSMTP.sent[0]["to"]
    assert "<!DOCTYPE html>" in FakeSMTP.sent[0]["html"]

    # Ha van csapatpostafiók, a teszt csak oda megy
    FakeSMTP.sent = []
    cfg.notify_emails = ["csapat@ceg.hu"]
    send_test_notification(cfg, smtp_factory=FakeSMTP, user_recipients=recipients)
    assert FakeSMTP.sent[0]["to"] == "csapat@ceg.hu"


def test_comment_notification_only_relevant_module(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    items = _items(cfg)
    ctrl_item = next(i for i in items if "MNB" in i.title)
    recipients = [
        {"email": "ado@ceg.hu", "allowed_modules": ["ado"]},
        {"email": "ctrl@ceg.hu", "allowed_modules": ["kontrolling"]},
    ]
    res = notify_comment(
        cfg,
        {"title": ctrl_item.title, "url": ctrl_item.url, "modules": ctrl_item.modules},
        {"author_name": "Bálint", "body": "Sürgős egyeztetés kell!"},
        smtp_factory=FakeSMTP,
        user_recipients=recipients,
    )
    assert res["sent"] is True
    assert len(FakeSMTP.sent) == 1
    assert FakeSMTP.sent[0]["to"] == "ctrl@ceg.hu"
    assert "Sürgős egyeztetés kell!" in FakeSMTP.sent[0]["html"]
    assert MODULE_THEMES["kontrolling"]["primary"] in FakeSMTP.sent[0]["html"]


def test_env_users_with_multiple_modules_and_email(tmp_path: Path):
    """ADO_USERS: a modul-lista vesszős, a felhasználókat pontosvessző választja el."""
    cfg = AppConfig(data_dir=tmp_path, sources=get_default_sources())
    db = Database(cfg.db_path)
    created = db.ensure_users_from_env(
        "balint:Titok123:Papp Bálint:admin:ado,kontrolling:balint@ceg.hu;"
        "anna:Titok456:Kiss Anna:user:kontrolling:anna@ceg.hu"
    )
    assert created == 2
    users = {u["username"]: u for u in db.list_users()}
    assert users["balint"]["allowed_modules"] == ["ado", "kontrolling"]
    assert users["balint"]["email"] == "balint@ceg.hu"
    assert users["anna"]["allowed_modules"] == ["kontrolling"]
    assert users["anna"]["email"] == "anna@ceg.hu"
