"""Értesítési motor (MS Teams / Slack / JSON Webhook és opcionális SMTP e-mail összefoglaló).

Az e-mail kiküldés modul-tudatos: minden felhasználó (és globális címzett) csak azokról
a modulokról kap értesítést, amelyekre jogosultsággal rendelkezik (Adó / Kontrolling).
A HTML levél a webes felület színvilágát használja (Adó = zöld, Kontrolling = kék/indigo).
"""

from __future__ import annotations

import html
import smtplib
from datetime import date, datetime
from email.message import EmailMessage
from typing import Any, Callable

import httpx

from .config import AppConfig
from .models import LegislativeItem

ALL_MODULES: tuple[str, ...] = ("ado", "kontrolling")

# A webes felület (style.css) márkaszínei modulonként
MODULE_THEMES: dict[str, dict[str, str]] = {
    "ado": {
        "label": "Adó",
        "primary": "#15803d",
        "accent": "#16a34a",
        "soft": "#ecfdf5",
        "border": "#bbf7d0",
        "on_dark": "#86efac",
    },
    "kontrolling": {
        "label": "Kontrolling",
        "primary": "#2563eb",
        "accent": "#4f46e5",
        "soft": "#eef2ff",
        "border": "#c7d2fe",
        "on_dark": "#a5b4fc",
    },
}

INK = "#0f172a"
MUTED = "#64748b"
LINE = "#e2e8f0"
BG = "#f1f5f9"

FONT_STACK = (
    "'Segoe UI', system-ui, -apple-system, Roboto, 'Helvetica Neue', Arial, sans-serif"
)


# ---------------------------------------------------------------------------
# Segédek
# ---------------------------------------------------------------------------


def _theme_keys(modules: list[str] | None) -> list[str]:
    mods = [m for m in (modules or []) if m in MODULE_THEMES]
    return mods or ["ado"]


def _theme_for(modules: list[str] | None) -> dict[str, str]:
    return MODULE_THEMES[_theme_keys(modules)[0]]


def _module_labels(modules: list[str] | None) -> str:
    keys = _theme_keys(modules)
    return " / ".join(MODULE_THEMES[k]["label"] for k in keys)


def _module_brand(modules: list[str] | None) -> str:
    """Agent-név a fejléchez és a tárgyhoz: ADÓ Agent / Kontrolling Agent / ADÓ & Kontrolling Agent."""
    keys = set(_theme_keys(modules))
    if keys >= set(ALL_MODULES):
        return "ADÓ & Kontrolling Agent"
    if "kontrolling" in keys:
        return "Kontrolling Agent"
    return "ADÓ Agent"


def _human_date(raw: str = "") -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    try:
        return datetime.fromisoformat(val[:10]).strftime("%Y. %m. %d.")
    except Exception:
        return val


def _excerpt(text: str, limit: int = 220) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _item_state(it: LegislativeItem) -> tuple[str, str]:
    """(címke, szín) az állapotjelvényhez."""
    if it.is_bill and it.is_new:
        return "ÚJ T/ JAVASLAT", "#b45309"
    if it.is_new:
        return "ÚJ", "#0e7490"
    if it.is_updated:
        return "FRISSÜLT", "#7c3aed"
    return "AKTUÁLIS", MUTED


def _secondary_theme(it: LegislativeItem) -> dict[str, str]:
    """A tétel elsődleges moduljának témája (a kártya színéhez)."""
    keys = _theme_keys(it.modules)
    return MODULE_THEMES[keys[0]]


EU_ACCENT = "#b45309"
EU_SOFT = "#fffbeb"
EU_BORDER = "#fde68a"


def _is_eu(it: LegislativeItem) -> bool:
    """EU-s (nemzetközi) eredetű tétel-e."""
    return (getattr(it, "jurisdiction", "") or "").strip().upper() == "EU"


def split_eu_candidates(
    items: list[LegislativeItem], eff: dict[str, Any]
) -> tuple[list[LegislativeItem], list[LegislativeItem], int]:
    """Magyar és EU-s jelöltek szétválasztása, egymástól független küszöbökkel.

    Visszatérés: (magyar riasztások, kiválasztott EU tételek, rejtett EU tételek száma).
    Az EU-blokk a Beállításokban külön kapcsolható és limitálható, hogy ne árassza el
    a postafiókot.
    """
    hu_items = [x for x in items if not _is_eu(x)]
    eu_items = [x for x in items if _is_eu(x)]
    hu_alerts = select_alert_items(hu_items, min_relevance=int(eff.get("notify_min_relevance", 12)))

    mode = str(eff.get("notify_eu_mode", "summary"))
    if not eff.get("notify_eu_enabled", True) or mode == "off":
        return hu_alerts, [], 0

    eu_threshold = int(eff.get("notify_eu_min_relevance", 20))
    eu_ranked = [
        x
        for x in eu_items
        if (x.is_new or x.is_updated) and int(x.relevance_score) >= eu_threshold
    ]
    eu_ranked.sort(
        key=lambda x: (
            1 if (x.is_bill and x.is_new) else 0,
            1 if x.is_new else 0,
            int(x.relevance_score),
        ),
        reverse=True,
    )
    cap = int(eff.get("notify_eu_max_per_mail", 3) or 0)
    chosen = eu_ranked[:cap] if cap > 0 else eu_ranked
    return hu_alerts, chosen, max(0, len(eu_ranked) - len(chosen))


def _filter_by_modules(
    items: list[LegislativeItem], modules: list[str] | tuple[str, ...] | None
) -> list[LegislativeItem]:
    mods = set(modules or ())
    if not mods or mods >= set(ALL_MODULES):
        return list(items)
    return [it for it in items if mods & set(_theme_keys(it.modules))]


# ---------------------------------------------------------------------------
# Webhook payload
# ---------------------------------------------------------------------------


def _build_webhook_payload(
    title: str,
    text_lines: list[str],
    html_facts: list[tuple[str, str]] | None = None,
    webhook_url: str = "",
    theme_color: str = "15803D",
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
                "color": "Good" if theme_color.lower().startswith("15") else "Accent",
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
            {"facts": [{"name": k, "value": v} for k, v in html_facts]},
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


# ---------------------------------------------------------------------------
# SMTP
# ---------------------------------------------------------------------------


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


def _valid_email(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if not val or val.count("@") != 1 or any(ch.isspace() for ch in val):
        return ""
    return val


def _collect_smtp_targets(
    eff: dict[str, Any], user_recipients: list[dict[str, Any]] | None
) -> dict[frozenset[str], list[str]]:
    """Címzettek modul-készlet szerint csoportosítva.

    - A globális ``notify_emails`` címek (csapatpostafiók) minden modult megkapnak.
    - A felhasználók csak a saját ``allowed_modules`` körüket; admin a bejelölt modulokat.
    """
    per_email: dict[str, set[str]] = {}
    for raw in eff.get("notify_emails") or []:
        email = _valid_email(raw)
        if email:
            per_email.setdefault(email, set()).update(ALL_MODULES)
    for user in user_recipients or []:
        email = _valid_email(user.get("email"))
        if not email:
            continue
        mods = {m for m in (user.get("allowed_modules") or []) if m in ALL_MODULES}
        if not mods:
            continue
        per_email.setdefault(email, set()).update(mods)

    groups: dict[frozenset[str], list[str]] = {}
    for email, mods in per_email.items():
        groups.setdefault(frozenset(mods), []).append(email)
    return {key: sorted(val) for key, val in groups.items()}


# ---------------------------------------------------------------------------
# HTML építőelemek (e-mail kliens-biztos: táblázatok, inline stílusok)
# ---------------------------------------------------------------------------


def _stat_tile(label: str, value: str, color: str, soft: str, border: str) -> str:
    return (
        f'<td width="33%" style="padding:0 4px">'
        f'<table width="100%" cellpadding="0" cellspacing="0" style="background:{soft};'
        f"border:1px solid {border};border-radius:10px\">"
        f'<tr><td align="center" style="padding:12px 6px">'
        f'<div style="font-family:{FONT_STACK};font-size:22px;font-weight:700;color:{color};'
        f'line-height:1.1">{html.escape(value)}</div>'
        f'<div style="font-family:{FONT_STACK};font-size:11px;color:{MUTED};'
        f'letter-spacing:.03em;text-transform:uppercase;padding-top:4px">{html.escape(label)}</div>'
        f"</td></tr></table></td>"
    )


def _item_card(it: LegislativeItem) -> str:
    theme = _secondary_theme(it)
    state_label, state_color = _item_state(it)
    ref = f" · {html.escape(it.document_ref)}" if it.document_ref else ""
    eff = f" · Hatály: {html.escape(_human_date(it.effective_date))}" if it.effective_date else ""
    summary = _excerpt(it.summary, 200)
    summary_html = (
        f'<div style="font-family:{FONT_STACK};font-size:12.5px;color:{MUTED};'
        f'line-height:1.5;padding-top:6px">{html.escape(summary)}</div>'
        if summary
        else ""
    )
    return (
        '<tr><td style="padding:0 0 10px 0">'
        f'<table width="100%" cellpadding="0" cellspacing="0" style="background:#ffffff;'
        f"border:1px solid {LINE};border-left:4px solid {theme['primary']};border-radius:8px\">"
        '<tr><td style="padding:13px 16px 13px 14px">'
        f'<div style="font-family:{FONT_STACK};font-size:10.5px;font-weight:700;'
        f'letter-spacing:.06em;color:{state_color};text-transform:uppercase">'
        f"{html.escape(state_label)}"
        f'<span style="color:{theme["primary"]};font-weight:700"> · {html.escape(_module_labels(it.modules)).upper()}</span>'
        f'<span style="color:{MUTED};font-weight:600"> · {int(it.relevance_score)} pont</span></div>'
        f'<div style="padding-top:5px"><a href="{html.escape(it.url)}" '
        f'style="font-family:{FONT_STACK};font-size:15px;font-weight:600;color:{INK};'
        f'text-decoration:none;line-height:1.4">{html.escape(it.title)}</a></div>'
        f"{summary_html}"
        + (
            f'<div style="font-family:{FONT_STACK};font-size:11.5px;color:#94a3b8;padding-top:7px">'
            f"{ref.lstrip(' ·')}{eff}</div>"
            if (ref or eff)
            else ""
        )
        + "</td></tr></table></td></tr>"
    )


def _eu_row(it: LegislativeItem) -> str:
    ref = f" · {html.escape(it.document_ref)}" if it.document_ref else ""
    return (
        '<tr><td style="padding:7px 0;border-bottom:1px solid #fef3c7">'
        f'<a href="{html.escape(it.url)}" style="font-family:{FONT_STACK};font-size:13px;'
        f'font-weight:600;color:{INK};text-decoration:none;line-height:1.45">'
        f"{html.escape(it.title)}</a>"
        f'<span style="font-family:{FONT_STACK};font-size:11.5px;color:{MUTED}">'
        f"{ref} · {int(it.relevance_score)} pont</span>"
        "</td></tr>"
    )


def _eu_block(
    eu_alerts: list[LegislativeItem], eu_hidden: int = 0, full_cards: bool = False
) -> str:
    """Rövid, leválasztott EU-blokk: szándékosan visszafogott, hogy ne nyomja a postafiókot."""
    if not eu_alerts and not eu_hidden:
        return ""
    if full_cards:
        body = "".join(_item_card(it) for it in eu_alerts)
    else:
        body = (
            '<table width="100%" cellpadding="0" cellspacing="0" '
            f'style="background:{EU_SOFT};border:1px solid {EU_BORDER};border-radius:8px">'
            '<tr><td style="padding:10px 14px 4px 14px">'
            f'<div style="font-family:{FONT_STACK};font-size:10.5px;font-weight:700;'
            f'letter-spacing:.06em;color:{EU_ACCENT};text-transform:uppercase">'
            "EU / nemzetközi javaslatok · tájékoztató</div></td></tr>"
            '<tr><td style="padding:0 14px 12px 14px">'
            '<table width="100%" cellpadding="0" cellspacing="0">'
            + "".join(_eu_row(it) for it in eu_alerts)
            + "</table></td></tr></table>"
        )
    more = (
        f'<div style="font-family:{FONT_STACK};font-size:11.5px;color:{MUTED};'
        f'padding:6px 2px 0 2px">… és további {eu_hidden} EU javaslat az alkalmazásban.</div>'
        if eu_hidden
        else ""
    )
    note = (
        f'<div style="font-family:{FONT_STACK};font-size:11px;color:#a8a29e;'
        f'padding:8px 2px 0 2px">Az EU-s javaslatok külön, visszafogott blokkban jelennek meg. '
        "A Beállításokban kikapcsolhatók vagy teljes kártyára válthatók.</div>"
    )
    sep = (
        f'<div style="font-family:{FONT_STACK};font-size:10.5px;font-weight:700;letter-spacing:.1em;'
        f'color:#94a3b8;text-transform:uppercase;padding:20px 0 8px 2px">Nemzetközi kitekintés</div>'
    )
    return sep + body + more + note + '<div style="height:8px"></div>'


def _email_shell(
    *,
    heading: str,
    subtitle: str,
    modules: list[str] | None,
    inner: str,
    footer_note: str = "",
    footer_label: str = "automatikus összefoglaló",
) -> str:
    theme = _theme_for(modules)
    keys = set(_theme_keys(modules))
    accent_bar = (
        f"background:linear-gradient(90deg,{MODULE_THEMES['ado']['primary']} 0%,"
        f"{MODULE_THEMES['kontrolling']['primary']} 100%)"
        if keys >= set(ALL_MODULES)
        else f"background:{theme['primary']}"
    )
    today = date.today().strftime("%Y. %m. %d.")
    footer = (
        f'<div style="font-family:{FONT_STACK};font-size:11.5px;color:#94a3b8;'
        f'line-height:1.6;padding-top:6px">{footer_note}</div>'
        if footer_note
        else ""
    )
    return f"""<!DOCTYPE html>
<html lang="hu"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(heading)}</title></head>
<body style="margin:0;padding:0;background:{BG}">
<div style="display:none;font-size:1px;color:{BG}">{html.escape(subtitle)}</div>
<table width="100%" cellpadding="0" cellspacing="0" style="background:{BG};padding:28px 12px">
<tr><td align="center">
<table width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%;background:#ffffff;border-radius:14px;overflow:hidden;border:1px solid {LINE}">
<tr><td style="height:5px;{accent_bar};font-size:0;line-height:0">&nbsp;</td></tr>
<tr><td style="background:{INK};padding:22px 28px 20px 28px">
  <div style="font-family:{FONT_STACK};font-size:11px;font-weight:700;letter-spacing:.12em;color:{theme['on_dark']};text-transform:uppercase">{html.escape(_module_brand(modules))}</div>
  <div style="font-family:{FONT_STACK};font-size:21px;font-weight:700;color:#ffffff;padding-top:6px;line-height:1.3">{html.escape(heading)}</div>
  <div style="font-family:{FONT_STACK};font-size:13px;color:#cbd5e1;padding-top:6px">{html.escape(subtitle)}</div>
</td></tr>
<tr><td style="padding:22px 24px 6px 24px">{inner}</td></tr>
<tr><td style="padding:14px 28px 24px 28px;border-top:1px solid {LINE}">
  {footer}
  <div style="font-family:{FONT_STACK};font-size:11.5px;color:#94a3b8;padding-top:4px">
    {today} · {html.escape(_module_brand(modules))} · {html.escape(footer_label)}
  </div>
</td></tr>
</table>
</td></tr></table>
</body></html>"""


# ---------------------------------------------------------------------------
# Digest renderelés
# ---------------------------------------------------------------------------


def _render_digest_body(
    alerts: list[LegislativeItem],
    subject: str,
    *,
    modules: list[str] | None = None,
    heading: str | None = None,
    subtitle: str = "",
    footer_note: str = "",
    footer_label: str = "automatikus összefoglaló",
    eu_alerts: list[LegislativeItem] | None = None,
    eu_hidden: int = 0,
    eu_full_cards: bool = False,
) -> tuple[list[str], str, list[tuple[str, str]], list[dict[str, Any]]]:
    """Közös szöveg/HTML/tény/extra-blokk építése az összefoglalóhoz.

    Az ``alerts`` a magyar (kiemelt) tételeket tartalmazza, az ``eu_alerts`` külön,
    visszafogott blokkba kerül – így az EU-s javaslatok nem tolják el a lényeget.
    """
    bills_count = sum(1 for x in alerts if x.is_bill and x.is_new)
    new_cnt = sum(1 for x in alerts if x.is_new)
    upd_cnt = sum(1 for x in alerts if x.is_updated)
    shown = alerts[:12]

    text_lines: list[str] = [
        f"{len(alerts)} kiemelt tétel · {bills_count} új T/ javaslat · {new_cnt} új / {upd_cnt} frissült:"
    ]
    cards: list[str] = []
    extra_items: list[dict[str, Any]] = []

    for it in shown:
        state = "ÚJ T/ JAVASLAT" if (it.is_bill and it.is_new) else ("ÚJ" if it.is_new else "FRISSÜLT")
        mod_lbl = _module_labels(it.modules)
        ref_str = f" ({it.document_ref})" if it.document_ref else ""
        eff_str = f" • Hatály: {_human_date(it.effective_date)}" if it.effective_date else ""
        text_lines.append(
            f"• [{state}] [{mod_lbl}] {it.title}{ref_str} — {int(it.relevance_score)} pont{eff_str}\n  {it.url}"
        )
        cards.append(_item_card(it))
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
        text_lines.append(f"… és további {len(alerts) - 12} tétel az alkalmazásban.")
        cards.append(
            f'<div style="font-family:{FONT_STACK};font-size:12.5px;color:{MUTED};'
            f'padding:2px 0 12px 2px">… és további <strong>{len(alerts) - 12}</strong> tétel '
            f"vár az alkalmazásban.</div>"
        )

    if eu_alerts:
        text_lines.append("")
        text_lines.append("— EU / nemzetközi javaslatok (tájékoztató) —")
        for it in eu_alerts:
            ref_str = f" ({it.document_ref})" if it.document_ref else ""
            text_lines.append(
                f"· {it.title}{ref_str} — {int(it.relevance_score)} pont\n  {it.url}"
            )
    if eu_hidden:
        text_lines.append(f"… és további {eu_hidden} EU javaslat az alkalmazásban.")

    theme = _theme_for(modules or (alerts[0].modules if alerts else (eu_alerts[0].modules if eu_alerts else None)))
    stats = (
        '<table width="100%" cellpadding="0" cellspacing="0" style="margin-bottom:20px">'
        "<tr>"
        + _stat_tile("Kiemelt tétel", str(len(alerts)), theme["primary"], theme["soft"], theme["border"])
        + _stat_tile("Új T/ javaslat", str(bills_count), theme["primary"], theme["soft"], theme["border"])
        + _stat_tile("Új / frissült", f"{new_cnt} / {upd_cnt}", theme["primary"], theme["soft"], theme["border"])
        + (
            _stat_tile(
                "EU javaslat",
                f"{len(eu_alerts) + eu_hidden}",
                EU_ACCENT,
                EU_SOFT,
                EU_BORDER,
            )
            if (eu_alerts or eu_hidden)
            else ""
        )
        + "</tr></table>"
    )
    inner = (
        stats
        + ('<table width="100%" cellpadding="0" cellspacing="0">' + "".join(cards) + "</table>")
        + _eu_block(eu_alerts or [], eu_hidden, full_cards=eu_full_cards)
    )
    html_body = _email_shell(
        heading=heading or subject,
        subtitle=subtitle or f"{len(alerts)} tétel érdemes a figyelmedre",
        modules=modules or (alerts[0].modules if alerts else (eu_alerts[0].modules if eu_alerts else None)),
        inner=inner,
        footer_note=footer_note,
        footer_label=footer_label,
    )
    facts = [
        ("Kiemelt találatok", str(len(alerts))),
        ("Új T/ javaslatok", str(bills_count)),
        ("Új / frissült", f"{new_cnt} / {upd_cnt}"),
    ]
    if eu_alerts or eu_hidden:
        facts.append(("EU javaslat (külön)", str(len(eu_alerts or []) + eu_hidden)))
    return text_lines, html_body, facts, extra_items


# ---------------------------------------------------------------------------
# Kiküldés
# ---------------------------------------------------------------------------


def _dispatch_webhook(
    eff: dict[str, Any],
    subject: str,
    text_lines: list[str],
    facts: list[tuple[str, str]] | None,
    extra_items: list[dict[str, Any]] | None,
    modules: list[str] | None,
    transport: httpx.BaseTransport | None,
    errors: list[str],
) -> bool:
    webhook_url = (eff.get("webhook_url") or "").strip()
    if not webhook_url:
        return False
    theme_color = _theme_for(modules)["primary"].lstrip("#")
    try:
        payload = _build_webhook_payload(
            title=subject,
            text_lines=text_lines,
            html_facts=facts,
            webhook_url=webhook_url,
            theme_color=theme_color,
            extra_items=extra_items,
        )
        _send_webhook(webhook_url, payload, transport=transport)
        return True
    except Exception as exc:  # pragma: no cover - hálózati hiba
        errors.append(f"Webhook küldési hiba: {exc.__class__.__name__}")
        return False


def _smtp_ready(eff: dict[str, Any]) -> bool:
    return bool((eff.get("smtp_host") or "").strip())


def _smtp_kwargs(eff: dict[str, Any]) -> dict[str, Any]:
    return {
        "smtp_host": (eff.get("smtp_host") or "").strip(),
        "smtp_port": int(eff.get("smtp_port", 587) or 587),
        "smtp_user": eff.get("smtp_user", ""),
        "smtp_pass": eff.get("smtp_pass", ""),
        "smtp_from": eff.get("smtp_from") or eff.get("smtp_user") or "ado-agent@localhost",
    }


def _plain_email(subject: str, text_lines: list[str]) -> str:
    return "\n".join([subject, "", *text_lines])


# ---------------------------------------------------------------------------
# Fő belépési pontok
# ---------------------------------------------------------------------------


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


def _send_digest(
    *,
    eff: dict[str, Any],
    alerts: list[LegislativeItem],
    subject_base: str,
    requester_note: str,
    user_recipients: list[dict[str, Any]] | None,
    transport: httpx.BaseTransport | None,
    smtp_factory: Callable[..., Any] | None,
    footer_label: str = "automatikus összefoglaló",
    eu_alerts: list[LegislativeItem] | None = None,
    eu_hidden: int = 0,
    send_log: Callable[[int], int] | None = None,
    release_log: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Egy összefoglaló kiküldése.

    - Webhook (Teams/Slack): a teljes digest (magyar kiemeltek + EU blokk).
    - SMTP: címzettenként modul-szűrve, az EU-s javaslatok külön, visszafogott blokkban.
    - ``send_log``: atomikus napi kvóta-foglalás (címzettszám -> küldhető darabszám).
    """
    channels: list[str] = []
    errors: list[str] = []
    sent_recipients: list[str] = []
    eu_alerts = eu_alerts or []
    eu_full = str(eff.get("notify_eu_mode", "summary")) == "full"

    all_mods = [
        m for m in ALL_MODULES if any(m in _theme_keys(it.modules) for it in [*alerts, *eu_alerts])
    ] or ["ado"]
    webhook_subject = f"{_module_brand(all_mods)} — {subject_base}"
    full_text, full_html, full_facts, full_extra = _render_digest_body(
        alerts,
        webhook_subject,
        modules=all_mods,
        subtitle=requester_note,
        footer_note="",
        footer_label=footer_label,
        eu_alerts=eu_alerts,
        eu_hidden=eu_hidden,
        eu_full_cards=eu_full,
    )
    if _dispatch_webhook(
        eff, webhook_subject, full_text, full_facts, full_extra, all_mods, transport, errors
    ):
        channels.append("webhook")

    if _smtp_ready(eff):
        groups = _collect_smtp_targets(eff, user_recipients)
        sent_here: list[str] = []
        # Először kiszámoljuk, mely modul-köröknek van egyáltalán küldenivalója
        jobs: list[tuple[list[str], list[str], list[LegislativeItem], list[LegislativeItem]]] = []
        for mods, recipients in groups.items():
            scoped = _filter_by_modules(alerts, list(mods))
            scoped_eu = _filter_by_modules(eu_alerts, list(mods))
            if not scoped and not scoped_eu:
                continue
            mod_list = [m for m in ALL_MODULES if m in mods]
            jobs.append((mod_list, list(recipients), scoped, scoped_eu))

        # Napi e-mail kvóta: a kimenő LEVELEK számát korlátozza (nem a címzetteket)
        if send_log is not None:
            allowed = send_log(len(jobs)) if jobs else 0
            if allowed < len(jobs):
                jobs = jobs[: max(0, allowed)]

        for mod_list, send_to, scoped, scoped_eu in jobs:
            if not send_to:
                continue
            brand = _module_brand(mod_list)
            subject = f"{brand} — {subject_base}"
            text_lines, html_body, _facts, _extra = _render_digest_body(
                scoped,
                subject,
                modules=mod_list,
                subtitle=requester_note,
                footer_note=_recipient_note(mod_list),
                footer_label=footer_label,
                eu_alerts=scoped_eu,
                eu_hidden=eu_hidden if scoped_eu else 0,
                eu_full_cards=eu_full,
            )
            try:
                _send_smtp(
                    recipients=send_to,
                    subject=subject,
                    text_body=_plain_email(subject, text_lines),
                    html_body=html_body,
                    smtp_factory=smtp_factory,
                    **_smtp_kwargs(eff),
                )
                sent_here.extend(send_to)
            except Exception as exc:  # pragma: no cover - SMTP hiba
                errors.append(f"SMTP küldési hiba: {exc.__class__.__name__}")
                if release_log is not None:
                    release_log(1)

        if send_log is not None and release_log is not None:
            unsent = len(jobs) - len(sent_here)
            if unsent > 0:
                release_log(max(0, unsent))
        if sent_here:
            channels.append("smtp")
            sent_recipients.extend(sent_here)

    return {
        "sent": bool(channels),
        "channels": channels,
        "errors": errors,
        "matched_count": len(alerts),
        "recipients": sent_recipients,
        "eu_count": len(eu_alerts),
        "eu_hidden": eu_hidden,
    }


def _recipient_note(mods: list[str]) -> str:
    labels = " és ".join(MODULE_THEMES[m]["label"] for m in mods)
    if len(mods) >= len(ALL_MODULES):
        return "Az összefoglalót az Adó és a Kontrolling modulhoz kapod (admin / csapatpostafiók)."
    return f"Az összefoglalót a(z) {labels} modulhoz kapod – csak a hozzád rendelt területek tételeit látod."


def notify_scan_digest(
    config: AppConfig,
    items: list[LegislativeItem],
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
    user_recipients: list[dict[str, Any]] | None = None,
    send_log: Callable[[int], int] | None = None,
    release_log: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Ellenőrzés utáni magyar nyelvű összefoglaló értesítés küldése, ha engedélyezve van.

    Fontos: ha az ellenőrzés *csak EU-s* újdonságot talált (magyar kiemelt tétel nincs),
    akkor NEM küld levelet – az EU-s javaslatok csak a már amúgy is kimenő összefoglaló
    alján, külön blokkban jelennek meg. Így nem árasztják el a postafiókot.
    """
    eff = config.get_effective_notification_settings()
    alerts, eu_alerts, eu_hidden = split_eu_candidates(items, eff)

    def _quiet(reason: str = "") -> dict[str, Any]:
        return {
            "sent": False,
            "channels": [],
            "errors": [],
            "matched_count": 0,
            "eu_count": len(eu_alerts),
            "eu_hidden": eu_hidden,
            "skipped_reason": reason,
        }

    if not eff["notify_enabled"] or not eff["notify_on_scan"]:
        return _quiet("kikapcsolva")
    if not eff["webhook_url"] and not _smtp_ready(eff):
        return _quiet("nincs-csatorna")

    if not alerts:
        # Csak EU-s újdonság volt -> csendben maradunk (nincs "EU-only" levél).
        return {
            "sent": False,
            "channels": [],
            "errors": [],
            "matched_count": 0,
            "eu_count": len(eu_alerts),
            "eu_hidden": eu_hidden,
            "skipped_reason": "csak-eu" if (eu_alerts or eu_hidden) else "",
        }

    new_cnt = sum(1 for x in alerts if x.is_new)
    upd_cnt = sum(1 for x in alerts if x.is_updated)
    subject_base = f"{len(alerts)} kiemelt változás ({new_cnt} új, {upd_cnt} frissült)"
    res = _send_digest(
        eff=eff,
        alerts=alerts,
        subject_base=subject_base,
        requester_note="Automatikus ellenőrzés utáni összefoglaló",
        user_recipients=user_recipients,
        transport=transport,
        smtp_factory=smtp_factory,
        footer_label="automatikus összefoglaló",
        eu_alerts=eu_alerts,
        eu_hidden=eu_hidden,
        send_log=send_log,
        release_log=release_log,
    )
    return res


def notify_digest_now(
    config: AppConfig,
    items: list[LegislativeItem],
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
    requester_name: str = "",
    user_recipients: list[dict[str, Any]] | None = None,
    days: int = 90,
    send_log: Callable[[int], int] | None = None,
    release_log: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Kézi összefoglaló küldése az éles digest formátumában (admin gomb a Beállításokból).

    Szándékosan NEM függ a notify_enabled / notify_on_scan kapcsolótól (explicit admin akció,
    mint a teszt értesítés), de legalább egy csatorna beállítva kell legyen.
    A címzettek modul-szűrten kapják a levelet; legfeljebb 12 tétel megy ki fejenként.
    """
    eff = config.get_effective_notification_settings()
    groups = _collect_smtp_targets(eff, user_recipients)
    has_webhook = bool(eff["webhook_url"])
    has_smtp = _smtp_ready(eff) and bool(groups)
    if not has_webhook and not has_smtp:
        msg = (
            "Nincs beállított értesítési csatorna. Adj meg Webhook URL-t, vagy SMTP szervert "
            "és legalább egy címzettet (globális címzett vagy felhasználói e-mail a Csoport ablakban)."
        )
        return {
            "sent": False,
            "channels": [],
            "errors": [msg],
            "matched_count": 0,
            "message": msg,
        }

    chosen_all = sorted(
        items,
        key=lambda x: (
            1 if (x.is_bill and x.is_new) else 0,
            1 if x.is_new else 0,
            int(x.relevance_score or 0),
        ),
        reverse=True,
    )
    # Az EU-s tételek külön blokkba kerülnek, hogy ne tolják el a magyar kiemelteket
    chosen = [x for x in chosen_all if not _is_eu(x)][:12]
    eu_cap = int(eff.get("notify_eu_max_per_mail", 3) or 0)
    eu_chosen_all = [x for x in chosen_all if _is_eu(x)]
    if not eff.get("notify_eu_enabled", True) or str(eff.get("notify_eu_mode")) == "off":
        eu_chosen, eu_hidden = [], 0
    else:
        eu_chosen = eu_chosen_all[:eu_cap] if eu_cap > 0 else eu_chosen_all
        eu_hidden = max(0, len(eu_chosen_all) - len(eu_chosen))
    if not chosen and not eu_chosen:
        return {
            "sent": False,
            "channels": [],
            "errors": ["Nincs tétel a kiválasztott időszakban."],
            "matched_count": 0,
            "message": "Nincs tétel a kiválasztott időszakban.",
        }

    who = (requester_name or "Admin").strip() or "Admin"
    if chosen:
        subject_base = f"{len(chosen)} kiemelt tétel (kézi összefoglaló, {who})"
    else:
        subject_base = f"csak EU javaslat (kézi összefoglaló, {who})"
    res = _send_digest(
        eff=eff,
        alerts=chosen,
        subject_base=subject_base,
        requester_note=f"Kézi összefoglaló · indította: {who} · utolsó {days} nap",
        user_recipients=user_recipients,
        transport=transport,
        smtp_factory=smtp_factory,
        footer_label="kézi összefoglaló",
        eu_alerts=eu_chosen,
        eu_hidden=eu_hidden,
        send_log=send_log,
        release_log=release_log,
    )
    if res["sent"] and not res["errors"]:
        res["message"] = (
            f"Kézi összefoglaló elküldve ({len(chosen)} tétel, {', '.join(res['channels'])}"
            + (f", {len(res.get('recipients') or [])} e-mail címzett" if res.get("recipients") else "")
            + ")."
        )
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
    user_recipients: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Csoportos megjegyzés értesítés (opcionális, ha engedélyezve van).

    Csak az érintett modulra jogosult címzettek kapják meg.
    """
    eff = config.get_effective_notification_settings()
    if not eff["notify_enabled"] or not eff["notify_on_comments"]:
        return {"sent": False, "channels": [], "errors": []}
    groups = _collect_smtp_targets(eff, user_recipients)
    if not eff["webhook_url"] and not (_smtp_ready(eff) and groups):
        return {"sent": False, "channels": [], "errors": []}

    author = comment.get("author_name") or "Felhasználó"
    body = (comment.get("body") or "").strip()
    item_title = item_info.get("title") or item_info.get("item_key") or "Jogszabály"
    item_url = item_info.get("url") or ""
    item_mods = _theme_keys(item_info.get("modules"))
    mod_lbl = _module_labels(item_mods)
    theme = _theme_for(item_mods)

    subject = f"[{mod_lbl}] Új megjegyzés: {author}"
    text_lines = [
        f"Szerző: {author}",
        f"Tétel: {item_title}",
        f"Megjegyzés: {body[:350]}",
    ]
    if item_url:
        text_lines.append(f"Hivatkozás: {item_url}")

    inner = (
        '<table width="100%" cellpadding="0" cellspacing="0" style="background:#ffffff;'
        f"border:1px solid {LINE};border-left:4px solid {theme['primary']};border-radius:8px\">"
        '<tr><td style="padding:14px 16px">'
        f'<div style="font-family:{FONT_STACK};font-size:12px;color:{MUTED};padding-bottom:6px">'
        f"<strong>Tétel:</strong> <a href=\"{html.escape(item_url)}\" style=\"color:{theme['primary']};"
        f'text-decoration:none">{html.escape(item_title)}</a></div>'
        f'<div style="font-family:{FONT_STACK};font-size:14px;color:{INK};line-height:1.6;'
        f'background:{theme["soft"]};border-radius:8px;padding:12px 14px">{html.escape(body)}</div>'
        f'<div style="font-family:{FONT_STACK};font-size:12px;color:{MUTED};padding-top:10px">'
        f"Szerző: <strong>{html.escape(author)}</strong></div>"
        "</td></tr></table>"
    )
    html_body = _email_shell(
        heading=f"Új megjegyzés: {item_title}",
        subtitle=f"{author} hozzászólt a(z) {mod_lbl} modulban",
        modules=item_mods,
        inner=inner,
        footer_note=_recipient_note(item_mods),
    )

    channels: list[str] = []
    errors: list[str] = []
    if _dispatch_webhook(eff, subject, text_lines, [("Modul", mod_lbl), ("Szerző", author)], None, item_mods, transport, errors):
        channels.append("webhook")
    if _smtp_ready(eff):
        for mods, recipients in groups.items():
            if not (set(mods) & set(item_mods)):
                continue
            try:
                _send_smtp(
                    recipients=recipients,
                    subject=subject,
                    text_body=_plain_email(subject, text_lines),
                    html_body=html_body,
                    smtp_factory=smtp_factory,
                    **_smtp_kwargs(eff),
                )
                channels.append("smtp")
                break
            except Exception as exc:  # pragma: no cover
                errors.append(f"SMTP küldési hiba: {exc.__class__.__name__}")
    return {"sent": bool(channels), "channels": channels, "errors": errors}


def send_test_notification(
    config: AppConfig,
    requester_name: str = "Admin",
    transport: httpx.BaseTransport | None = None,
    smtp_factory: Callable[..., Any] | None = None,
    user_recipients: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Teszt értesítés küldése a beállított Webhook / SMTP csatornákra.

    A teszt a globális címzetteknek megy (ha van ilyen), különben a felhasználói
    e-mail címekre – így csatorna-teszt akkor is lehetséges, ha nincs csapatpostafiók.
    """
    eff = config.get_effective_notification_settings()
    groups = _collect_smtp_targets(eff, user_recipients)
    has_webhook = bool(eff["webhook_url"])
    has_smtp = _smtp_ready(eff) and bool(groups)
    if not has_webhook and not has_smtp:
        return {
            "ok": False,
            "sent": False,
            "channels": [],
            "errors": ["Nincs beállítva Webhook URL vagy SMTP szerver + címzett e-mail."],
            "message": (
                "Nincs beállított értesítési csatorna. Adj meg Webhook URL-t, vagy SMTP szervert "
                "és legalább egy címzettet."
            ),
        }

    who = requester_name or "Admin"
    subject = "ADÓ & Kontrolling Agent — Teszt értesítés"
    text_lines = [
        f"Ez egy teszt értesítés az ADÓ & Kontrolling Agent rendszerből (indította: {who}).",
        "A csatorna-beállítás sikeresen működik.",
        "Az éles összefoglalók modul szerint címzettek: mindenki csak a saját területét kapja.",
    ]
    inner = (
        f'<div style="font-family:{FONT_STACK};font-size:14px;color:{INK};line-height:1.6">'
        "A beállított értesítési csatorna megfelelően működik.<br>"
        '<span style="color:{MUTED}">Az éles összefoglalókat mindenki a saját moduljai szerint kapja '
        "(Adó / Kontrolling), az admin és a csapatpostafiók pedig a bejelölt kör szerint.</span></div>"
    )
    html_body = _email_shell(
        heading="Teszt értesítés",
        subtitle=f"Indította: {who}",
        modules=list(ALL_MODULES),
        inner=f'<table width="100%" cellpadding="0" cellspacing="0" style="background:#ffffff;'
        f'border:1px solid {LINE};border-radius:10px"><tr><td style="padding:18px 20px">{inner}</td></tr></table>',
    )

    channels: list[str] = []
    errors: list[str] = []
    if _dispatch_webhook(eff, subject, text_lines, [("Típus", "Teszt értesítés"), ("Indította", who)], None, list(ALL_MODULES), transport, errors):
        channels.append("webhook")
    if _smtp_ready(eff):
        global_targets = [_valid_email(e) for e in (eff.get("notify_emails") or []) if _valid_email(e)]
        targets = global_targets or sorted({e for emails in groups.values() for e in emails})
        if targets:
            try:
                _send_smtp(
                    recipients=targets,
                    subject=subject,
                    text_body=_plain_email(subject, text_lines),
                    html_body=html_body,
                    smtp_factory=smtp_factory,
                    **_smtp_kwargs(eff),
                )
                channels.append("smtp")
            except Exception as exc:  # pragma: no cover
                errors.append(f"SMTP küldési hiba: {exc.__class__.__name__}")

    ok = bool(channels and not errors)
    if channels and errors:
        msg = f"Részleges siker ({', '.join(channels)}), hiba: {'; '.join(errors)}"
    elif channels:
        msg = f"Teszt értesítés sikeresen elküldve ({', '.join(channels)})."
    else:
        msg = "; ".join(errors) or "Az értesítés küldése sikertelen."
    return {
        "ok": ok,
        "sent": bool(channels),
        "channels": channels,
        "errors": errors,
        "message": msg,
    }
