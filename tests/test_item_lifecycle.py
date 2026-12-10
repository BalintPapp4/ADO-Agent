"""A tételszám életciklusa: ne hízzon (dedup) és le is csökkenhessen (retention)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ado_agent.classifier import TaxClassifier, compute_item_key
from ado_agent.config import AppConfig, get_default_sources
from ado_agent.models import LegislativeItem, RawCandidate
from ado_agent.storage import Database, compute_dedup_key


def _db(tmp_path: Path) -> Database:
    return Database(tmp_path / "lifecycle.db")


def _item(
    title: str,
    url: str,
    *,
    source_id: str = "parlament_hu",
    document_ref: str = "",
    summary: str = "",
) -> LegislativeItem:
    return LegislativeItem(
        item_key=compute_item_key(source_id, url, title),
        title=title,
        url=url,
        source_id=source_id,
        source_name="Teszt",
        jurisdiction="HU",
        summary=summary,
        document_ref=document_ref,
        relevance_score=30,
    )


def test_dedup_key_is_source_scoped():
    a = compute_dedup_key("T/100 ÁFA módosítás", "T/100", "", "parlament_hu", "https://a/1")
    b = compute_dedup_key("T/100 ÁFA módosítás", "T/100", "", "nav_gov_hu", "https://a/1")
    assert a != b, "két különböző forrás ne olvadjon össze (forrás-szűrés működjön)"


def test_dedup_key_stable_across_url_change():
    a = compute_dedup_key("T/100 ÁFA módosítás", "T/100", "szöveg", "parlament_hu", "https://a/1")
    b = compute_dedup_key("T/100 ÁFA módosítás", "T/100", "szöveg", "parlament_hu", "https://a/1?ver=2")
    assert a == b, "ugyanaz a tétel új URL-lel is ugyanaz a kulcs"


def test_dedup_key_does_not_merge_different_documents():
    a = compute_dedup_key("T/100 ÁFA módosítás", "", "", "parlament_hu", "https://a/1")
    b = compute_dedup_key("T/101 Szja módosítás", "", "", "parlament_hu", "https://a/2")
    assert a != b


def test_same_item_new_url_does_not_increase_count(tmp_path: Path):
    """A fő panasz: ugyanaz a tétel új URL-en NE növelje a számot (ne hízzon)."""
    db = _db(tmp_path)
    first = _item("T/100 ÁFA módosítás", "https://parlament.hu/iromany/100", document_ref="T/100")
    assert db.upsert_items([first]) == (1, 0)
    assert db.get_stats()["total"] == 1

    # Ugyanaz a jogszabály, másik URL-en (pl. átlinkelés / lapozás)
    same = _item("T/100 ÁFA módosítás", "https://parlament.hu/iromany/100?page=2", document_ref="T/100")
    n, u = db.upsert_items([same])
    assert (n, u) == (0, 0)
    assert db.get_stats()["total"] == 1, "a szám nem nőhet ugyanarra a tételre"


def test_genuinely_different_items_still_count(tmp_path: Path):
    db = _db(tmp_path)
    db.upsert_items([_item("T/100 ÁFA módosítás", "https://a/1", document_ref="T/100")])
    db.upsert_items([_item("T/101 Szja módosítás", "https://a/2", document_ref="T/101")])
    assert db.get_stats()["total"] == 2


def test_merge_duplicate_items_compacts_existing_db(tmp_path: Path):
    """Meglévő (duplikált) adatbázis összevonása: a szám lefelé is tudjon menni."""
    db = _db(tmp_path)
    a = _item("T/100 ÁFA módosítás", "https://parlament.hu/100", document_ref="T/100")
    db.upsert_items([a])
    # kézzel beszúrt duplikátum, mintha a régi verzió hozta volna létre (más item_key)
    dup = _item("T/100 ÁFA módosítás", "https://parlament.hu/100?mirror=1", document_ref="T/100")
    with db._lock, db._connect() as conn:
        conn.execute(
            """INSERT INTO items (item_key, title, url, source_id, source_name, jurisdiction,
                   summary, published_at, document_ref, status_label, effective_date,
                   effective_status, change_summary_json, modules_json, relevance_score,
                   is_bill, categories_json, category_names_json, matched_keywords_json,
                   content_hash, dedup_key, first_seen_at, last_seen_at, is_new, is_updated,
                   is_read, is_bookmarked, notes, raw_metadata_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "legacy_dup_key", dup.title, dup.url, dup.source_id, dup.source_name,
                dup.jurisdiction, "", "", dup.document_ref, "", "", "", "[]", '["ado"]',
                10, 0, "[]", "[]", "[]", "", compute_dedup_key(
                    dup.title, dup.document_ref, "", dup.source_id, dup.url
                ),
                "2026-01-01 00:00:00", "2026-01-01 00:00:00", 0, 0, 0, 0, "", "{}",
            ),
        )
    assert db.get_stats()["total"] == 2
    merged = db.merge_duplicate_items()
    assert merged == 1
    assert db.get_stats()["total"] == 1, "a duplikátum összevonásával a szám csökken"


def test_retention_purges_old_but_keeps_bookmarked_and_commented(tmp_path: Path):
    db = _db(tmp_path)
    old_ts = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%Y-%m-%d %H:%M:%S")

    plain = _item("T/200 Régi tétel", "https://a/200", document_ref="T/200")
    marked = _item("T/201 Régi, de kiemelt", "https://a/201", document_ref="T/201")
    commented = _item("T/202 Régi, megjegyzéssel", "https://a/202", document_ref="T/202")
    fresh = _item("T/203 Friss tétel", "https://a/203", document_ref="T/203")
    db.upsert_items([plain, marked, commented, fresh])

    db.update_item_flags(marked.item_key, is_bookmarked=True)
    db.add_comment(commented.item_key, "Fontos, nézzük át!", user_id=None, author_name="Bálint")

    with db._lock, db._connect() as conn:
        conn.execute(
            "UPDATE items SET last_seen_at = ? WHERE item_key IN (?, ?, ?)",
            (old_ts, plain.item_key, marked.item_key, commented.item_key),
        )

    removed = db.purge_old_items(365)
    assert removed == 1
    remaining = {i.item_key for i in db.query_items()}
    assert plain.item_key not in remaining
    assert marked.item_key in remaining, "a könyvjelzőzött tétel megmarad"
    assert commented.item_key in remaining, "a megjegyzéses tétel megmarad"
    assert fresh.item_key in remaining


def test_retention_disabled_never_deletes(tmp_path: Path):
    db = _db(tmp_path)
    it = _item("T/300 Régi", "https://a/300", document_ref="T/300")
    db.upsert_items([it])
    with db._lock, db._connect() as conn:
        conn.execute("UPDATE items SET last_seen_at = '2000-01-01 00:00:00'")
    assert db.purge_old_items(0) == 0
    assert db.get_stats()["total"] == 1
