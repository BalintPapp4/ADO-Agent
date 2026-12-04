"""Értesítési motor (MS Teams / Slack / JSON Webhook és opcionális SMTP e-mail összefoglaló)."""

from __future__ import annotations

import html
import smtplib
from email.message import EmailMessage
from typing import Any, Callable

import httpx

from .config import AppConfig
from .models import LegislativeItem


def _module_labels(modules: list[str] | None) -> str:
    mods = modules or ["ado"]
    labels = []
    if "ado" in mods:
        labels.append("Adó")
    if "kontrolling" in mods:
        labels.append("Kontrolling")
    return " / ".join(labels) or "Adó"


def _build_webhook_payload(
    title: str,
    text_lines: list[str],
    html_facts: list[tuple[str, str]] | None = None,
    webhook_url: str = "",
    theme_color: str = "059669",
    extra_items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    url_low = (webhook_url or "").lower()
    plain_text = f"**{title}**\n" + "\n".join(text_lines)

    if "hooks.slack.com" in url_low:
        return {"text": plain_text}

    if "logic.azure.com" in url_low or "powerplatform.com" in url_low:
        body: list[dict[str, Any]] = [
            {
                "type": "TextBlock",
                "size": "Medium",
                "weight": "Bolder",
                "text": title,
            }
        ]
        for line in text_lines[:15]:
            body.append({"type": "TextBlock", "wrap": True, "text": line})
        return {
            "type": "message",
            "attachments": [
                {
                    "contentType": "application/vnd.microsoft.card.adaptive",
                    "contentUrl": None,
                    "content": {
                        "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
                        "type": "AdaptiveCard",
                        "version": "1.2",
                        "body": body,
                    },
                }
            ],
        }

    payload: dict[str, Any] = {
        "@type": "MessageCard",
        "@context": "http://schema.org/extensions",
        "themeColor": theme_color,
        "summary": title,
        "title": title,
        "text": "\n\n".join(text_lines),
    }
    if html_facts:
        payload["sections"] = [
            {
                "facts": [{"name": k, "value": v} for k, v in html_facts],
            }
        ]
    if extra_items:
        payload["items"] = extra_items
    return payload


def _send_webhook(
    webhook_url: str,
    payload: dict[str, Any],
    transport: httpx.BaseTransport | None = None,
) -> None:
    kwargs: dict[str, Any] = {"timeout": 12.0}
    if transport is not None:
        kwargs["transport"] = transport
    with httpx.Client(**kwargs) as client:
        resp = client.post(webhook_url, json=payload)
        resp.raise_for_status()


def _send_smtp(
    smtp_host: str,
    smtp_port: int,
    smtp_user: str,
    smtp_pass: str,
    smtp_from: str,
    recipients: list[str],
    subject: str,
    text_body: str,
    html_body: str,
    smtp_factory: Callable[..., Any] | None = None,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = smtp_from
    msg["To"] = ", ".join(recipients)
    msg.set_content(text_body, subtype="plain", charset="utf-8")
    msg.add_alternative(html_body, subtype="html", charset="utf-8")

    port = int(smtp_port or 587)
    if smtp_factory is not None:
        with smtp_factory(smtp_host, port, timeout=15) as server:
            if hasattr(server, "ehlo"):
                server.ehlo()
            if port != 465 and hasattr(server, "has_extn") and server.has_extn("starttls"):
                server.starttls()
                server.ehlo()
            if smtp_user and smtp_pass and hasattr(server, "login"):
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return

    if port == 465:
        with smtplib.SMTP_SSL(smtp_host, port, timeout=15) as server:
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, port, timeout=15) as server:
            server.ehlo()
            if server.has_extn("starttls"):
                server.starttls()
                server.ehlo()
            if smtp_user and smtp_pass:
                server.login(smtp_user, smtp_pass)
            server.send_message(msg)


def _dispatch_channels(
    eff: dict[str, Any],
    subject: str,
    text_lines: list[str],
    html_body: str,
    facts: list[tuple[str, str]] | None = None,
    extra_items: list[dict[str, Any]] | None = None,
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    channels: list[str] = []
    errors: list[str] = []

    webhook_url = eff.get("webhook_url", "").strip()
    if webhook_url:
        try:
            payload = _build_webhook_payload(
                title=subject,
                text_lines=text_lines,
                html_facts=facts,
                webhook_url=webhook_url,
                extra_items=extra_items,
            )
            _send_webhook(webhook_url, payload, transport=transport)
            channels.append("webhook")
        except Exception as exc:
            errors.append(f"Webhook küldési hiba: {exc.__class__.__name__}")

    smtp_host = eff.get("smtp_host", "").strip()
    recipients = eff.get("notify_emails") or []
    if smtp_host and recipients:
        try:
            _send_smtp(
                smtp_host=smtp_host,
                smtp_port=int(eff.get("smtp_port", 587) or 587),
                smtp_user=eff.get("smtp_user", ""),
                smtp_pass=eff.get("smtp_pass", ""),
                smtp_from=eff.get("smtp_from") or eff.get("smtp_user") or "ado-agent@localhost",
                recipients=list(recipients),
                subject=subject,
                text_body="\n".join([subject, "", *text_lines]),
                html_body=html_body,
                smtp_factory=smtp_factory,
            )
            channels.append("smtp")
        except Exception as exc:
            errors.append(f"SMTP küldési hiba: {exc.__class__.__name__}")

    return {
        "sent": bool(channels),
        "channels": channels,
        "errors": errors,
    }


def select_alert_items(
    items: list[LegislativeItem],
    min_relevance: int = 12,
) -> list[LegislativeItem]:
    """Kiválasztja az új T/ javaslatokat és a magas relevanciájú új/frissült találatokat."""
    alerts: list[LegislativeItem] = []
    for it in items:
        if not (it.is_new or it.is_updated):
            continue
        is_new_bill = bool(it.is_bill and it.is_new)
        is_high_rel = int(it.relevance_score) >= int(min_relevance)
        if is_new_bill or is_high_rel:
            alerts.append(it)
    alerts.sort(
        key=lambda x: (
            1 if (x.is_bill and x.is_new) else 0,
            1 if x.is_new else 0,
            x.relevance_score,
        ),
        reverse=True,
    )
    return alerts



def _render_digest_body(
    alerts: list[LegislativeItem],
    subject: str,
) -> tuple[list[str], str, list[tuple[str, str]], list[dict[str, Any]]]:
    """Közös szöveg/HTML/tény/pontszám-blokk építése az összefoglalóhoz (scan digest és kézi küldés)."""
    bills_count = sum(1 for x in alerts if x.is_bill and x.is_new)
    new_cnt = sum(1 for x in alerts if x.is_new)
    upd_cnt = sum(1 for x in alerts if x.is_updated)

    text_lines: list[str] = [
        f"Összesen {len(alerts)} értesítésköteles tétel (ebből {bills_count} új T/ javaslat):"
    ]
    html_rows: list[str] = []
    extra_items: list[dict[str, Any]] = []

    for it in alerts[:12]:
        state = "ÚJ" if it.is_new else "FRISSÜLT"
        mod_lbl = _module_labels(it.modules)
        bill_tag = " [T/ javaslat]" if it.is_bill else ""
        ref_str = f" ({it.document_ref})" if it.document_ref else ""
        eff_str = f" • Hatály: {it.effective_date}" if it.effective_date else ""
        text_lines.append(
            f"- [{state}] [{mod_lbl}]{bill_tag} {it.title}{ref_str} — Relevancia: {it.relevance_score}{eff_str} | {it.url}"
        )
        html_rows.append(
            f"<li><strong>[{html.escape(state)}] [{html.escape(mod_lbl)}]{html.escape(bill_tag)}</strong> "
            f"<a href=\"{html.escape(it.url)}\">{html.escape(it.title)}</a>"
            f"{html.escape(ref_str)} — Pontszám: {int(it.relevance_score)}{html.escape(eff_str)}</li>"
        )
        extra_items.append(
            {
                "title": it.title,
                "url": it.url,
                "modules": it.modules,
                "document_ref": it.document_ref,
                "relevance_score": it.relevance_score,
                "is_bill": it.is_bill,
                "is_new": it.is_new,
                "is_updated": it.is_updated,
            }
        )

    if len(alerts) > 12:
        text_lines.append(f"... és további {len(alerts) - 12} tétel az alkalmazásban.")

    html_body = (
        f"<html><body style='font-family:sans-serif;color:#0f172a'>"
        f"<h2>{html.escape(subject)}</h2>"
        f"<p>Új T/ javaslatok: <strong>{bills_count}</strong></p>"
        f"<ul>{''.join(html_rows)}</ul>"
        f"</body></html>"
    )
    facts = [
        ("Kiemelt találatok", str(len(alerts))),
        ("Új T/ javaslatok", str(bills_count)),
        ("Új / frissült", f"{new_cnt} / {upd_cnt}"),
    ]
    return text_lines, html_body, facts, extra_items

def notify_scan_digest(
    config: AppConfig,
    items: list[LegislativeItem],
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Ellenőrzés utáni magyar nyelvű összefoglaló értesítés küldése, ha engedélyezve van."""
    eff = config.get_effective_notification_settings()
    if not eff["notify_enabled"] or not eff["notify_on_scan"]:
        return {"sent": False, "channels": [], "errors": [], "matched_count": 0}
    if not eff["webhook_url"] and not (eff["smtp_host"] and eff["notify_emails"]):
        return {"sent": False, "channels": [], "errors": [], "matched_count": 0}

    alerts = select_alert_items(items, min_relevance=eff["notify_min_relevance"])
    if not alerts:
        return {"sent": False, "channels": [], "errors": [], "matched_count": 0}

    new_cnt = sum(1 for x in alerts if x.is_new)
    upd_cnt = sum(1 for x in alerts if x.is_updated)
    subject = f"ADÓ & Kontrolling Agent — {len(alerts)} kiemelt változás ({new_cnt} új, {upd_cnt} frissült)"
    text_lines, html_body, facts, extra_items = _render_digest_body(alerts, subject)

    res = _dispatch_channels(
        eff=eff,
        subject=subject,
        text_lines=text_lines,
        html_body=html_body,
        facts=facts,
        extra_items=extra_items,
        transport=transport,
        smtp_factory=smtp_factory,
    )
    res["matched_count"] = len(alerts)
    return res

def notify_digest_now(
    config: AppConfig,
    items: list[LegislativeItem],
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
    requester_name: str = "",
) -> dict[str, Any]:
    """Kézi összefoglaló küldése az éles digest formátumában (admin gomb a Beállításokból).

    Szándékosan NEM függ a notify_enabled / notify_on_scan kapcsolótól (explicit admin akció,
    mint a teszt értesítés), de legalább egy csatorna beállítva kell legyen
    (webhook URL vagy SMTP szerver + címzettek). A kapott tételeket relevancia szerint
    sorba rendezi és legfeljebb 12-et küld. Nem érinti az is_new / is_updated jelzéseket.
    """
    eff = config.get_effective_notification_settings()
    has_webhook = bool(eff["webhook_url"])
    has_smtp = bool(eff["smtp_host"] and eff["notify_emails"])
    if not has_webhook and not has_smtp:
        return {
            "sent": False,
            "channels": [],
            "errors": ["Nincs beállított értesítési csatorna (Webhook URL vagy SMTP)."],
            "matched_count": 0,
            "message": "Nincs beállított értesítési csatorna (Webhook URL vagy SMTP).",
        }

    chosen = sorted(
        items,
        key=lambda x: (
            1 if (x.is_bill and x.is_new) else 0,
            1 if x.is_new else 0,
            int(x.relevance_score or 0),
        ),
        reverse=True,
    )[:12]
    if not chosen:
        return {
            "sent": False,
            "channels": [],
            "errors": ["Nincs tétel a kiválasztott időszakban."],
            "matched_count": 0,
            "message": "Nincs tétel a kiválasztott időszakban.",
        }

    who = (requester_name or "Admin").strip() or "Admin"
    new_cnt = sum(1 for x in chosen if x.is_new)
    upd_cnt = sum(1 for x in chosen if x.is_updated)
    subject = f"ADÓ & Kontrolling Agent — {len(chosen)} kiemelt tétel (kézi összefoglaló, {who})"
    text_lines, html_body, facts, extra_items = _render_digest_body(chosen, subject)
    facts = [*facts, ("Küldő", who)]

    res = _dispatch_channels(
        eff=eff,
        subject=subject,
        text_lines=text_lines,
        html_body=html_body,
        facts=facts,
        extra_items=extra_items,
        transport=transport,
        smtp_factory=smtp_factory,
    )
    res["matched_count"] = len(chosen)
    if res["sent"] and not res["errors"]:
        res["message"] = f"Kézi összefoglaló elküldve ({len(chosen)} tétel, {', '.join(res['channels'])})."
    elif res["sent"]:
        res["message"] = f"Részleges siker ({', '.join(res['channels'])}), hiba: {'; '.join(res['errors'])}"
    else:
        res["message"] = "; ".join(res["errors"]) or "Az összefoglaló küldése sikertelen."
    return res


def notify_comment(
    config: AppConfig,
    item_info: dict[str, Any],
    comment: dict[str, Any],
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Csoportos megjegyzés értesítés (opcionális, ha engedélyezve van)."""
    eff = config.get_effective_notification_settings()
    if not eff["notify_enabled"] or not eff["notify_on_comments"]:
        return {"sent": False, "channels": [], "errors": []}
    if not eff["webhook_url"] and not (eff["smtp_host"] and eff["notify_emails"]):
        return {"sent": False, "channels": [], "errors": []}

    author = comment.get("author_name") or "Felhasználó"
    body = (comment.get("body") or "").strip()
    item_title = item_info.get("title") or item_info.get("item_key") or "Jogszabály"
    item_url = item_info.get("url") or ""
    mod_lbl = _module_labels(item_info.get("modules"))

    subject = f"[{mod_lbl}] Új megjegyzés: {author}"
    text_lines = [
        f"Szerző: {author}",
        f"Tétel: {item_title}",
        f"Megjegyzés: {body[:350]}",
    ]
    if item_url:
        text_lines.append(f"Hivatkozás: {item_url}")

    html_body = (
        f"<html><body style='font-family:sans-serif;color:#0f172a'>"
        f"<h3>{html.escape(subject)}</h3>"
        f"<p><strong>Tétel:</strong> <a href=\"{html.escape(item_url)}\">{html.escape(item_title)}</a></p>"
        f"<blockquote>{html.escape(body)}</blockquote>"
        f"</body></html>"
    )
    return _dispatch_channels(
        eff=eff,
        subject=subject,
        text_lines=text_lines,
        html_body=html_body,
        facts=[("Modul", mod_lbl), ("Szerző", author)],
        transport=transport,
        smtp_factory=smtp_factory,
    )


def send_test_notification(
    config: AppConfig,
    requester_name: str = "Admin",
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Teszt értesítés küldése a beállított Webhook / SMTP csatornákra."""
    eff = config.get_effective_notification_settings()
    has_webhook = bool(eff["webhook_url"])
    has_smtp = bool(eff["smtp_host"] and eff["notify_emails"])
    if not has_webhook and not has_smtp:
        return {
            "ok": False,
            "sent": False,
            "channels": [],
            "errors": ["Nincs beállítva Webhook URL vagy SMTP szerver + címzett e-mail."],
            "message": "Nincs beállítva értesítési csatorna (Webhook URL vagy SMTP).",
        }

    subject = "ADÓ & Kontrolling Agent — Teszt értesítés"
    text_lines = [
        f"Ez egy teszt értesítés az ADÓ & Kontrolling Agent rendszerből (indította: {requester_name or 'Admin'}).",
        "A csatorna-beállítás sikeresen működik.",
    ]
    html_body = (
        "<html><body style='font-family:sans-serif;color:#0f172a'>"
        "<h3>ADÓ &amp; Kontrolling Agent — Teszt értesítés</h3>"
        f"<p>Indította: <strong>{html.escape(requester_name or 'Admin')}</strong></p>"
        "<p>A beállított értesítési csatorna megfelelően működik.</p>"
        "</body></html>"
    )
    res = _dispatch_channels(
        eff=eff,
        subject=subject,
        text_lines=text_lines,
        html_body=html_body,
        facts=[("Típus", "Teszt értesítés"), ("Indította", requester_name or "Admin")],
        transport=transport,
        smtp_factory=smtp_factory,
    )
    ok = bool(res["sent"] and not res["errors"])
    if res["sent"] and res["errors"]:
        msg = f"Részleges siker ({', '.join(res['channels'])}), hiba: {'; '.join(res['errors'])}"
    elif res["sent"]:
        msg = f"Teszt értesítés sikeresen elküldve ({', '.join(res['channels'])})."
    else:
        msg = "; ".join(res["errors"]) or "Az értesítés küldése sikertelen."
    return {
        "ok": ok,
        "sent": res["sent"],
        "channels": res["channels"],
        "errors": res["errors"],
        "message": msg,
    }
