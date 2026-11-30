"""Könnyűsúlyú, hibatűrő kontrolling forrásadapter (KSH, MNB, MKVK) RSS/HTML + Google News tartalékkal."""

from __future__ import annotations

from urllib.parse import urlparse

from ..classifier import normalize_whitespace
from ..fetcher import is_feed_response, parse_feed_candidates
from .base import AdapterOutput, BaseSourceAdapter, parse_generic_response

_FALLBACK_QUERIES: dict[str, str] = {
    "ksh.hu": (
        "https://news.google.com/rss/search?"
        "q=site:ksh.hu+(infl%C3%A1ci%C3%B3+OR+b%C3%A9r+OR+GDP+OR+kereset)&hl=hu&gl=HU&ceid=HU:hu"
    ),
    "mnb.hu": (
        "https://news.google.com/rss/search?"
        "q=site:mnb.hu+(alapkamat+OR+infl%C3%A1ci%C3%B3+OR+rendelet+OR+IFRS+OR+ESG)&hl=hu&gl=HU&ceid=HU:hu"
    ),
    "mkvk.hu": (
        "https://news.google.com/rss/search?"
        "q=site:mkvk.hu+(sz%C3%A1mvitel+OR+IFRS+OR+ESG+OR+k%C3%B6nyvvizsg%C3%A1lat)&hl=hu&gl=HU&ceid=HU:hu"
    ),
}


class ControllingFeedAdapter(BaseSourceAdapter):
    """KSH, MNB, MKVK hibatűrő adapter (elsődleges RSS/HTML, tiltás esetén Google News RSS tartalék)."""

    def collect(self) -> AdapterOutput:
        out = super().collect()
        if out.ok_requests > 0 and len(out.candidates) > 0:
            return out

        host = (urlparse(self.source.url).hostname or "").lower()
        fallback_url = ""
        for domain, gnews_url in _FALLBACK_QUERIES.items():
            if host == domain or host.endswith(f".{domain}"):
                fallback_url = gnews_url
                break

        if fallback_url:
            out.checked_urls.append(fallback_url)
            res = self.fetcher.fetch(fallback_url)
            if res.ok and is_feed_response(res.text, res.content_type):
                cands = parse_feed_candidates(res.text, res.final_url)
                if cands:
                    out.ok_requests += 1
                    seen = {
                        (c.url.lower(), normalize_whitespace(c.title).lower())
                        for c in out.candidates
                    }
                    for cand in cands:
                        cand.status_label = cand.status_label or f"{self.source.name} (tükör RSS)"
                        key = (cand.url.lower(), normalize_whitespace(cand.title).lower())
                        if key not in seen:
                            seen.add(key)
                            out.candidates.append(cand)
                    out.warnings.append(
                        f"A közvetlen elérés korlátozott volt ({host}); "
                        "a kontrolling hírek tartalék RSS forrásból töltődtek be."
                    )
        return out

    def parse_response(self, res, out):
        return parse_generic_response(res, out)
