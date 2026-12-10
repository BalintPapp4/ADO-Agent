"""SQLite perzisztencia az ADÓ Agent számára — találatok, felhasználók, állapotok és megjegyzések."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Iterator

from .classifier import (
    SENTENCE_SPLIT_RE,
    TaxClassifier,
    compute_effective_status,
    extract_timeline_states,
    get_module_category_ids,
    match_hungarian_search,
    normalize_whitespace,
    strip_accents,
    strip_nav_boilerplate,
)
from .models import (
    VALID_MODULES,
    LegislativeItem,
    ScanSummary,
    normalize_email,
    normalize_module,
    normalize_modules,
)


def _hu_fold(text: str) -> str:
    return strip_accents(text or "").casefold()


def _hu_compact(text: str) -> str:
    return re.sub(r"[\s\-_/.,]+", "", _hu_fold(text))


def _hu_contains(haystack: str | None, needle: str | None) -> int:
    """Ékezet-, kis/nagybetű-, kötőjel-, pont/szóköz- és jogszabály-rövidítés-toleráns magyar keresés."""
    if not needle:
        return 1
    if not haystack:
        return 0
    return 1 if match_hungarian_search(haystack, needle) else 0


def _compute_summary_diff(old_summary: str, new_summary: str, max_items: int = 3) -> list[str]:
    """Kinyeri a két szövegváltozat közötti újonnan megjelent vagy módosult részeket."""
    old_clean = strip_nav_boilerplate(old_summary)
    new_clean = strip_nav_boilerplate(new_summary)
    if not new_clean or old_clean == new_clean:
        return []

    def split_clauses(txt: str) -> list[str]:
        parts = SENTENCE_SPLIT_RE.split(txt)
        return [normalize_whitespace(p).strip(" -–:|•") for p in parts if len(normalize_whitespace(p)) >= 12]

    old_set = {c.lower() for c in split_clauses(old_clean)}
    diffs: list[str] = []
    for clause in split_clauses(new_clean):
        if clause.lower() not in old_set:
            diffs.append(f"Új / módosult szövegrész: {clause[:220]}")
            if len(diffs) >= max_items:
                break
    return diffs


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def hash_password(password: str) -> str:
    """Sózott scrypt jelszó-hash külső csomag nélkül."""
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt.encode("ascii"),
        n=16384,
        r=8,
        p=1,
        dklen=32,
    )
    return f"scrypt${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        algo, salt, expected_hex = stored_hash.split("$", 2)
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt.encode("ascii"),
            n=16384,
            r=8,
            p=1,
            dklen=32,
        )
        return hmac.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


_ISO_DATE_PREFIX_RE = re.compile(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})")


def _parse_iso_date_prefix(val: str | None) -> str:
    raw = (val or "").strip()
    if not raw:
        return ""
    m = _ISO_DATE_PREFIX_RE.search(raw)
    if m:
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return d.isoformat()
        except ValueError:
            pass
    try:
        dt = parsedate_to_datetime(raw)
        return dt.date().isoformat()
    except Exception:
        return ""


def _item_window_date(published_at: str | None, last_seen_at: str | None, first_seen_at: str | None) -> str:
    """Normalizált YYYY-MM-DD dátum időablak-szűréshez (üres published_at esetén last/first_seen_at)."""
    return (
        _parse_iso_date_prefix(published_at)
        or _parse_iso_date_prefix(last_seen_at)
        or _parse_iso_date_prefix(first_seen_at)
        or "1970-01-01"
    )


def compute_dedup_key(
    title: str,
    document_ref: str = "",
    summary: str = "",
    source_id: str = "",
    url: str = "",
) -> str:
    """Tartalom-alapú azonosító a duplikációk kiszűrésére (forráson belül).

    Egy forrás ugyanazt a jogszabályt gyakran több URL-en hozza (lapozás/tracking
    paraméter, átlinkelés). A cím + hivatkozás (+ rövid szöveg) alapján képzett kulcs
    felismeri, hogy ugyanarról a tételről van szó, így nem növeli a találatok számát.

    Óvatosan konzervatív: ha van megkülönböztető jel (document_ref vagy legalább 3 szavas
    cím), azokat használja; a puszta cím önmagában nem von össze két különböző tételt.
    A forrás azonosító is része a kulcsnak, hogy két különböző forrás (pl. njt és
    netjogtar tükör) saját tételként maradjon meg.
    """

    def _norm(text: str) -> str:
        return strip_accents(normalize_whitespace(text)).lower()

    title_n = _norm(title)
    ref = _norm(document_ref)
    src = _norm(source_id)
    words = [w for w in title_n.split(" ") if len(w) > 1]

    parts = [src, title_n]
    if ref:
        parts.append(f"ref:{ref}")
    elif len(words) >= 3:
        # elég megkülönböztető a cím; a rövid szöveg első része biztosíték a téves összevonás ellen
        parts.append(f"sum:{_norm(summary)[:160]}")
    else:
        # túl általános cím (pl. "Hírek"): URL-lel együtt, hogy ne olvadjanak össze
        parts.append(f"url:{_norm(url)}")
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


class Database:
    """Szálbiztos SQLite adattár a jogszabály-találatokhoz, felhasználókhoz és megjegyzésekhez."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.create_function("HU_CONTAINS", 2, _hu_contains)
        conn.create_function("ITEM_WINDOW_DATE", 3, _item_window_date)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS items (
                    item_key TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    url TEXT NOT NULL,
                    source_id TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    jurisdiction TEXT NOT NULL,
                    summary TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    document_ref TEXT NOT NULL DEFAULT '',
                    status_label TEXT NOT NULL DEFAULT '',
                    effective_date TEXT NOT NULL DEFAULT '',
                    effective_status TEXT NOT NULL DEFAULT '',
                    change_summary_json TEXT NOT NULL DEFAULT '[]',
                    modules_json TEXT NOT NULL DEFAULT '["ado"]',
                    relevance_score INTEGER NOT NULL DEFAULT 0,
                    is_bill INTEGER NOT NULL DEFAULT 0,
                    categories_json TEXT NOT NULL DEFAULT '[]',
                    category_names_json TEXT NOT NULL DEFAULT '[]',
                    matched_keywords_json TEXT NOT NULL DEFAULT '[]',
                    content_hash TEXT NOT NULL DEFAULT '',
                    dedup_key TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    is_new INTEGER NOT NULL DEFAULT 1,
                    is_updated INTEGER NOT NULL DEFAULT 0,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    is_bookmarked INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT '',
                    raw_metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_items_source ON items(source_id);
                CREATE INDEX IF NOT EXISTS idx_items_jurisdiction ON items(jurisdiction);
                CREATE INDEX IF NOT EXISTS idx_items_score ON items(relevance_score DESC);
                CREATE INDEX IF NOT EXISTS idx_items_last_seen ON items(last_seen_at DESC);

                CREATE TABLE IF NOT EXISTS scan_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_sources INTEGER NOT NULL,
                    succeeded_sources INTEGER NOT NULL,
                    warning_sources INTEGER NOT NULL,
                    failed_sources INTEGER NOT NULL,
                    total_matched INTEGER NOT NULL,
                    new_items INTEGER NOT NULL,
                    updated_items INTEGER NOT NULL,
                    source_results_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    display_name TEXT NOT NULL,
                    password_hash TEXT NOT NULL,
                    is_admin INTEGER NOT NULL DEFAULT 0,
                    allowed_modules TEXT NOT NULL DEFAULT '["ado"]',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_item_states (
                    user_id INTEGER NOT NULL,
                    item_key TEXT NOT NULL,
                    is_read INTEGER NOT NULL DEFAULT 0,
                    is_bookmarked INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (user_id, item_key),
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
                    FOREIGN KEY (item_key) REFERENCES items(item_key) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_uis_user ON user_item_states(user_id);

                CREATE TABLE IF NOT EXISTS notification_email_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    sent_on TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    recipients INTEGER NOT NULL DEFAULT 0,
                    item_count INTEGER NOT NULL DEFAULT 0,
                    kind TEXT NOT NULL DEFAULT 'digest'
                );

                CREATE INDEX IF NOT EXISTS idx_notif_log_day ON notification_email_log(sent_on);

                CREATE TABLE IF NOT EXISTS item_comments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    item_key TEXT NOT NULL,
                    user_id INTEGER,
                    author_name TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (item_key) REFERENCES items(item_key) ON DELETE CASCADE,
                    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_comments_item ON item_comments(item_key, id ASC);

                CREATE TABLE IF NOT EXISTS user_comment_reads (
                    viewer_key TEXT NOT NULL,
                    comment_id INTEGER NOT NULL,
                    read_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (viewer_key, comment_id),
                    FOREIGN KEY (comment_id) REFERENCES item_comments(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_ucr_viewer ON user_comment_reads(viewer_key);
                """
            )
            # Biztonságos additív sémamigráció meglévő adatbázisokhoz (adatvesztés nélkül)
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(items)").fetchall()
            }
            for col_name, col_def in (
                ("effective_date", "TEXT NOT NULL DEFAULT ''"),
                ("effective_status", "TEXT NOT NULL DEFAULT ''"),
                ("change_summary_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("modules_json", 'TEXT NOT NULL DEFAULT \'["ado"]\''),
            ):
                if col_name not in cols:
                    conn.execute(f"ALTER TABLE items ADD COLUMN {col_name} {col_def}")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_items_eff_status ON items(effective_status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_items_eff_date ON items(effective_date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_items_modules ON items(modules_json)")

            if "dedup_key" not in cols:
                conn.execute("ALTER TABLE items ADD COLUMN dedup_key TEXT NOT NULL DEFAULT ''")
                self._backfill_dedup_keys(conn)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_items_dedup ON items(dedup_key)")

            user_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(users)").fetchall()
            }
            if "allowed_modules" not in user_cols:
                conn.execute(
                    'ALTER TABLE users ADD COLUMN allowed_modules TEXT NOT NULL DEFAULT \'["ado"]\''
                )
                # Meglévő adminok alapból férjenek hozzá az Adó és a Kontrolling modulhoz is
                conn.execute(
                    'UPDATE users SET allowed_modules = \'["ado", "kontrolling"]\' WHERE is_admin = 1'
                )
            if "email" not in user_cols:
                # Értesítési e-mail cím (modul-szűrt, személyre szabott összefoglalóhoz)
                conn.execute(
                    "ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''"
                )

    def _backfill_dedup_keys(self, conn: sqlite3.Connection) -> int:
        """Meglévő sorok dedup kulcsának pótlása (migráció után, egyszer fut)."""
        rows = conn.execute(
            "SELECT item_key, title, document_ref, summary, source_id, url FROM items "
            "WHERE dedup_key = ''"
        ).fetchall()
        for row in rows:
            conn.execute(
                "UPDATE items SET dedup_key = ? WHERE item_key = ?",
                (
                    compute_dedup_key(
                        row["title"],
                        row["document_ref"] or "",
                        row["summary"] or "",
                        row["source_id"],
                        row["url"] or "",
                    ),
                    row["item_key"],
                ),
            )
        return len(rows)

    def merge_duplicate_items(self) -> int:
        """Korábbi, URL-változás miatt létrejött duplikátumok összevonása.

        Az azonos dedup kulcsú sorok közül a legrégebbit (elsőként látottat) tartja meg,
        a többit törli. A megmaradó tétel megkapja a legfrissebb címet/URL-t és a
        legmagasabb relevanciát, hogy semmi ne vesszen el.
        """
        merged = 0
        with self._lock, self._connect() as conn:
            groups = conn.execute(
                "SELECT dedup_key, source_id, COUNT(*) AS cnt FROM items "
                "WHERE dedup_key != '' GROUP BY dedup_key, source_id HAVING cnt > 1"
            ).fetchall()
            for g in groups:
                rows = conn.execute(
                    "SELECT * FROM items WHERE dedup_key = ? ORDER BY first_seen_at ASC, item_key ASC",
                    (g["dedup_key"],),
                ).fetchall()
                if len(rows) < 2:
                    continue
                keep = rows[0]
                best = max(rows, key=lambda r: (r["relevance_score"] or 0, r["last_seen_at"] or ""))
                conn.execute(
                    """UPDATE items SET title = ?, url = ?, summary = ?, document_ref = ?,
                           relevance_score = ?, is_bill = ?, published_at = ?, last_seen_at = ?,
                           status_label = ?, categories_json = ?, category_names_json = ?,
                           matched_keywords_json = ?, modules_json = ?
                       WHERE item_key = ?""",
                    (
                        best["title"],
                        best["url"],
                        best["summary"],
                        best["document_ref"],
                        max((r["relevance_score"] or 0) for r in rows),
                        best["is_bill"],
                        best["published_at"],
                        max((r["last_seen_at"] or "") for r in rows),
                        best["status_label"],
                        best["categories_json"],
                        best["category_names_json"],
                        best["matched_keywords_json"],
                        best["modules_json"],
                        keep["item_key"],
                    ),
                )
                for dup in rows[1:]:
                    # a duplikátum felhasználói állapotai (olvasott/könyvjelző/megjegyzés) átörökítése
                    conn.execute(
                        """INSERT OR IGNORE INTO user_item_states
                               (user_id, item_key, is_read, is_bookmarked, updated_at)
                           SELECT user_id, ?, is_read, is_bookmarked, updated_at
                           FROM user_item_states WHERE item_key = ?""",
                        (keep["item_key"], dup["item_key"]),
                    )
                    conn.execute(
                        "UPDATE item_comments SET item_key = ? WHERE item_key = ?",
                        (keep["item_key"], dup["item_key"]),
                    )
                    conn.execute("DELETE FROM user_item_states WHERE item_key = ?", (dup["item_key"],))
                    conn.execute("DELETE FROM items WHERE item_key = ?", (dup["item_key"],))
                    merged += 1
        return merged

    # ---------------- Értesítési napló / napi limit ----------------

    def emails_sent_on(self, day: str) -> int:
        """Hány értesítő LEVÉL ment ki az adott napon (nem címzetszám)."""
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(recipients), 0) AS total FROM notification_email_log WHERE sent_on = ?",
                (day,),
            ).fetchone()
            return int(row["total"] or 0) if row else 0

    def try_reserve_email_slots(self, day: str, count: int, daily_limit: int) -> int:
        """Atomikusan lefoglal legfeljebb `count` kimenő levelet, a napi limit szerint.

        A ``recipients`` oszlop itt a kimenő levelek darabszámát jelöli (egy levél = egy
        címzett-csoport). Visszaadja a ténylegesen lefoglalt darabszámot;
        ``daily_limit <= 0`` esetén korlátlan, de naplózza a küldést.
        """
        want = max(0, int(count))
        if want == 0:
            return 0
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            used = 0
            row = conn.execute(
                "SELECT COALESCE(SUM(recipients), 0) AS total FROM notification_email_log WHERE sent_on = ?",
                (day,),
            ).fetchone()
            if row:
                used = int(row["total"] or 0)
            allowed = want if daily_limit <= 0 else min(want, max(0, int(daily_limit) - used))
            if allowed > 0:
                conn.execute(
                    "INSERT INTO notification_email_log (sent_on, sent_at, recipients, item_count, kind) "
                    "VALUES (?, ?, ?, ?, 'digest')",
                    (day, now, allowed, 0),
                )
            return allowed

    def release_email_slots(self, day: str, count: int) -> None:
        """Sikertelen küldés esetén a lefoglalt helyek visszaadása."""
        n = max(0, int(count))
        if n <= 0:
            return
        with self._lock, self._connect() as conn:
            conn.execute(
                "DELETE FROM notification_email_log WHERE id IN ("
                "SELECT id FROM notification_email_log WHERE sent_on = ? ORDER BY id DESC LIMIT ?)",
                (day, n),
            )

    # ---------------- Felhasználók ----------------

    def _row_to_user(self, row: sqlite3.Row) -> dict[str, Any]:
        raw_mods = row["allowed_modules"] if "allowed_modules" in row.keys() else '["ado"]'
        try:
            parsed_mods = json.loads(raw_mods or '["ado"]')
        except Exception:
            parsed_mods = ["ado"]
        return {
            "id": int(row["id"]),
            "username": row["username"],
            "display_name": row["display_name"],
            "is_admin": bool(row["is_admin"]),
            "allowed_modules": normalize_modules(parsed_mods, default=["ado"]),
            "email": (row["email"] or "") if "email" in row.keys() else "",
            "created_at": row["created_at"],
        }

    def create_user(
        self,
        username: str,
        password: str,
        display_name: str = "",
        is_admin: bool = False,
        allowed_modules: list[str] | None = None,
        email: str = "",
    ) -> dict[str, Any]:
        uname = username.strip().lower()
        if not uname or len(uname) < 2:
            raise ValueError("A felhasználónév legalább 2 karakter legyen.")
        if not password or len(password) < 4:
            raise ValueError("A jelszó legalább 4 karakter legyen.")
        dname = display_name.strip() or uname
        mods = normalize_modules(
            allowed_modules,
            default=["ado", "kontrolling"] if is_admin else ["ado"],
        )
        now = utc_now_iso()
        pw_hash = hash_password(password)
        with self._lock, self._connect() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO users (username, display_name, password_hash, is_admin, allowed_modules, email, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (uname, dname, pw_hash, 1 if is_admin else 0, json.dumps(mods), normalize_email(email), now),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"A(z) '{uname}' felhasználónév már létezik.") from exc
            row = conn.execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._row_to_user(row)

    def ensure_users_from_env(self, raw_spec: str) -> int:
        """
        Felhasználók betöltése ADO_USERS környezeti változóból.
        Formátum (felhasználók között pontosvessző, modulokon belül vessző):
          felhasznalo:jelszo
          felhasznalo:jelszo:admin
          felhasznalo:jelszo:Megjelenített Név:admin
          felhasznalo:jelszo:Megjelenített Név:user:ado,kontrolling
          felhasznalo:jelszo:Megjelenített Név:user:ado:anna@ceg.hu
        Meglévő felhasználót nem ír felül.
        """
        created = 0
        if not raw_spec.strip():
            return 0
        # Vessző csak a modul-listán belül lehet; a felhasználókat pontosvessző választja el.
        if ";" in raw_spec:
            entries = [e.strip() for e in raw_spec.split(";") if e.strip()]
        else:
            entries = [e.strip() for e in raw_spec.split(",") if e.strip() and ":" in e]
        with self._lock, self._connect() as conn:
            for idx, entry in enumerate(entries):
                parts = entry.split(":")
                if len(parts) < 2:
                    continue
                uname = parts[0].strip().lower()
                pw = parts[1].strip()
                if not uname or not pw:
                    continue
                display_name = uname
                is_admin = idx == 0
                raw_mods: Any = None
                if len(parts) == 3:
                    if parts[2].strip().lower() in ("admin", "user"):
                        is_admin = parts[2].strip().lower() == "admin"
                    elif parts[2].strip():
                        display_name = parts[2].strip()
                elif len(parts) >= 4:
                    if parts[2].strip():
                        display_name = parts[2].strip()
                    is_admin = parts[3].strip().lower() == "admin"
                    if len(parts) >= 5 and parts[4].strip():
                        raw_mods = parts[4].strip()

                mods = normalize_modules(
                    raw_mods,
                    default=["ado", "kontrolling"] if is_admin else ["ado"],
                )
                raw_email = parts[5].strip() if len(parts) >= 6 else ""
                exists = conn.execute(
                    "SELECT id FROM users WHERE username = ?", (uname,)
                ).fetchone()
                if exists is None:
                    conn.execute(
                        """
                        INSERT INTO users (username, display_name, password_hash, is_admin, allowed_modules, email, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            uname,
                            display_name,
                            hash_password(pw),
                            1 if is_admin else 0,
                            json.dumps(mods),
                            normalize_email(raw_email),
                            utc_now_iso(),
                        ),
                    )
                    created += 1
        return created

    def update_user_modules(self, user_id: int, allowed_modules: list[str]) -> dict[str, Any] | None:
        mods = normalize_modules(allowed_modules, default=[])
        if not mods:
            raise ValueError("Legalább egy modult (ado vagy kontrolling) engedélyezni kell.")
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET allowed_modules = ? WHERE id = ?",
                (json.dumps(mods), user_id),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row) if row else None

    def update_user(
        self,
        user_id: int,
        display_name: str | None = None,
        email: str | None = None,
        allowed_modules: list[str] | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if display_name is not None:
            sets.append("display_name = ?")
            params.append(display_name.strip() or "Felhasználó")
        if email is not None:
            sets.append("email = ?")
            params.append(normalize_email(email))
        if allowed_modules is not None:
            mods = normalize_modules(allowed_modules, default=[])
            if not mods:
                raise ValueError("Legalább egy modult (ado vagy kontrolling) engedélyezni kell.")
            sets.append("allowed_modules = ?")
            params.append(json.dumps(mods))
        if not sets:
            return self.get_user_by_id(user_id)
        params.append(user_id)
        with self._lock, self._connect() as conn:
            cur = conn.execute(f"UPDATE users SET {', '.join(sets)} WHERE id = ?", params)
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row) if row else None

    def authenticate_user(self, username: str, password: str) -> dict[str, Any] | None:
        uname = username.strip().lower()
        if not uname or not password:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM users WHERE username = ?", (uname,)
            ).fetchone()
            if row is None:
                return None
            if not verify_password(password, row["password_hash"]):
                return None
            return self._row_to_user(row)

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            return self._row_to_user(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM users ORDER BY is_admin DESC, username ASC").fetchall()
            return [self._row_to_user(r) for r in rows]

    def delete_user(self, user_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
            return cur.rowcount > 0

    def update_user_password(self, user_id: int, new_password: str) -> bool:
        if not new_password or len(new_password) < 4:
            raise ValueError("A jelszó legalább 4 karakter legyen.")
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE users SET password_hash = ? WHERE id = ?",
                (hash_password(new_password), user_id),
            )
            return cur.rowcount > 0

    # ---------------- Elemek és futások ----------------

    def upsert_items(self, items: list[LegislativeItem], seen_at: str | None = None) -> tuple[int, int]:
        """Elemek mentése, visszaadva az (új_db, frissült_db) párost.

        A mentés tartalom-alapú dedup kulccsal dolgozik: ha ugyanaz a jogszabály más
        URL-en vagy másik forrásból érkezik, a meglévő sort frissíti (nem növeli a számot).
        """
        now = seen_at or utc_now_iso()
        new_count = 0
        updated_count = 0

        with self._lock, self._connect() as conn:
            for item in items:
                item.summary = strip_nav_boilerplate(item.summary)
                dedup_key = compute_dedup_key(
                    item.title, item.document_ref, item.summary, item.source_id, item.url
                )
                existing = conn.execute(
                    """
                    SELECT item_key, content_hash, first_seen_at, is_read, is_bookmarked, notes,
                           summary, effective_date, effective_status, change_summary_json,
                           relevance_score, last_seen_at
                    FROM items WHERE item_key = ?
                    """,
                    (item.item_key,),
                ).fetchone()

                # Ugyanaz a jogszabály más URL-en / másik forrásból: ne duplikáljunk.
                # (A régi sor átveszi a friss adatokat, a szám nem nő.)
                if existing is None and dedup_key:
                    dup = conn.execute(
                        """
                        SELECT item_key, content_hash, first_seen_at, is_read, is_bookmarked,
                               notes, summary, effective_date, effective_status,
                               change_summary_json, relevance_score, last_seen_at
                        FROM items WHERE dedup_key = ? ORDER BY first_seen_at ASC LIMIT 1
                        """,
                        (dedup_key,),
                    ).fetchone()
                    if dup is not None:
                        existing = dup
                        merged_into = dup["item_key"]
                        item.item_key = merged_into
                        conn.execute(
                            "UPDATE items SET url = ?, source_id = ?, source_name = ?, "
                            "jurisdiction = ?, dedup_key = ? WHERE item_key = ?",
                            (
                                item.url,
                                item.source_id,
                                item.source_name,
                                item.jurisdiction,
                                dedup_key,
                                merged_into,
                            ),
                        )

                if existing is None:
                    new_count += 1
                    item.first_seen_at = now
                    item.last_seen_at = now
                    item.is_new = True
                    item.is_updated = False
                    conn.execute(
                        """
                        INSERT INTO items (
                            item_key, title, url, source_id, source_name, jurisdiction,
                            summary, published_at, document_ref, status_label,
                            effective_date, effective_status, change_summary_json, modules_json,
                            relevance_score, is_bill, categories_json, category_names_json,
                            matched_keywords_json, content_hash, dedup_key, first_seen_at, last_seen_at,
                            is_new, is_updated, is_read, is_bookmarked, notes, raw_metadata_json
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, 0, '', ?)
                        """,
                        (
                            item.item_key,
                            item.title,
                            item.url,
                            item.source_id,
                            item.source_name,
                            item.jurisdiction,
                            item.summary,
                            item.published_at,
                            item.document_ref,
                            item.status_label,
                            item.effective_date,
                            item.effective_status,
                            json.dumps(item.change_summary, ensure_ascii=False),
                            json.dumps(normalize_modules(item.modules), ensure_ascii=False),
                            item.relevance_score,
                            1 if item.is_bill else 0,
                            json.dumps(item.categories, ensure_ascii=False),
                            json.dumps(item.category_names, ensure_ascii=False),
                            json.dumps(item.matched_keywords, ensure_ascii=False),
                            item.content_hash,
                            dedup_key,
                            now,
                            now,
                            json.dumps(item.raw_metadata, ensure_ascii=False),
                        ),
                    )
                else:
                    changed = existing["content_hash"] != item.content_hash
                    old_eff_status = existing["effective_status"] or ""
                    eff_date = item.effective_date or (existing["effective_date"] or "")
                    eff_status = item.effective_status or compute_effective_status(eff_date)
                    became_in_force = old_eff_status == "upcoming" and eff_status == "in_force"

                    existing_changes = json.loads(existing["change_summary_json"] or "[]")
                    diff_notes = _compute_summary_diff(existing["summary"], item.summary) if changed else []
                    merged_changes: list[str] = []
                    for c in (diff_notes + list(item.change_summary) + (existing_changes if not changed else [])):
                        if c and c not in merged_changes:
                            merged_changes.append(c)
                    merged_changes = merged_changes[:6]
                    if became_in_force and not any("Hatályba lépett" in c for c in merged_changes):
                        merged_changes.insert(0, f"Hatályba lépett ({eff_date})")

                    if changed or became_in_force:
                        updated_count += 1

                    item.effective_date = eff_date
                    item.effective_status = eff_status
                    item.change_summary = merged_changes
                    item.first_seen_at = existing["first_seen_at"]
                    item.last_seen_at = now
                    item.is_new = False
                    item.is_updated = changed or became_in_force
                    item.is_read = False if (changed or became_in_force) else bool(existing["is_read"])
                    item.is_bookmarked = bool(existing["is_bookmarked"])
                    item.notes = existing["notes"]

                    conn.execute(
                        """
                        UPDATE items SET
                            title = ?,
                            url = ?,
                            source_name = ?,
                            jurisdiction = ?,
                            summary = ?,
                            published_at = ?,
                            document_ref = ?,
                            status_label = ?,
                            effective_date = ?,
                            effective_status = ?,
                            change_summary_json = ?,
                            modules_json = ?,
                            relevance_score = ?,
                            is_bill = ?,
                            categories_json = ?,
                            category_names_json = ?,
                            matched_keywords_json = ?,
                            content_hash = ?,
                            dedup_key = ?,
                            last_seen_at = ?,
                            is_new = 0,
                            is_updated = ?,
                            is_read = ?,
                            raw_metadata_json = ?
                        WHERE item_key = ?
                        """,
                        (
                            item.title,
                            item.url,
                            item.source_name,
                            item.jurisdiction,
                            item.summary,
                            item.published_at,
                            item.document_ref,
                            item.status_label,
                            item.effective_date,
                            item.effective_status,
                            json.dumps(item.change_summary, ensure_ascii=False),
                            json.dumps(normalize_modules(item.modules), ensure_ascii=False),
                            item.relevance_score,
                            1 if item.is_bill else 0,
                            json.dumps(item.categories, ensure_ascii=False),
                            json.dumps(item.category_names, ensure_ascii=False),
                            json.dumps(item.matched_keywords, ensure_ascii=False),
                            item.content_hash,
                            dedup_key,
                            now,
                            1 if item.is_updated else 0,
                            0 if item.is_updated else int(existing["is_read"]),
                            json.dumps(item.raw_metadata, ensure_ascii=False),
                            item.item_key,
                        ),
                    )
                    if item.is_updated:
                        conn.execute(
                            "UPDATE user_item_states SET is_read = 0, updated_at = ? WHERE item_key = ?",
                            (now, item.item_key),
                        )
        return new_count, updated_count

    def sync_effective_transitions(self, today: date | None = None) -> int:
        """Frissíti a hatálybalépési állapotokat: ha eljött a hatálybalépés napja, 'in_force' + FRISSÜLT jelzést ad."""
        ref_today = today or date.today()
        now = utc_now_iso()
        promoted = 0

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT item_key, effective_date, effective_status, change_summary_json
                FROM items
                WHERE effective_date != ''
                """
            ).fetchall()

            for row in rows:
                eff_date = row["effective_date"]
                old_status = row["effective_status"] or ""
                new_status = compute_effective_status(eff_date, today=ref_today)
                if old_status == new_status:
                    continue

                changes = json.loads(row["change_summary_json"] or "[]")
                if old_status == "upcoming" and new_status == "in_force":
                    promoted += 1
                    note = f"Hatályba lépett ({eff_date})"
                    if note not in changes:
                        changes.insert(0, note)
                    conn.execute(
                        """
                        UPDATE items SET
                            effective_status = ?,
                            change_summary_json = ?,
                            is_updated = 1,
                            is_read = 0,
                            last_seen_at = ?
                        WHERE item_key = ?
                        """,
                        (new_status, json.dumps(changes[:6], ensure_ascii=False), now, row["item_key"]),
                    )
                    conn.execute(
                        "UPDATE user_item_states SET is_read = 0, updated_at = ? WHERE item_key = ?",
                        (now, row["item_key"]),
                    )
                else:
                    conn.execute(
                        "UPDATE items SET effective_status = ? WHERE item_key = ?",
                        (new_status, row["item_key"]),
                    )
        return promoted

    def save_scan_run(self, summary: ScanSummary) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO scan_runs (
                    started_at, finished_at, status,
                    total_sources, succeeded_sources, warning_sources, failed_sources,
                    total_matched, new_items, updated_items, source_results_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    summary.started_at,
                    summary.finished_at,
                    summary.status,
                    summary.total_sources,
                    summary.succeeded_sources,
                    summary.warning_sources,
                    summary.failed_sources,
                    summary.total_matched,
                    summary.new_items,
                    summary.updated_items,
                    json.dumps([r.to_dict() for r in summary.source_results], ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def get_latest_scan_run(self) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            return self._row_to_run(row)

    def get_scan_history(self, limit: int = 15) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM scan_runs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def _row_to_run(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "status": row["status"],
            "total_sources": row["total_sources"],
            "succeeded_sources": row["succeeded_sources"],
            "warning_sources": row["warning_sources"],
            "failed_sources": row["failed_sources"],
            "total_matched": row["total_matched"],
            "new_items": row["new_items"],
            "updated_items": row["updated_items"],
            "source_results": json.loads(row["source_results_json"] or "[]"),
        }

    # ---------------- Megjegyzések ----------------

    @staticmethod
    def _viewer_key(user_id: int | None) -> str:
        return str(user_id) if user_id is not None else "local"

    def add_comment(
        self,
        item_key: str,
        body: str,
        user_id: int | None,
        author_name: str,
    ) -> dict[str, Any] | None:
        text = body.strip()
        if not text:
            raise ValueError("A megjegyzés nem lehet üres.")
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            exists = conn.execute("SELECT 1 FROM items WHERE item_key = ?", (item_key,)).fetchone()
            if exists is None:
                return None
            cur = conn.execute(
                """
                INSERT INTO item_comments (item_key, user_id, author_name, body, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (item_key, user_id, author_name.strip() or "Felhasználó", text, now),
            )
            cid = int(cur.lastrowid)
            conn.execute(
                """
                INSERT OR IGNORE INTO user_comment_reads (viewer_key, comment_id, read_at)
                VALUES (?, ?, ?)
                """,
                (self._viewer_key(user_id), cid, now),
            )
            row = conn.execute("SELECT * FROM item_comments WHERE id = ?", (cid,)).fetchone()
            return {
                "id": int(row["id"]),
                "item_key": row["item_key"],
                "user_id": row["user_id"],
                "author_name": row["author_name"],
                "body": row["body"],
                "created_at": row["created_at"],
            }

    def get_comment_alerts(
        self,
        viewer_user_id: int | None = None,
        limit: int = 50,
        module: str = "",
    ) -> dict[str, Any]:
        """Visszaadja a legfrissebb megjegyzéseket és az olvasatlan értesítések számát (modulra szűrve)."""
        vkey = self._viewer_key(viewer_user_id)
        mod = normalize_module(module, default="") if module else ""
        mod_clause = "AND it.modules_json LIKE ?" if mod in VALID_MODULES else ""
        mod_params: list[Any] = [f'%"{mod}"%'] if mod in VALID_MODULES else []

        with self._lock, self._connect() as conn:
            if viewer_user_id is not None:
                unread_sql = f"""
                    SELECT COUNT(*) AS cnt
                    FROM item_comments ic
                    JOIN items it ON it.item_key = ic.item_key
                    LEFT JOIN user_comment_reads ucr
                      ON ucr.comment_id = ic.id AND ucr.viewer_key = ?
                    WHERE ucr.comment_id IS NULL
                      AND (ic.user_id IS NULL OR ic.user_id != ?)
                      {mod_clause}
                """
                unread_count = int(
                    conn.execute(unread_sql, [vkey, viewer_user_id, *mod_params]).fetchone()["cnt"]
                )
                rows = conn.execute(
                    f"""
                    SELECT ic.id, ic.item_key, ic.user_id, ic.author_name, ic.body, ic.created_at,
                           it.title AS item_title, it.url AS item_url,
                           it.document_ref AS item_document_ref, it.source_name AS item_source_name,
                           CASE WHEN ucr.comment_id IS NULL AND (ic.user_id IS NULL OR ic.user_id != ?)
                                THEN 1 ELSE 0 END AS is_unread
                    FROM item_comments ic
                    JOIN items it ON it.item_key = ic.item_key
                    LEFT JOIN user_comment_reads ucr
                      ON ucr.comment_id = ic.id AND ucr.viewer_key = ?
                    WHERE 1=1 {mod_clause}
                    ORDER BY is_unread DESC, ic.id DESC
                    LIMIT ?
                    """,
                    [viewer_user_id, vkey, *mod_params, limit],
                ).fetchall()
            else:
                unread_sql = f"""
                    SELECT COUNT(*) AS cnt
                    FROM item_comments ic
                    JOIN items it ON it.item_key = ic.item_key
                    LEFT JOIN user_comment_reads ucr
                      ON ucr.comment_id = ic.id AND ucr.viewer_key = ?
                    WHERE ucr.comment_id IS NULL
                      {mod_clause}
                """
                unread_count = int(
                    conn.execute(unread_sql, [vkey, *mod_params]).fetchone()["cnt"]
                )
                rows = conn.execute(
                    f"""
                    SELECT ic.id, ic.item_key, ic.user_id, ic.author_name, ic.body, ic.created_at,
                           it.title AS item_title, it.url AS item_url,
                           it.document_ref AS item_document_ref, it.source_name AS item_source_name,
                           CASE WHEN ucr.comment_id IS NULL THEN 1 ELSE 0 END AS is_unread
                    FROM item_comments ic
                    JOIN items it ON it.item_key = ic.item_key
                    LEFT JOIN user_comment_reads ucr
                      ON ucr.comment_id = ic.id AND ucr.viewer_key = ?
                    WHERE 1=1 {mod_clause}
                    ORDER BY is_unread DESC, ic.id DESC
                    LIMIT ?
                    """,
                    [vkey, *mod_params, limit],
                ).fetchall()

        comments = [
            {
                "id": int(r["id"]),
                "item_key": r["item_key"],
                "user_id": r["user_id"],
                "author_name": r["author_name"],
                "body": r["body"],
                "created_at": r["created_at"],
                "item_title": r["item_title"],
                "item_url": r["item_url"],
                "item_document_ref": r["item_document_ref"],
                "item_source_name": r["item_source_name"],
                "is_unread": bool(r["is_unread"]),
            }
            for r in rows
        ]
        return {"unread_count": unread_count, "comments": comments}

    def mark_comments_read(
        self,
        viewer_user_id: int | None = None,
        comment_id: int | None = None,
        module: str = "",
    ) -> int:
        """Egy vagy az összes megjegyzés olvasottnak jelölése az aktuális felhasználónál."""
        vkey = self._viewer_key(viewer_user_id)
        mod = normalize_module(module, default="") if module else ""
        now = utc_now_iso()
        with self._lock, self._connect() as conn:
            if comment_id is not None:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO user_comment_reads (viewer_key, comment_id, read_at)
                    SELECT ?, id, ? FROM item_comments WHERE id = ?
                    """,
                    (vkey, now, int(comment_id)),
                )
                return cur.rowcount
            if mod in VALID_MODULES:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO user_comment_reads (viewer_key, comment_id, read_at)
                    SELECT ?, ic.id, ?
                    FROM item_comments ic
                    JOIN items it ON it.item_key = ic.item_key
                    WHERE it.modules_json LIKE ?
                    """,
                    (vkey, now, f'%"{mod}"%'),
                )
                return cur.rowcount
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO user_comment_reads (viewer_key, comment_id, read_at)
                SELECT ?, id, ? FROM item_comments
                """,
                (vkey, now),
            )
            return cur.rowcount

    def get_item_summary_and_modules(self, item_key: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT item_key, title, url, source_name, document_ref, modules_json FROM items WHERE item_key = ?",
                (item_key,),
            ).fetchone()
            if row is None:
                return None
            return {
                "item_key": row["item_key"],
                "title": row["title"],
                "url": row["url"],
                "source_name": row["source_name"],
                "document_ref": row["document_ref"],
                "modules": normalize_modules(json.loads(row["modules_json"] or '["ado"]')),
            }

    def delete_comment(
        self,
        comment_id: int,
        requester_user_id: int | None = None,
        is_admin: bool = False,
    ) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT id, user_id FROM item_comments WHERE id = ?", (comment_id,)).fetchone()
            if row is None:
                return False
            if requester_user_id is not None and not is_admin and row["user_id"] != requester_user_id:
                raise PermissionError("Csak a saját megjegyzésedet törölheted.")
            cur = conn.execute("DELETE FROM item_comments WHERE id = ?", (comment_id,))
            return cur.rowcount > 0

    def _get_comments_map(self, conn: sqlite3.Connection, item_keys: list[str]) -> dict[str, list[dict[str, Any]]]:
        if not item_keys:
            return {}
        placeholders = ",".join("?" for _ in item_keys)
        rows = conn.execute(
            f"SELECT * FROM item_comments WHERE item_key IN ({placeholders}) ORDER BY id ASC",
            item_keys,
        ).fetchall()
        result: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            result.setdefault(r["item_key"], []).append(
                {
                    "id": int(r["id"]),
                    "item_key": r["item_key"],
                    "user_id": r["user_id"],
                    "author_name": r["author_name"],
                    "body": r["body"],
                    "created_at": r["created_at"],
                }
            )
        return result

    # ---------------- Lekérdezés és állapotok ----------------

    def query_items(
        self,
        jurisdiction: str = "",
        category: str = "",
        source_id: str = "",
        search: str = "",
        only_new: bool = False,
        only_unread: bool = False,
        only_read: bool = False,
        only_bills: bool = False,
        only_bookmarked: bool = False,
        only_effective_changes: bool = False,
        module: str = "",
        days: int | None = None,
        sort_by: str = "relevance",
        limit: int = 500,
        user_id: int | None = None,
    ) -> list[LegislativeItem]:
        clauses: list[str] = []
        params: list[Any] = []

        if user_id is not None:
            select_sql = (
                "SELECT items.*, COALESCE(uis.is_read, 0) AS u_is_read, "
                "COALESCE(uis.is_bookmarked, 0) AS u_is_bookmarked "
                "FROM items LEFT JOIN user_item_states uis "
                "ON uis.item_key = items.item_key AND uis.user_id = ?"
            )
            params.append(user_id)
            read_expr = "COALESCE(uis.is_read, 0)"
            bm_expr = "COALESCE(uis.is_bookmarked, 0)"
            new_expr = "(CASE WHEN COALESCE(uis.is_read, 0) = 0 AND items.is_new = 1 THEN 1 ELSE 0 END)"
            upd_expr = "(CASE WHEN COALESCE(uis.is_read, 0) = 0 AND items.is_updated = 1 THEN 1 ELSE 0 END)"
        else:
            select_sql = "SELECT items.* FROM items"
            read_expr = "items.is_read"
            bm_expr = "items.is_bookmarked"
            new_expr = "items.is_new"
            upd_expr = "items.is_updated"

        mod = normalize_module(module, default="") if module else ""
        if mod in VALID_MODULES:
            clauses.append("items.modules_json LIKE ?")
            params.append(f'%"{mod}"%')
        if days is not None and int(days) > 0:
            cutoff = (date.today() - timedelta(days=int(days))).isoformat()
            clauses.append(
                "ITEM_WINDOW_DATE(items.published_at, items.last_seen_at, items.first_seen_at) >= ?"
            )
            params.append(cutoff)
        if jurisdiction and jurisdiction.upper() in ("HU", "EU"):
            clauses.append("items.jurisdiction = ?")
            params.append(jurisdiction.upper())
        if source_id:
            clauses.append("items.source_id = ?")
            params.append(source_id)
        if only_new:
            clauses.append(f"({new_expr} = 1 OR {upd_expr} = 1)")
        if only_unread:
            clauses.append(f"{read_expr} = 0")
        if only_read:
            clauses.append(f"{read_expr} = 1")
        if only_bills:
            clauses.append("items.is_bill = 1")
        if only_bookmarked:
            clauses.append(f"{bm_expr} = 1")
        if only_effective_changes:
            clauses.append("items.effective_status IN ('upcoming', 'in_force')")
        if category:
            clauses.append("items.categories_json LIKE ?")
            params.append(f'%"{category}"%')
        if search and search.strip():
            q = search.strip()
            clauses.append(
                "(HU_CONTAINS(items.title || ' ' || items.summary || ' ' || items.document_ref "
                "|| ' ' || items.source_name || ' ' || items.matched_keywords_json "
                "|| ' ' || items.change_summary_json || ' ' || items.notes, ?) "
                "OR EXISTS (SELECT 1 FROM item_comments ic WHERE ic.item_key = items.item_key AND HU_CONTAINS(ic.body, ?)))"
            )
            params.extend([q, q])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        if sort_by == "newest":
            order = f"ORDER BY {new_expr} DESC, {upd_expr} DESC, items.first_seen_at DESC, items.relevance_score DESC"
        elif sort_by == "published":
            order = "ORDER BY items.published_at DESC, items.relevance_score DESC, items.first_seen_at DESC"
        elif sort_by == "effective_date":
            order = (
                "ORDER BY CASE WHEN items.effective_status = 'upcoming' THEN 0 "
                "WHEN items.effective_status = 'in_force' THEN 1 ELSE 2 END ASC, "
                "CASE WHEN items.effective_date = '' THEN '9999-12-31' ELSE items.effective_date END ASC, "
                "items.relevance_score DESC"
            )
        else:
            order = (
                f"ORDER BY {bm_expr} DESC, {new_expr} DESC, {upd_expr} DESC, "
                "items.relevance_score DESC, items.last_seen_at DESC"
            )

        sql = f"{select_sql} {where} {order} LIMIT ?"
        params.append(limit)

        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            keys = [r["item_key"] for r in rows]
            comments_map = self._get_comments_map(conn, keys)
            return [
                self._row_to_item(r, comments=comments_map.get(r["item_key"], []), per_user=(user_id is not None))
                for r in rows
            ]

    def _row_to_item(
        self,
        row: sqlite3.Row,
        comments: list[dict[str, Any]] | None = None,
        per_user: bool = False,
    ) -> LegislativeItem:
        if per_user:
            eff_read = bool(row["u_is_read"])
            eff_bookmarked = bool(row["u_is_bookmarked"])
            eff_new = bool(row["is_new"]) and not eff_read
            eff_updated = bool(row["is_updated"]) and not eff_read
        else:
            eff_read = bool(row["is_read"])
            eff_bookmarked = bool(row["is_bookmarked"])
            eff_new = bool(row["is_new"])
            eff_updated = bool(row["is_updated"])

        eff_date = row["effective_date"] if "effective_date" in row.keys() else ""
        eff_status = row["effective_status"] if "effective_status" in row.keys() else ""
        if eff_date and not eff_status:
            eff_status = compute_effective_status(eff_date)
        raw_changes = row["change_summary_json"] if "change_summary_json" in row.keys() else "[]"
        clean_changes = [
            strip_nav_boilerplate(c)
            for c in json.loads(raw_changes or "[]")
            if strip_nav_boilerplate(c) and not re.match(r"^\d{1,2}\.\)\s", strip_nav_boilerplate(c))
        ]
        raw_modules = row["modules_json"] if "modules_json" in row.keys() else '["ado"]'
        modules = normalize_modules(json.loads(raw_modules or '["ado"]'))

        return LegislativeItem(
            item_key=row["item_key"],
            title=row["title"],
            url=row["url"],
            source_id=row["source_id"],
            source_name=row["source_name"],
            jurisdiction=row["jurisdiction"],
            summary=strip_nav_boilerplate(row["summary"]),
            published_at=row["published_at"],
            document_ref=row["document_ref"],
            status_label=row["status_label"],
            effective_date=eff_date,
            effective_status=eff_status,
            change_summary=clean_changes,
            modules=modules,
            relevance_score=int(row["relevance_score"]),
            is_bill=bool(row["is_bill"]),
            categories=json.loads(row["categories_json"] or "[]"),
            category_names=json.loads(row["category_names_json"] or "[]"),
            matched_keywords=json.loads(row["matched_keywords_json"] or "[]"),
            content_hash=row["content_hash"],
            first_seen_at=row["first_seen_at"],
            last_seen_at=row["last_seen_at"],
            is_new=eff_new,
            is_updated=eff_updated,
            is_read=eff_read,
            is_bookmarked=eff_bookmarked,
            notes=row["notes"] or "",
            comments=comments or [],
            raw_metadata=json.loads(row["raw_metadata_json"] or "{}"),
        )

    def update_item_flags(
        self,
        item_key: str,
        is_read: bool | None = None,
        is_bookmarked: bool | None = None,
        notes: str | None = None,
        user_id: int | None = None,
    ) -> bool:
        if user_id is not None:
            now = utc_now_iso()
            with self._lock, self._connect() as conn:
                exists = conn.execute("SELECT 1 FROM items WHERE item_key = ?", (item_key,)).fetchone()
                if exists is None:
                    return False
                if is_read is not None or is_bookmarked is not None:
                    cur_state = conn.execute(
                        "SELECT is_read, is_bookmarked FROM user_item_states WHERE user_id = ? AND item_key = ?",
                        (user_id, item_key),
                    ).fetchone()
                    new_read = int(is_read) if is_read is not None else (int(cur_state["is_read"]) if cur_state else 0)
                    new_bm = (
                        int(is_bookmarked)
                        if is_bookmarked is not None
                        else (int(cur_state["is_bookmarked"]) if cur_state else 0)
                    )
                    conn.execute(
                        """
                        INSERT INTO user_item_states (user_id, item_key, is_read, is_bookmarked, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(user_id, item_key) DO UPDATE SET
                            is_read = excluded.is_read,
                            is_bookmarked = excluded.is_bookmarked,
                            updated_at = excluded.updated_at
                        """,
                        (user_id, item_key, new_read, new_bm, now),
                    )
                if notes is not None:
                    conn.execute("UPDATE items SET notes = ? WHERE item_key = ?", (notes, item_key))
                return True

        updates: list[str] = []
        params: list[Any] = []
        if is_read is not None:
            updates.append("is_read = ?")
            params.append(1 if is_read else 0)
            if is_read:
                updates.append("is_new = 0")
                updates.append("is_updated = 0")
        if is_bookmarked is not None:
            updates.append("is_bookmarked = ?")
            params.append(1 if is_bookmarked else 0)
        if notes is not None:
            updates.append("notes = ?")
            params.append(notes)

        if not updates:
            return False
        params.append(item_key)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"UPDATE items SET {', '.join(updates)} WHERE item_key = ?",
                params,
            )
            return cur.rowcount > 0

    def mark_all_read(self, user_id: int | None = None, module: str = "") -> int:
        mod = normalize_module(module, default="") if module else ""
        mod_where = " WHERE modules_json LIKE ?" if mod in VALID_MODULES else ""
        mod_params: list[Any] = [f'%"{mod}"%'] if mod in VALID_MODULES else []
        if user_id is not None:
            now = utc_now_iso()
            with self._lock, self._connect() as conn:
                cur = conn.execute(
                    f"""
                    INSERT INTO user_item_states (user_id, item_key, is_read, is_bookmarked, updated_at)
                    SELECT ?, item_key, 1, 0, ? FROM items{mod_where}
                    ON CONFLICT(user_id, item_key) DO UPDATE SET
                        is_read = 1,
                        updated_at = excluded.updated_at
                    """,
                    [user_id, now, *mod_params],
                )
                return cur.rowcount
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"UPDATE items SET is_read = 1, is_new = 0, is_updated = 0{mod_where}",
                mod_params,
            )
            return cur.rowcount

    def clear_items(self) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM items")
            return cur.rowcount

    def purge_old_items(self, retention_days: int) -> int:
        """Lejárt tételek törlése, hogy az „Összes találat” szám ne hízzon a végtelenségig.

        A ``retention_days`` napnál régebben nem látott (``last_seen_at``) tételeket törli,
        kivéve a könyvjelzőzött (kiemelt) és megjegyzéssel ellátott tételeket – azok
        megmaradnak, mert a felhasználó munkáját képviselik. 0 = soha nem töröl.
        """
        days = int(retention_days or 0)
        if days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        with self._lock, self._connect() as conn:
            keep_sql = (
                "SELECT item_key FROM items WHERE last_seen_at < ? "
                "AND is_bookmarked = 0 "
                "AND item_key NOT IN (SELECT DISTINCT item_key FROM item_comments) "
                "AND item_key NOT IN (SELECT item_key FROM user_item_states WHERE is_bookmarked = 1)"
            )
            keys = [r["item_key"] for r in conn.execute(keep_sql, (cutoff,)).fetchall()]
            if not keys:
                return 0
            removed = 0
            for key in keys:
                conn.execute("DELETE FROM user_item_states WHERE item_key = ?", (key,))
                conn.execute("DELETE FROM items WHERE item_key = ?", (key,))
                removed += 1
            return removed

    def reclassify_items(
        self,
        classifier: TaxClassifier,
        source_tax_context: dict[str, bool] | None = None,
        source_names: dict[str, str] | None = None,
        controlling_classifier: TaxClassifier | None = None,
        source_modules: dict[str, list[str]] | None = None,
    ) -> dict[str, int]:
        """Meglévő tárolt elemek újracímkézése (mindkét modul osztályozójával) állapotok megőrzésével."""
        tax_ctx = source_tax_context or {}
        src_names = source_names or {}
        src_mods_map = source_modules or {}
        ado_cat_ids = get_module_category_ids("ado")
        ctrl_cat_ids = get_module_category_ids("kontrolling")
        updated_rows = 0
        custom_matched = 0

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT item_key, title, url, source_id, source_name, jurisdiction,
                       summary, document_ref, relevance_score, is_bill,
                       effective_date, effective_status, change_summary_json, modules_json,
                       categories_json, category_names_json, matched_keywords_json,
                       raw_metadata_json
                FROM items
                """
            ).fetchall()

            for row in rows:
                old_cats = json.loads(row["categories_json"] or "[]")
                old_cat_names = json.loads(row["category_names_json"] or "[]")
                old_kws = json.loads(row["matched_keywords_json"] or "[]")
                old_modules = normalize_modules(json.loads(row["modules_json"] or '["ado"]'))
                old_summary = row["summary"] or ""
                clean_summary = strip_nav_boilerplate(old_summary)
                allowed_mods = normalize_modules(src_mods_map.get(row["source_id"], old_modules))

                always_tax = bool(
                    tax_ctx.get(row["source_id"], "NAV / adóhatósági tájékoztató" in old_kws)
                )
                ado_res = (
                    classifier.classify(
                        title=row["title"],
                        summary=clean_summary,
                        url=row["url"],
                        jurisdiction=row["jurisdiction"],
                        always_include_tax_context=always_tax,
                    )
                    if "ado" in allowed_mods
                    else None
                )
                ctrl_res = (
                    controlling_classifier.classify(
                        title=row["title"],
                        summary=clean_summary,
                        url=row["url"],
                        jurisdiction=row["jurisdiction"],
                        always_include_tax_context=False,
                    )
                    if controlling_classifier is not None and "kontrolling" in allowed_mods
                    else None
                )

                new_cats: list[str] = []
                new_cat_names: list[str] = []
                seen_cats: set[str] = set()
                new_kws: list[str] = []
                seen_kws: set[str] = set()
                new_modules: list[str] = []
                scores: list[int] = []
                bill_flags: list[bool] = []
                doc_refs: list[str] = []
                eff_dates: list[str] = []
                eff_statuses: list[str] = []
                res_changes: list[str] = []

                def _append_cat(cid: str, cname: str) -> None:
                    if cid not in seen_cats:
                        seen_cats.add(cid)
                        new_cats.append(cid)
                        new_cat_names.append(cname)

                def _consume_result(mod_name: str, res_obj: Any) -> None:
                    if mod_name not in new_modules:
                        new_modules.append(mod_name)
                    for m in res_obj.category_matches:
                        _append_cat(m.category_id, m.category_name)
                    for kw in res_obj.matched_keywords:
                        if kw not in seen_kws:
                            seen_kws.add(kw)
                            new_kws.append(kw)
                    scores.append(int(res_obj.relevance_score))
                    bill_flags.append(bool(res_obj.is_bill))
                    if res_obj.document_ref:
                        doc_refs.append(res_obj.document_ref)
                    if res_obj.effective_date:
                        eff_dates.append(res_obj.effective_date)
                    if res_obj.effective_status:
                        eff_statuses.append(res_obj.effective_status)
                    res_changes.extend(res_obj.change_summary)

                if ado_res is not None and ado_res.relevant:
                    _consume_result("ado", ado_res)
                elif ado_res is None:
                    # A forrás nem tartozik az Adó modulhoz, vagy nem futott rá Adó osztályozás
                    pass

                if ctrl_res is not None and ctrl_res.relevant:
                    _consume_result("kontrolling", ctrl_res)
                elif controlling_classifier is None:
                    # Régi egylépcsős hívó esetén tartsuk meg a meglévő Kontrolling címkéket/modult
                    had_ctrl_cats = False
                    for cid, cname in zip(old_cats, old_cat_names):
                        if cid in ctrl_cat_ids:
                            _append_cat(cid, cname)
                            had_ctrl_cats = True
                    if "kontrolling" in old_modules or had_ctrl_cats:
                        if "kontrolling" not in new_modules:
                            new_modules.append("kontrolling")

                if not new_cats:
                    # Ha korábban csak törölt egyéni kulcsszó miatt volt releváns, ne töröljük a sort
                    # (olvasottság/megjegyzések megmaradnak), csak távolítsuk el az 'egyeni*' címkét.
                    for cid, cname in zip(old_cats, old_cat_names):
                        if cid not in ("egyeni", "egyeni_ctrl"):
                            _append_cat(cid, cname)
                    new_kws = list(old_kws)
                    new_score = int(row["relevance_score"])
                    new_bill = int(row["is_bill"])
                    new_doc_ref = row["document_ref"]
                    if not new_modules:
                        new_modules = list(old_modules)
                else:
                    new_score = max(scores) if scores else int(row["relevance_score"])
                    new_bill = 1 if (any(bill_flags) or (not scores and row["is_bill"])) else 0
                    new_doc_ref = (doc_refs[0] if doc_refs else "") or row["document_ref"]
                    for kw in old_kws:
                        if controlling_classifier is None and "kontrolling" in new_modules and kw not in seen_kws:
                            if kw not in classifier.custom_keywords:
                                seen_kws.add(kw)
                                new_kws.append(kw)

                new_modules = normalize_modules(new_modules or old_modules)

                old_eff_date = row["effective_date"] or ""
                cand_eff_date = (eff_dates[0] if eff_dates else "") or (
                    ado_res.effective_date if ado_res else ""
                ) or (ctrl_res.effective_date if ctrl_res else "")
                new_eff_date = cand_eff_date or old_eff_date
                old_eff_status = row["effective_status"] or ""
                cand_eff_status = (eff_statuses[0] if eff_statuses else "") or (
                    ado_res.effective_status if ado_res else ""
                ) or (ctrl_res.effective_status if ctrl_res else "")
                new_eff_status = cand_eff_status or compute_effective_status(new_eff_date)
                old_changes = json.loads(row["change_summary_json"] or "[]")
                preserved_markers = [
                    strip_nav_boilerplate(c)
                    for c in old_changes
                    if (
                        c.startswith("Új / módosult szövegrész:")
                        or c.startswith("Hatályba lépett")
                    )
                    and strip_nav_boilerplate(c)
                ]
                extra_changes = list(res_changes)
                if not extra_changes:
                    if ado_res is not None:
                        extra_changes.extend(ado_res.change_summary)
                    if ctrl_res is not None:
                        extra_changes.extend(ctrl_res.change_summary)
                merged_changes: list[str] = []
                for c in (preserved_markers + extra_changes):
                    cleaned_c = strip_nav_boilerplate(c)
                    if cleaned_c and cleaned_c not in merged_changes:
                        merged_changes.append(cleaned_c)
                merged_changes = merged_changes[:6]

                if "egyeni" in new_cats or "egyeni_ctrl" in new_cats:
                    custom_matched += 1

                new_source_name = src_names.get(row["source_id"], row["source_name"]) or row["source_name"]

                old_meta_raw = row["raw_metadata_json"] or "{}"
                try:
                    old_meta = json.loads(old_meta_raw)
                except Exception:
                    old_meta = {}
                new_meta = dict(old_meta)
                timeline = extract_timeline_states(row["title"], clean_summary)
                if timeline["past"] or timeline["future"]:
                    new_meta["timeline"] = timeline

                if (
                    new_cats != old_cats
                    or new_cat_names != old_cat_names
                    or new_kws != old_kws
                    or new_modules != old_modules
                    or new_score != int(row["relevance_score"])
                    or new_bill != int(row["is_bill"])
                    or new_doc_ref != row["document_ref"]
                    or new_source_name != row["source_name"]
                    or clean_summary != old_summary
                    or new_eff_date != old_eff_date
                    or new_eff_status != old_eff_status
                    or merged_changes != old_changes
                    or new_meta != old_meta
                ):
                    conn.execute(
                        """
                        UPDATE items SET
                            source_name = ?,
                            summary = ?,
                            effective_date = ?,
                            effective_status = ?,
                            change_summary_json = ?,
                            modules_json = ?,
                            categories_json = ?,
                            category_names_json = ?,
                            matched_keywords_json = ?,
                            relevance_score = ?,
                            is_bill = ?,
                            document_ref = ?,
                            raw_metadata_json = ?
                        WHERE item_key = ?
                        """,
                        (
                            new_source_name,
                            clean_summary,
                            new_eff_date,
                            new_eff_status,
                            json.dumps(merged_changes, ensure_ascii=False),
                            json.dumps(new_modules, ensure_ascii=False),
                            json.dumps(new_cats, ensure_ascii=False),
                            json.dumps(new_cat_names, ensure_ascii=False),
                            json.dumps(new_kws, ensure_ascii=False),
                            new_score,
                            new_bill,
                            new_doc_ref,
                            json.dumps(new_meta, ensure_ascii=False),
                            row["item_key"],
                        ),
                    )
                    updated_rows += 1

        return {
            "total_items": len(rows),
            "updated_rows": updated_rows,
            "custom_matched": custom_matched,
        }

    def get_stats(self, user_id: int | None = None, module: str = "") -> dict[str, Any]:
        vkey = self._viewer_key(user_id)
        mod = normalize_module(module, default="") if module else ""
        has_mod = mod in VALID_MODULES
        mod_where = " WHERE items.modules_json LIKE ?" if has_mod else ""
        mod_and = " AND it.modules_json LIKE ?" if has_mod else ""
        mod_params: list[Any] = [f'%"{mod}"%'] if has_mod else []
        allowed_cats = get_module_category_ids(mod) if has_mod else None

        with self._lock, self._connect() as conn:
            if user_id is not None:
                rows = conn.execute(
                    f"""
                    SELECT items.jurisdiction, items.source_id, items.is_bill,
                           items.is_new, items.is_updated, items.effective_status,
                           items.categories_json, items.notes,
                           COALESCE(uis.is_read, 0) AS eff_read,
                           COALESCE(uis.is_bookmarked, 0) AS eff_bookmarked
                    FROM items
                    LEFT JOIN user_item_states uis
                      ON uis.item_key = items.item_key AND uis.user_id = ?
                    {mod_where}
                    """,
                    [user_id, *mod_params],
                ).fetchall()
                unread_comments_count = int(
                    conn.execute(
                        f"""
                        SELECT COUNT(*) AS cnt
                        FROM item_comments ic
                        JOIN items it ON it.item_key = ic.item_key
                        LEFT JOIN user_comment_reads ucr
                          ON ucr.comment_id = ic.id AND ucr.viewer_key = ?
                        WHERE ucr.comment_id IS NULL
                          AND (ic.user_id IS NULL OR ic.user_id != ?)
                          {mod_and}
                        """,
                        [vkey, user_id, *mod_params],
                    ).fetchone()["cnt"]
                )
            else:
                rows = conn.execute(
                    f"""
                    SELECT jurisdiction, source_id, is_bill, is_new, is_updated,
                           effective_status, categories_json, notes,
                           is_read AS eff_read, is_bookmarked AS eff_bookmarked
                    FROM items{mod_where}
                    """,
                    mod_params,
                ).fetchall()
                unread_comments_count = int(
                    conn.execute(
                        f"""
                        SELECT COUNT(*) AS cnt
                        FROM item_comments ic
                        JOIN items it ON it.item_key = ic.item_key
                        LEFT JOIN user_comment_reads ucr
                          ON ucr.comment_id = ic.id AND ucr.viewer_key = ?
                        WHERE ucr.comment_id IS NULL
                          {mod_and}
                        """,
                        [vkey, *mod_params],
                    ).fetchone()["cnt"]
                )

        total = len(rows)
        new_count = sum(1 for r in rows if r["is_new"] and not r["eff_read"])
        updated_count = sum(1 for r in rows if r["is_updated"] and not r["eff_read"])
        unread_count = sum(1 for r in rows if not r["eff_read"])
        read_count = sum(1 for r in rows if r["eff_read"])
        bookmarked_count = sum(1 for r in rows if r["eff_bookmarked"])
        noted_count = sum(1 for r in rows if (r["notes"] or "").strip())
        bills_count = sum(1 for r in rows if r["is_bill"])
        upcoming_changes_count = sum(1 for r in rows if r["effective_status"] == "upcoming")
        in_force_changes_count = sum(1 for r in rows if r["effective_status"] == "in_force")

        by_jurisdiction: dict[str, int] = {"HU": 0, "EU": 0}
        by_category: dict[str, int] = {}
        by_source: dict[str, int] = {}
        for r in rows:
            j = r["jurisdiction"]
            by_jurisdiction[j] = by_jurisdiction.get(j, 0) + 1
            s = r["source_id"]
            by_source[s] = by_source.get(s, 0) + 1
            for c in json.loads(r["categories_json"] or "[]"):
                if allowed_cats is None or c in allowed_cats:
                    by_category[c] = by_category.get(c, 0) + 1

        return {
            "total": total,
            "new_count": new_count,
            "updated_count": updated_count,
            "unread_count": unread_count,
            "read_count": read_count,
            "bookmarked_count": bookmarked_count,
            "noted_count": noted_count,
            "bills_count": bills_count,
            "upcoming_changes_count": upcoming_changes_count,
            "in_force_changes_count": in_force_changes_count,
            "effective_changes_count": upcoming_changes_count + in_force_changes_count,
            "unread_comments_count": unread_comments_count,
            "by_jurisdiction": by_jurisdiction,
            "by_category": by_category,
            "by_source": by_source,
        }
