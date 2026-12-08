"""EU-s (nemzetközi) javaslatok külön kezelése + napi e-mail kvóta."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ado_agent.classifier import TaxClassifier, classify_multi_module
from ado_agent.config import AppConfig, get_default_sources
from ado_agent.models import LegislativeItem, RawCandidate
from ado_agent.notifier import notify_digest_now, notify_scan_digest, split_eu_candidates
from ado_agent.storage import Database


class FakeSMTP:
    sent: list[dict] = []

    def __init__(self, host: str, port: int, timeout: int = 15):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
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
    cfg.smtp_host = "smtp.gmail.com"
    cfg.smtp_port = 587
    cfg.smtp_user = "bot@ceg.hu"
    cfg.smtp_pass = "titok"
    cfg.notify_emails = ["csapat@ceg.hu"]
    return cfg


def _make(cfg: AppConfig, title: str, url: str, summary: str, source_id: str, is_new=True):
    src = next(s for s in cfg.sources if s.id == source_id)
    item = classify_multi_module(
        RawCandidate(
            title=title,
            url=url,
            summary=summary,
            published_at=date.today().isoformat(),
        ),
        src,
        TaxClassifier(module="ado"),
        TaxClassifier(module="kontrolling"),
    )
    assert item is not None, f"nem lett releváns: {title}"
    item.is_new = is_new
    item.summary = summary
    return item


def _hu_item(cfg: AppConfig, title="T/15002 ÁFA törvény módosítása"):
    return _make(cfg, title, "https://parlament.hu/x", "ÁFA mérték és adózási szabályok.", "parlament_hu")


def _eu_item(cfg: AppConfig, title="COM(2026) 12 – Tanácsi irányelv az áfáról"):
    return _make(
        cfg,
        title,
        "https://eur-lex.europa.eu/x",
        "European Commission proposal for a Council Directive on VAT rules.",
        "eur_lex_eu",
    )


def test_eu_items_are_flagged_and_split():
    import tempfile

    cfg = _cfg(Path(tempfile.mkdtemp()))
    hu = _hu_item(cfg)
    eu = _eu_item(cfg)
    assert hu.jurisdiction == "HU"
    assert eu.jurisdiction == "EU"

    eff = cfg.get_effective_notification_settings()
    assert eff["notify_eu_enabled"] is True
    assert eff["notify_eu_mode"] == "summary"

    hu_alerts, eu_alerts, hidden = split_eu_candidates([hu, eu], eff)
    assert [x.title for x in hu_alerts] == [hu.title]
    assert [x.title for x in eu_alerts] == [eu.title]
    assert hidden == 0


def test_scan_digest_is_silent_when_only_eu_found(tmp_path: Path):
    """A fő panasz: EU-s javaslat önmagában NE generáljon levelet."""
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    eu = _eu_item(cfg)
    res = notify_scan_digest(cfg, [eu], smtp_factory=FakeSMTP)
    assert res["sent"] is False
    assert res["matched_count"] == 0
    assert res["skipped_reason"] == "csak-eu"
    assert FakeSMTP.sent == []


def test_scan_digest_appends_eu_block_to_hu_mail(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    hu, eu = _hu_item(cfg), _eu_item(cfg)
    res = notify_scan_digest(cfg, [hu, eu], smtp_factory=FakeSMTP)
    assert res["sent"] is True
    assert res["matched_count"] == 1  # csak a magyar tétel számít kiemeltnek
    assert FakeSMTP.sent and "kiemelt" in FakeSMTP.sent[0]["subject"]
    html = FakeSMTP.sent[0]["html"]
    assert "EU / nemzetközi javaslatok" in html
    assert "COM(2026) 12" in html
    assert "Nemzetközi kitekintés" in html
    # Az EU blokk a magyar kártyák UTÁN jön
    assert html.index("ÁFA") < html.index("COM(2026) 12")


def test_eu_can_be_disabled_entirely(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    cfg.notify_eu_enabled = False
    hu, eu = _hu_item(cfg), _eu_item(cfg)
    notify_scan_digest(cfg, [hu, eu], smtp_factory=FakeSMTP)
    assert FakeSMTP.sent
    assert "COM(2026) 12" not in FakeSMTP.sent[0]["html"]
    assert "EU / nemzetközi" not in FakeSMTP.sent[0]["html"]


def test_eu_mode_off_and_full(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    hu, eu = _hu_item(cfg), _eu_item(cfg)

    cfg.notify_eu_mode = "off"
    notify_scan_digest(cfg, [hu, eu], smtp_factory=FakeSMTP)
    assert "COM(2026) 12" not in FakeSMTP.sent[-1]["html"]

    cfg.notify_eu_mode = "full"
    notify_scan_digest(cfg, [hu, eu], smtp_factory=FakeSMTP)
    html = FakeSMTP.sent[-1]["html"]
    assert "COM(2026) 12" in html
    # teljes kártya: bal oldali színcsík
    assert "border-left:4px solid" in html


def test_eu_max_per_mail_caps_block(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    cfg.notify_eu_max_per_mail = 2
    hu = _hu_item(cfg)
    eu_items = [
        _eu_item(cfg, f"COM(2026) {i} – EU irányelv javaslat az áfáról") for i in range(1, 6)
    ]
    res = notify_scan_digest(cfg, [hu, *eu_items], smtp_factory=FakeSMTP)
    assert res["eu_count"] == 2
    assert res["eu_hidden"] == 3
    html = FakeSMTP.sent[0]["html"]
    assert "és további 3 EU javaslat" in html


def test_eu_min_relevance_is_independent(tmp_path: Path):
    cfg = _cfg(tmp_path)
    eu = _eu_item(cfg)
    eff = cfg.get_effective_notification_settings()
    _, eu_alerts, _ = split_eu_candidates([eu], eff)
    assert len(eu_alerts) == 1

    cfg.notify_eu_min_relevance = int(eu.relevance_score) + 5
    eff2 = cfg.get_effective_notification_settings()
    _, eu_alerts2, _ = split_eu_candidates([eu], eff2)
    assert eu_alerts2 == []


def test_daily_email_quota_blocks_sending(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    cfg.notify_max_emails_per_day = 1  # naponta 1 levél (nem 1 címzett)
    db = Database(cfg.db_path)
    db.create_user("admin", "pass1234", "Admin", is_admin=True, email="admin@ceg.hu")
    recipients = [{"email": f"u{i}@ceg.hu", "allowed_modules": ["ado"]} for i in range(3)]
    hu = _hu_item(cfg)

    res = notify_scan_digest(
        cfg,
        [hu],
        smtp_factory=FakeSMTP,
        user_recipients=recipients,
        send_log=lambda c: db.try_reserve_email_slots("2026-12-04", c, 1),
        release_log=lambda c: db.release_email_slots("2026-12-04", c),
    )
    assert res["sent"] is True
    # A globális csapatpostafiók az első levél; a felhasználói kör már nem fér bele
    assert FakeSMTP.sent and FakeSMTP.sent[0]["to"] == "csapat@ceg.hu"
    assert db.emails_sent_on("2026-12-04") == 1

    # A nap hátralévő részében már nem megy ki levél
    FakeSMTP.sent = []
    res2 = notify_scan_digest(
        cfg,
        [hu],
        smtp_factory=FakeSMTP,
        user_recipients=recipients,
        send_log=lambda c: db.try_reserve_email_slots("2026-12-04", c, 1),
        release_log=lambda c: db.release_email_slots("2026-12-04", c),
    )
    assert FakeSMTP.sent == []
    assert res2["sent"] is False

    # Másnap újra mehet
    FakeSMTP.sent = []
    res3 = notify_scan_digest(
        cfg,
        [hu],
        smtp_factory=FakeSMTP,
        user_recipients=recipients,
        send_log=lambda c: db.try_reserve_email_slots("2026-12-05", c, 1),
        release_log=lambda c: db.release_email_slots("2026-12-05", c),
    )
    assert res3["sent"] is True and len(FakeSMTP.sent) == 1


def test_failed_send_releases_reserved_slots(tmp_path: Path):
    cfg = _cfg(tmp_path)
    db = Database(cfg.db_path)
    cfg.smtp_host = "smtp.gmail.com"

    class BrokenSMTP(FakeSMTP):
        def send_message(self, msg):
            raise RuntimeError("smtp down")

    hu = _hu_item(cfg)
    res = notify_scan_digest(
        cfg,
        [hu],
        smtp_factory=BrokenSMTP,
        user_recipients=[{"email": "a@ceg.hu", "allowed_modules": ["ado"]}],
        send_log=lambda c: db.try_reserve_email_slots("2026-12-04", c, 5),
        release_log=lambda c: db.release_email_slots("2026-12-04", c),
    )
    assert res["sent"] is False
    # A lefoglalt helyek visszajárnak, hogy egy hiba ne égesse el a napi keretet
    assert db.emails_sent_on("2026-12-04") == 0


def test_digest_now_splits_eu_from_hu(tmp_path: Path):
    FakeSMTP.sent = []
    cfg = _cfg(tmp_path)
    hu, eu = _hu_item(cfg), _eu_item(cfg)
    res = notify_digest_now(
        cfg,
        [hu, eu],
        smtp_factory=FakeSMTP,
        user_recipients=[{"email": "a@ceg.hu", "allowed_modules": ["ado"]}],
        requester_name="Bálint",
    )
    assert res["sent"] is True
    assert res["matched_count"] == 1  # magyar kiemeltek
    assert res["eu_count"] == 1
    mail = FakeSMTP.sent[0]
    assert "kiemelt" in mail["subject"]  # a tárgy a magyar kiemeltekre épül
    assert "COM(2026) 12" in mail["html"]
    assert "EU / nemzetközi javaslatok" in mail["html"]
