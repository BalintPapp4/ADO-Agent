"""Új Jogtár (uj.jogtar.hu) forrásadapter — könnyű keresés, jövőbeli és korábbi időállapotok."""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..classifier import (
    extract_change_summary,
    extract_effective_date,
    extract_timeline_states,
    normalize_whitespace,
    strip_nav_boilerplate,
)
from ..fetcher import DATE_RE, FetchResult, is_spa_empty_shell
from ..models import RawCandidate
from .base import AdapterOutput, BaseSourceAdapter, parse_generic_response

UJJOGTAR_KEY_STATUTES: tuple[tuple[str, str], ...] = (
    ("2007. évi CXXVII. törvény", "az általános forgalmi adóról (Áfa tv.)"),
    ("1995. évi CXVII. törvény", "a személyi jövedelemadóról (Szja tv.)"),
    ("1996. évi LXXXI. törvény", "a társasági adóról és az osztalékadóról (Tao tv.)"),
    ("2017. évi CL. törvény", "az adózás rendjéről (Art.)"),
    ("1991. évi LXXXII. törvény", "a gépjárműadóról (Gjt.)"),
    ("1990. évi C. törvény", "a helyi adókról (Htv.)"),
    ("1990. évi XCIII. törvény", "az illetékekről (Itv.)"),
    ("2017. évi CLI. törvény", "az adóigazgatási rendtartásról (Air.)"),
    ("2017. évi CLIII. törvény", "az adóhatóság által foganatosítandó végrehajtási eljárásokról (Avt.)"),
    ("1994. évi LIII. törvény", "a bírósági végrehajtásról (Vht.)"),
    ("2018. évi LII. törvény", "a szociális hozzájárulási adóról (Szocho tv.)"),
    ("2019. évi CXXII. törvény", "a társadalombiztosítás ellátásaira jogosultakról (Tbj.)"),
    ("2012. évi CXLVII. törvény", "a kisvállalati adóról (Kiva tv.)"),
    ("2016. évi LXVIII. törvény", "a jövedéki adóról (Jöt.)"),
    ("2000. évi C. törvény", "a számvitelről (Szt.)"),
    ("2012. évi I. törvény", "a munka törvénykönyvéről (Mt.)"),
    ("2023. évi CVIII. törvény", "az ESG törvényről és fenntarthatósági jelentéstételről (ESG tv.)"),
    ("2008. évi LXVII. törvény", "az energiaellátók jövedelemadójáról (Robin Hood adó)"),
)

_TEMPORAL_LINE_RE = re.compile(
    r"(?:hatályos|hatályba|időállapot|jövőbeli|korábbi|visszamenőleg|módosít|módosul|202[0-9]\.|203\d\.)",
    re.IGNORECASE,
)


class UjJogtarAdapter(BaseSourceAdapter):
    """Wolters Kluwer Új Jogtár (uj.jogtar.hu) — gyors kereső, múltbeli és jövőbeli időállapotok."""

    def parse_response(self, res: FetchResult, out: AdapterOutput) -> list[RawCandidate]:
        cands = parse_generic_response(res, out)
        if cands:
            for cand in cands:
                if not cand.status_label:
                    cand.status_label = "Új Jogtár"
                timeline = extract_timeline_states(cand.title, cand.summary)
                if timeline["past"] or timeline["future"]:
                    cand.raw_metadata = dict(cand.raw_metadata or {})
                    cand.raw_metadata["timeline"] = timeline
            return cands

        soup = BeautifulSoup(res.text, "lxml")
        h1 = soup.find("h1")
        title_tag = soup.find("title")
        heading = normalize_whitespace(h1.get_text(" ", strip=True) if h1 else "")
        page_title = normalize_whitespace(title_tag.get_text(" ", strip=True) if title_tag else "")
        page_title = re.sub(r"\s*[-–|]\s*Új Jogtár.*$", "", page_title, flags=re.IGNORECASE).strip()
        raw_title = heading or page_title

        is_root = res.final_url.rstrip("/").lower() in ("https://uj.jogtar.hu", "http://uj.jogtar.hu")
        is_generic_shell = is_spa_empty_shell(res.text) or (
            raw_title.lower() in {"", "új jogtár", "uj.jogtar.hu", "jogtár", "wolters kluwer"}
        )

        # Ha egy konkrét jogszabály-oldalról van szó, nyerjük ki a szöveget és a korábbi/jövőbeli időállapotokat
        if raw_title and not is_generic_shell and len(raw_title) >= 8:
            for tag_name in ("script", "style", "noscript", "svg", "nav", "header", "footer", "aside"):
                for tag in list(soup.find_all(tag_name)):
                    if tag.parent is not None and not tag.find("h1"):
                        tag.decompose()
            body_text = strip_nav_boilerplate(normalize_whitespace(soup.get_text(" ", strip=True)))
            timeline_lines: list[str] = []
            seen_lines: set[str] = set()
            for el in soup.find_all(["h2", "h3", "p", "li", "tr", "option", "span", "div"]):
                txt = normalize_whitespace(el.get_text(" ", strip=True))
                if 12 <= len(txt) <= 260 and _TEMPORAL_LINE_RE.search(txt):
                    low = txt.lower()
                    if low not in seen_lines and low != raw_title.lower():
                        seen_lines.add(low)
                        timeline_lines.append(txt)
                        if len(timeline_lines) >= 6:
                            break
            summary = " | ".join(timeline_lines) if timeline_lines else body_text[:700]
            eff_date = extract_effective_date(raw_title, summary)
            changes = extract_change_summary(raw_title, summary, effective_date=eff_date)
            timeline = extract_timeline_states(raw_title, summary)
            dm = DATE_RE.search(summary)
            doc_match = re.search(
                r"(\d{4}\.\s*évi\s+[IVXLCDM]+\.\s*törvény|\d+/\d{4}\.\s*\([^)]+\)\s*Korm\.\s*rendelet)",
                raw_title,
                re.IGNORECASE,
            )
            meta: dict[str, object] = {}
            if timeline["past"] or timeline["future"]:
                meta["timeline"] = timeline
            return [
                RawCandidate(
                    title=raw_title[:280],
                    url=res.final_url,
                    summary=summary[:800],
                    published_at=normalize_whitespace(dm.group(1)) if dm else "",
                    document_ref=normalize_whitespace(doc_match.group(1)) if doc_match else "",
                    status_label="Új Jogtár (időállapotokkal)",
                    effective_date=eff_date,
                    change_summary=changes,
                    raw_metadata=meta,
                )
            ]

        # Kliensoldali SPA kezdőoldal esetén: kulcstörvények közvetlen kereső/időgép kártyái
        if is_root or is_generic_shell:
            if not any("Új Jogtár" in w and "kliensoldali" in w for w in out.warnings):
                out.warnings.append(
                    "Az uj.jogtar.hu kliensoldali felületet használ — a kulcs adótörvények gyors "
                    "Új Jogtár időgép-hivatkozásai (jövőbeli és korábbi időállapotokhoz) felvételre kerültek."
                )
            portal_items: list[RawCandidate] = []
            for law_num, law_desc in UJJOGTAR_KEY_STATUTES:
                title = f"{law_num} - {law_desc}"
                portal_items.append(
                    RawCandidate(
                        title=title,
                        url="https://uj.jogtar.hu/",
                        summary=(
                            f"Új Jogtár gyors elérés ({law_num}): jövőbeli és korábbi "
                            "(visszamenőleges) hatályos időállapotok, szövegváltozatok keresése."
                        ),
                        document_ref=law_num,
                        status_label="Új Jogtár (Időgép)",
                    )
                )
            return portal_items

        return []
