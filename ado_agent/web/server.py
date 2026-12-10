"""Flask + Waitress webes irányítópult, több felhasználós belépés, RBAC és REST API."""

from __future__ import annotations

import logging
import os
import re
import secrets
import socket
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from flask import Flask, Response, jsonify, redirect, render_template, request, session, url_for
from waitress import create_server
from werkzeug.middleware.proxy_fix import ProxyFix

from .. import __app_name__, __version__
from ..classifier import TaxClassifier, get_category_catalog, normalize_whitespace
from ..config import AppConfig
from ..exporter import (
    export_items_csv,
    export_items_html,
    export_items_json,
    export_items_markdown,
    export_items_xlsx,
)
from ..models import VALID_MODULES, SourceConfig, normalize_module, normalize_modules
from ..notifier import notify_comment, notify_digest_now, send_test_notification
from ..scanner import TaxScanner
from ..storage import Database

logger = logging.getLogger("ado_agent.web")


def get_web_resource_dirs() -> tuple[Path, Path]:
    """PyInstaller (--onefile / --onedir / .app) és normál futás erőforrás-útvonalai."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base = Path(sys._MEIPASS) / "ado_agent" / "web"
    else:
        base = Path(__file__).resolve().parent
    return base / "templates", base / "static"


def _load_or_create_secret_key(data_dir: Path) -> str:
    env_key = os.environ.get("ADO_SECRET_KEY", "").strip()
    if env_key:
        return env_key
    key_file = data_dir / ".secret_key"
    try:
        if key_file.exists():
            stored = key_file.read_text(encoding="utf-8").strip()
            if stored:
                return stored
        generated = secrets.token_hex(32)
        data_dir.mkdir(parents=True, exist_ok=True)
        key_file.write_text(generated, encoding="utf-8")
        return generated
    except Exception:
        return secrets.token_hex(32)


class LoginRateLimiter:
    """Memória-alapú bejelentkezési korlátozó: (IP, felhasználó) pár + globális IP limit."""

    def __init__(
        self,
        window_sec: float = 600.0,
        max_pair_failures: int = 5,
        max_ip_failures: int = 20,
        clock: Any = None,
    ) -> None:
        self.window_sec = float(window_sec)
        self.max_pair_failures = int(max_pair_failures)
        self.max_ip_failures = int(max_ip_failures)
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._pair_attempts: dict[tuple[str, str], list[float]] = {}
        self._ip_attempts: dict[str, list[float]] = {}

    def _prune(self, stamps: list[float], now: float) -> list[float]:
        cutoff = now - self.window_sec
        return [t for t in stamps if t > cutoff]

    def is_blocked(self, ip: str, username: str) -> tuple[bool, int]:
        now = float(self._clock())
        clean_ip = (ip or "127.0.0.1").strip()
        clean_user = (username or "").strip().lower()
        with self._lock:
            pair_key = (clean_ip, clean_user)
            pair_stamps = self._prune(self._pair_attempts.get(pair_key, []), now)
            if pair_stamps:
                self._pair_attempts[pair_key] = pair_stamps
            else:
                self._pair_attempts.pop(pair_key, None)

            ip_stamps = self._prune(self._ip_attempts.get(clean_ip, []), now)
            if ip_stamps:
                self._ip_attempts[clean_ip] = ip_stamps
            else:
                self._ip_attempts.pop(clean_ip, None)

            if len(pair_stamps) >= self.max_pair_failures:
                retry = max(1, int(self.window_sec - (now - pair_stamps[0])))
                return True, retry
            if len(ip_stamps) >= self.max_ip_failures:
                retry = max(1, int(self.window_sec - (now - ip_stamps[0])))
                return True, retry
            return False, 0

    def record_failure(self, ip: str, username: str) -> None:
        now = float(self._clock())
        clean_ip = (ip or "127.0.0.1").strip()
        clean_user = (username or "").strip().lower()
        with self._lock:
            pair_key = (clean_ip, clean_user)
            pair_stamps = self._prune(self._pair_attempts.get(pair_key, []), now)
            pair_stamps.append(now)
            self._pair_attempts[pair_key] = pair_stamps

            ip_stamps = self._prune(self._ip_attempts.get(clean_ip, []), now)
            ip_stamps.append(now)
            self._ip_attempts[clean_ip] = ip_stamps

    def reset(self, ip: str, username: str) -> None:
        clean_ip = (ip or "127.0.0.1").strip()
        clean_user = (username or "").strip().lower()
        with self._lock:
            self._pair_attempts.pop((clean_ip, clean_user), None)


class ScanCoordinator:
    """Kezeli a háttérben futó ellenőrzéseket, az állapot-lekérdezést és az ütemezést."""

    def __init__(self, config: AppConfig, db: Database) -> None:
        self.config = config
        self.db = db
        self._lock = threading.Lock()
        self.running: bool = False
        self.progress_message: str = "Készen áll"
        self.progress_done: int = 0
        self.progress_total: int = 0
        self.last_error: str = ""
        self._stop_event = threading.Event()
        self._scheduler_thread: threading.Thread | None = None

    def start_background_scan(self, source_ids: list[str] | None = None) -> bool:
        with self._lock:
            if self.running:
                return False
            self.running = True
            self.progress_message = "Ellenőrzés indítása..."
            self.progress_done = 0
            self.progress_total = len([s for s in self.config.sources if s.enabled])
            self.last_error = ""

        def _worker() -> None:
            try:
                scanner = TaxScanner(self.config, self.db)

                def on_progress(msg: str, done: int, total: int) -> None:
                    with self._lock:
                        self.progress_message = msg
                        self.progress_done = done
                        self.progress_total = total

                summary = scanner.run_scan(source_ids=source_ids, progress_cb=on_progress)
                with self._lock:
                    self.progress_message = (
                        f"Befejezve: {summary.total_matched} találat "
                        f"({summary.new_items} új, {summary.updated_items} frissült)."
                    )
                    self.progress_done = summary.total_sources
                    self.progress_total = summary.total_sources
            except Exception as exc:
                logger.exception("Hiba az ellenőrzés során")
                with self._lock:
                    self.last_error = str(exc)
                    self.progress_message = f"Hiba történt: {exc}"
            finally:
                with self._lock:
                    self.running = False

        t = threading.Thread(target=_worker, daemon=True, name="ado-agent-scan")
        t.start()
        return True

    def start_scheduler(self) -> None:
        if self._scheduler_thread is not None:
            return

        def _loop() -> None:
            last_auto_run = time.monotonic()
            while not self._stop_event.wait(timeout=15.0):
                interval_min = self.config.auto_scan_interval_minutes
                if interval_min <= 0:
                    continue
                if time.monotonic() - last_auto_run >= interval_min * 60:
                    last_auto_run = time.monotonic()
                    self.start_background_scan()

        self._scheduler_thread = threading.Thread(target=_loop, daemon=True, name="ado-agent-scheduler")
        self._scheduler_thread.start()

    def stop_scheduler(self) -> None:
        self._stop_event.set()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self.running,
                "progress_message": self.progress_message,
                "progress_done": self.progress_done,
                "progress_total": self.progress_total,
                "last_error": self.last_error,
            }


def create_app(
    config: AppConfig,
    db: Database,
    shutdown_callback: Any | None = None,
    auth_enabled: bool = False,
    rate_limiter: LoginRateLimiter | None = None,
) -> Flask:
    templates_dir, static_dir = get_web_resource_dirs()
    app = Flask(
        __name__,
        template_folder=str(templates_dir),
        static_folder=str(static_dir),
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.config["JSON_AS_ASCII"] = False
    app.secret_key = _load_or_create_secret_key(config.data_dir)
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = (
        os.environ.get("ADO_COOKIE_SECURE", "").strip().lower() in ("1", "true", "yes")
    )

    raw_session_days = os.environ.get("ADO_SESSION_DAYS", "7").strip()
    try:
        session_days = max(1, int(raw_session_days))
    except ValueError:
        session_days = 7
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=session_days)

    if auth_enabled:
        db.ensure_users_from_env(os.environ.get("ADO_USERS", ""))

    # Induláskor a korábbi duplikátumok összevonása (a találatszám ne hízzon)
    try:
        db.merge_duplicate_items()
    except Exception:
        pass

    # Induláskor a meglévő DB elemek szinkronizálása mindkét modul osztályozójával
    try:
        db.reclassify_items(
            TaxClassifier(custom_keywords=config.custom_keywords, module="ado"),
            source_tax_context={s.id: s.always_include_tax_context for s in config.sources},
            source_names={s.id: s.name for s in config.sources},
            controlling_classifier=TaxClassifier(
                custom_keywords=config.controlling_custom_keywords,
                module="kontrolling",
            ),
            source_modules={s.id: s.modules for s in config.sources},
        )
        db.sync_effective_transitions()
    except Exception:
        logger.exception("Hiba a tárolt elemek induláskori szinkronizálásakor")

    web_mode = auth_enabled or os.environ.get("ADO_WEB_MODE", "").strip().lower() in ("1", "true", "yes")
    coordinator = ScanCoordinator(config, db)
    limiter = rate_limiter or LoginRateLimiter()
    app.extensions["coordinator"] = coordinator
    app.extensions["login_rate_limiter"] = limiter

    def get_current_user() -> dict[str, Any] | None:
        if not auth_enabled:
            return None
        uid = session.get("user_id")
        if not uid:
            return None
        return db.get_user_by_id(int(uid))

    def _allowed_modules_for(user: dict[str, Any] | None) -> list[str]:
        if not auth_enabled or user is None:
            return list(VALID_MODULES)
        return normalize_modules(user.get("allowed_modules"), default=["ado"])

    def _pick_user_module(user: dict[str, Any] | None, requested: str = "") -> str:
        allowed = _allowed_modules_for(user)
        req_mod = normalize_module(requested, default="") if requested else ""
        if req_mod in allowed:
            return req_mod
        sess_mod = normalize_module(str(session.get("active_module") or ""), default="")
        if sess_mod in allowed:
            return sess_mod
        return allowed[0]

    def _resolve_api_module(
        user: dict[str, Any] | None,
        explicit_module: str = "",
    ) -> tuple[str | None, tuple[Response, int] | None]:
        raw = explicit_module or request.args.get("module", "") or str(session.get("active_module") or "ado")
        mod = normalize_module(raw, default="ado")
        if auth_enabled and user is not None:
            allowed = _allowed_modules_for(user)
            if mod not in allowed:
                return None, (
                    jsonify({"error": f"Nincs jogosultságod a(z) {mod} modulhoz."}),
                    403,
                )
        return mod, None

    @app.before_request
    def enforce_auth() -> Any:
        if not auth_enabled:
            return None
        path = request.path
        if (
            path == "/api/health"
            or path == "/login"
            or path == "/api/auth/login"
            or path.startswith("/static/")
        ):
            return None
        user = get_current_user()
        if user is None:
            session.pop("user_id", None)
            if path.startswith("/api/"):
                return jsonify({"error": "Bejelentkezés szükséges."}), 401
            return redirect(url_for("login_page"))
        return None

    # ---------------- Bejelentkezés & Jelszócsere ----------------

    @app.route("/login", methods=["GET", "POST"])
    def login_page() -> Any:
        requested_module = normalize_module(
            request.form.get("module") or request.args.get("module"),
            default="ado",
        )
        if not auth_enabled:
            return redirect(url_for("module_page", module=requested_module))

        current = get_current_user()
        if current is not None:
            return redirect(url_for("module_page", module=_pick_user_module(current, requested_module)))

        error = ""
        status_code = 200
        if request.method == "POST":
            client_ip = request.remote_addr or "127.0.0.1"
            username = (request.form.get("username") or "").strip()
            password = request.form.get("password") or ""

            blocked, _retry = limiter.is_blocked(client_ip, username)
            if blocked:
                error = "Túl sok sikertelen bejelentkezési kísérlet. Kérlek, várj 10 percet és próbáld újra."
                status_code = 429
            else:
                user = db.authenticate_user(username, password)
                if user is not None:
                    limiter.reset(client_ip, username)
                    session.permanent = True
                    session["user_id"] = user["id"]
                    target_mod = _pick_user_module(user, requested=requested_module)
                    session["active_module"] = target_mod
                    return redirect(url_for("module_page", module=target_mod))
                limiter.record_failure(client_ip, username)
                error = "Hibás felhasználónév vagy jelszó."
                status_code = 401

        return (
            render_template(
                "login.html",
                app_name=__app_name__,
                version=__version__,
                error=error,
                selected_module=requested_module,
                has_users=len(db.list_users()) > 0,
            ),
            status_code,
        )

    @app.post("/api/auth/login")
    def api_login() -> tuple[Response, int]:
        body = request.get_json(silent=True) or {}
        requested_module = normalize_module(str(body.get("module", "ado")), default="ado")
        if not auth_enabled:
            session["active_module"] = requested_module
            return jsonify({"ok": True, "auth_enabled": False, "active_module": requested_module}), 200

        client_ip = request.remote_addr or "127.0.0.1"
        username = str(body.get("username", ""))
        password = str(body.get("password", ""))
        blocked, retry_sec = limiter.is_blocked(client_ip, username)
        if blocked:
            return (
                jsonify(
                    {
                        "error": "Túl sok sikertelen bejelentkezési kísérlet. Kérlek, várj 10 percet és próbáld újra.",
                        "retry_after_sec": retry_sec,
                    }
                ),
                429,
            )

        user = db.authenticate_user(username, password)
        if user is None:
            limiter.record_failure(client_ip, username)
            return jsonify({"error": "Hibás felhasználónév vagy jelszó."}), 401

        limiter.reset(client_ip, username)
        session.permanent = True
        session["user_id"] = user["id"]
        target_mod = _pick_user_module(user, requested=requested_module)
        session["active_module"] = target_mod
        return jsonify({"ok": True, "user": user, "active_module": target_mod}), 200

    @app.post("/api/auth/logout")
    def api_logout() -> Response:
        session.clear()
        return jsonify({"ok": True})

    @app.get("/api/auth/me")
    def api_me() -> Response:
        user = get_current_user()
        return jsonify(
            {
                "auth_enabled": auth_enabled,
                "user": user,
                "allowed_modules": _allowed_modules_for(user),
                "active_module": _pick_user_module(user),
            }
        )

    @app.post("/api/auth/change-password")
    def api_change_password() -> tuple[Response, int]:
        if not auth_enabled:
            return jsonify({"error": "Helyi (bejelentkezés nélküli) módban nincs jelszókezelés."}), 400
        user = get_current_user()
        if user is None:
            return jsonify({"error": "Bejelentkezés szükséges."}), 401

        body = request.get_json(silent=True) or {}
        current_pw = str(body.get("current_password", ""))
        new_pw = str(body.get("new_password", ""))
        if not db.authenticate_user(user["username"], current_pw):
            return jsonify({"error": "A jelenlegi jelszó hibás."}), 400
        try:
            db.update_user_password(user["id"], new_pw)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "message": "A jelszó sikeresen megváltozott."}), 200

    # ---------------- Felhasználókezelés (Admin) ----------------

    @app.get("/api/users")
    def api_list_users() -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges."}), 403
        return jsonify({"users": db.list_users()}), 200

    @app.post("/api/users")
    def api_create_user() -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges."}), 403
        body = request.get_json(silent=True) or {}
        allowed_mods = body.get("allowed_modules")
        try:
            created = db.create_user(
                username=str(body.get("username", "")),
                password=str(body.get("password", "")),
                display_name=str(body.get("display_name", "")),
                is_admin=bool(body.get("is_admin", False)),
                allowed_modules=allowed_mods if isinstance(allowed_mods, list) else None,
                email=str(body.get("email", "")),
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify({"ok": True, "user": created}), 201

    @app.patch("/api/users/<int:target_user_id>")
    def api_update_user(target_user_id: int) -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges."}), 403
        body = request.get_json(silent=True) or {}
        has_mods = isinstance(body.get("allowed_modules"), list)
        has_email = "email" in body
        has_name = "display_name" in body
        if not (has_mods or has_email or has_name):
            return jsonify(
                {"error": "Adj meg legalább egy módosítandó mezőt (allowed_modules, email, display_name)."}
            ), 400
        try:
            updated = db.update_user(
                target_user_id,
                display_name=body.get("display_name") if has_name else None,
                email=body.get("email") if has_email else None,
                allowed_modules=body.get("allowed_modules") if has_mods else None,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if updated is None:
            return jsonify({"error": "A felhasználó nem található."}), 404
        return jsonify({"ok": True, "user": updated}), 200

    @app.delete("/api/users/<int:target_user_id>")
    def api_delete_user(target_user_id: int) -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges."}), 403
        if user and user["id"] == target_user_id:
            return jsonify({"error": "A saját fiókodat nem törölheted."}), 400
        if not db.delete_user(target_user_id):
            return jsonify({"error": "A felhasználó nem található."}), 404
        return jsonify({"ok": True}), 200

    # ---------------- Főoldal & Modul útvonalak ----------------

    def _render_module(module: str) -> str:
        user = get_current_user()
        session["active_module"] = module
        return render_template(
            "index.html",
            app_name="Kontrolling Agent" if module == "kontrolling" else __app_name__,
            version=__version__,
            data_dir=str(config.data_dir),
            auth_enabled=auth_enabled,
            web_mode=web_mode,
            current_user=user,
            active_module=module,
            allowed_modules=_allowed_modules_for(user),
        )

    @app.get("/")
    def index() -> Any:
        user = get_current_user()
        target = _pick_user_module(user)
        if auth_enabled:
            return redirect(url_for("module_page", module=target))
        return _render_module(target)

    @app.get("/ado", defaults={"module": "ado"})
    @app.get("/kontrolling", defaults={"module": "kontrolling"})
    def module_page(module: str) -> Any:
        mod = normalize_module(module, default="ado")
        user = get_current_user()
        if auth_enabled and user is not None:
            allowed = _allowed_modules_for(user)
            if mod not in allowed:
                fallback_mod = allowed[0]
                fallback_url = url_for("module_page", module=fallback_mod)
                fallback_name = "Kontrolling Agent" if fallback_mod == "kontrolling" else "ADÓ Agent"
                return (
                    f"<!DOCTYPE html><html lang='hu'><head><meta charset='utf-8'>"
                    f"<title>Nincs jogosultság</title><link rel='stylesheet' href='/static/style.css'></head>"
                    f"<body class='login-body'><main class='login-card'>"
                    f"<h2>Nincs jogosultságod ehhez a modulhoz</h2>"
                    f"<p class='muted'>Ez a fiók jelenleg csak a(z) <strong>{fallback_name}</strong> modult érheti el.</p>"
                    f"<a class='btn btn-primary login-submit' href='{fallback_url}'>Vissza a(z) {fallback_name} felületre</a>"
                    f"</main></body></html>",
                    403,
                )
        return _render_module(mod)

    @app.get("/api/health")
    def api_health() -> Response:
        return jsonify({"status": "ok", "app": __app_name__, "version": __version__})

    @app.get("/api/state")
    def api_state() -> Any:
        user = get_current_user()
        uid = user["id"] if user else None
        mod, err_resp = _resolve_api_module(user)
        if err_resp is not None or mod is None:
            return err_resp

        db.sync_effective_transitions()

        jurisdiction = request.args.get("jurisdiction", "")
        category = request.args.get("category", "")
        source_id = request.args.get("source_id", "")
        search = request.args.get("search", "")
        days_raw = request.args.get("days", "").strip()
        days = int(days_raw) if days_raw.isdigit() and int(days_raw) > 0 else None
        only_new = request.args.get("only_new", "").lower() in ("1", "true", "yes")
        only_unread = request.args.get("only_unread", "").lower() in ("1", "true", "yes")
        only_read = request.args.get("only_read", "").lower() in ("1", "true", "yes")
        only_bills = request.args.get("only_bills", "").lower() in ("1", "true", "yes")
        only_bookmarked = request.args.get("only_bookmarked", "").lower() in ("1", "true", "yes")
        only_effective_changes = request.args.get("only_effective_changes", "").lower() in ("1", "true", "yes")
        sort_by = request.args.get("sort_by", "relevance")

        items = db.query_items(
            jurisdiction=jurisdiction,
            category=category,
            source_id=source_id,
            search=search,
            only_new=only_new,
            only_unread=only_unread,
            only_read=only_read,
            only_bills=only_bills,
            only_bookmarked=only_bookmarked,
            only_effective_changes=only_effective_changes,
            module=mod,
            days=days,
            sort_by=sort_by,
            user_id=uid,
        )

        serialized_items = []
        for it in items:
            d = it.to_dict()
            for c in d["comments"]:
                c["can_delete"] = (
                    (not auth_enabled)
                    or (user is not None and (user["is_admin"] or c["user_id"] == user["id"]))
                )
            serialized_items.append(d)

        mod_sources = [s.to_dict() for s in config.sources if mod in (s.modules or ["ado"])]
        is_admin = (not auth_enabled) or bool(user and user["is_admin"])

        return jsonify(
            {
                "app": {
                    "name": "Kontrolling Agent" if mod == "kontrolling" else __app_name__,
                    "version": __version__,
                    "data_dir": str(config.data_dir),
                    "web_mode": web_mode,
                    "active_module": mod,
                    "allowed_modules": _allowed_modules_for(user),
                },
                "auth": {"enabled": auth_enabled, "user": user},
                "scan_status": coordinator.get_status(),
                "latest_run": db.get_latest_scan_run(),
                "stats": db.get_stats(user_id=uid, module=mod),
                "comment_alerts": db.get_comment_alerts(viewer_user_id=uid, module=mod),
                "categories": get_category_catalog(mod),
                "sources": mod_sources,
                "all_sources": [s.to_dict() for s in config.sources],
                "custom_keywords": config.get_keywords_for_module(mod),
                "auto_scan_interval_minutes": config.auto_scan_interval_minutes,
                "retention_days": config.retention_days,
                "notifications": config.get_masked_notification_settings() if is_admin else None,
                "items": serialized_items,
            }
        )

    @app.get("/api/scan/status")
    def api_scan_status() -> Response:
        return jsonify(
            {
                "scan_status": coordinator.get_status(),
                "latest_run": db.get_latest_scan_run(),
            }
        )

    @app.post("/api/scan")
    def api_scan_start() -> tuple[Response, int]:
        body = request.get_json(silent=True) or {}
        source_ids = body.get("source_ids")
        if body.get("sync"):
            scanner = TaxScanner(config, db)
            summary = scanner.run_scan(source_ids=source_ids)
            return jsonify({"started": True, "completed": True, "summary": summary.to_dict()}), 200

        started = coordinator.start_background_scan(source_ids=source_ids)
        if not started:
            return jsonify({"started": False, "message": "Már fut egy ellenőrzés."}), 409
        return jsonify({"started": True, "scan_status": coordinator.get_status()}), 202

    # ---------------- Felhasználónkénti állapotok & Megjegyzések ----------------

    @app.post("/api/items/<item_key>/flags")
    def api_item_flags(item_key: str) -> tuple[Response, int]:
        user = get_current_user()
        uid = user["id"] if user else None
        if auth_enabled and user is not None:
            info = db.get_item_summary_and_modules(item_key)
            if info is None:
                return jsonify({"error": "A megadott elem nem található."}), 404
            if not set(info["modules"]).intersection(_allowed_modules_for(user)):
                return jsonify({"error": "Nincs jogosultságod ehhez a tételhez."}), 403

        body = request.get_json(silent=True) or {}
        ok = db.update_item_flags(
            item_key=item_key,
            is_read=body.get("is_read") if "is_read" in body else None,
            is_bookmarked=body.get("is_bookmarked") if "is_bookmarked" in body else None,
            notes=body.get("notes") if "notes" in body else None,
            user_id=uid,
        )
        if not ok:
            return jsonify({"error": "A megadott elem nem található."}), 404
        return jsonify({"ok": True}), 200

    @app.post("/api/items/mark-all-read")
    def api_mark_all_read() -> Any:
        user = get_current_user()
        uid = user["id"] if user else None
        body = request.get_json(silent=True) or {}
        explicit_mod = str(body.get("module") or request.args.get("module") or "")
        if explicit_mod:
            mod, err_resp = _resolve_api_module(user, explicit_module=explicit_mod)
            if err_resp is not None or mod is None:
                return err_resp
        else:
            mod = normalize_module(str(session.get("active_module") or ""), default="")
        updated = db.mark_all_read(user_id=uid, module=mod)
        return jsonify({"ok": True, "updated": updated})

    @app.post("/api/items/<item_key>/comments")
    def api_add_comment(item_key: str) -> tuple[Response, int]:
        user = get_current_user()
        item_info = db.get_item_summary_and_modules(item_key)
        if item_info is None:
            return jsonify({"error": "A megadott elem nem található."}), 404
        if auth_enabled and user is not None:
            if not set(item_info["modules"]).intersection(_allowed_modules_for(user)):
                return jsonify({"error": "Nincs jogosultságod ehhez a tételhez."}), 403

        body = request.get_json(silent=True) or {}
        text = str(body.get("body", "")).strip()
        author = (
            (user["display_name"] or user["username"])
            if user
            else str(body.get("author_name", "Helyi felhasználó")).strip() or "Helyi felhasználó"
        )
        try:
            comment = db.add_comment(
                item_key=item_key,
                body=text,
                user_id=user["id"] if user else None,
                author_name=author,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if comment is None:
            return jsonify({"error": "A megadott elem nem található."}), 404
        comment["can_delete"] = True

        try:
            notify_comment(
                config, item_info, comment, user_recipients=_notification_recipients()
            )
        except Exception:
            pass

        return jsonify({"ok": True, "comment": comment}), 201

    @app.delete("/api/comments/<int:comment_id>")
    def api_delete_comment(comment_id: int) -> tuple[Response, int]:
        user = get_current_user()
        try:
            deleted = db.delete_comment(
                comment_id=comment_id,
                requester_user_id=user["id"] if user else None,
                is_admin=bool(user["is_admin"]) if user else True,
            )
        except PermissionError as exc:
            return jsonify({"error": str(exc)}), 403
        if not deleted:
            return jsonify({"error": "A megjegyzés nem található."}), 404
        return jsonify({"ok": True}), 200

    @app.get("/api/comments/alerts")
    def api_get_comment_alerts() -> Any:
        user = get_current_user()
        uid = user["id"] if user else None
        mod, err_resp = _resolve_api_module(user)
        if err_resp is not None or mod is None:
            return err_resp
        return jsonify(db.get_comment_alerts(viewer_user_id=uid, module=mod))

    @app.post("/api/comments/alerts/read")
    def api_mark_comment_alerts_read() -> Any:
        user = get_current_user()
        uid = user["id"] if user else None
        body = request.get_json(silent=True) or {}
        explicit_mod = str(body.get("module") or request.args.get("module") or "")
        mod, err_resp = _resolve_api_module(user, explicit_module=explicit_mod)
        if err_resp is not None or mod is None:
            return err_resp
        cid = body.get("comment_id")
        comment_id = int(cid) if cid is not None else None
        marked = db.mark_comments_read(viewer_user_id=uid, comment_id=comment_id, module=mod)
        alerts = db.get_comment_alerts(viewer_user_id=uid, module=mod)
        return jsonify({"ok": True, "marked": marked, **alerts})

    # ---------------- Források, Beállítások, Értesítések, Export ----------------

    @app.get("/api/sources")
    def api_get_sources() -> Any:
        user = get_current_user()
        explicit_mod = request.args.get("module", "")
        if explicit_mod:
            mod, err_resp = _resolve_api_module(user, explicit_module=explicit_mod)
            if err_resp is not None or mod is None:
                return err_resp
            return jsonify({"sources": [s.to_dict() for s in config.sources if mod in (s.modules or ["ado"])]})
        return jsonify({"sources": [s.to_dict() for s in config.sources]})

    @app.post("/api/sources")
    def api_add_source() -> tuple[Response, int]:
        user = get_current_user()
        body = request.get_json(silent=True) or {}
        name = normalize_whitespace(str(body.get("name", "")))
        url = str(body.get("url", "")).strip()
        if not name or not url.startswith(("http://", "https://")):
            return jsonify({"error": "Érvényes név és http(s):// URL megadása kötelező."}), 400

        req_modules = body.get("modules")
        if not req_modules and body.get("module"):
            req_modules = [body.get("module")]
        if auth_enabled and user is not None:
            allowed = _allowed_modules_for(user)
            modules = normalize_modules(req_modules, default=[_pick_user_module(user)])
            if not set(modules).issubset(set(allowed)):
                return jsonify({"error": "Nincs jogosultságod a megadott modulhoz forrást felvenni."}), 403
        else:
            modules = normalize_modules(req_modules, default=[normalize_module(session.get("active_module"))])

        slug = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "custom"
        existing_ids = {s.id for s in config.sources}
        src_id = f"custom_{slug}"
        idx = 2
        while src_id in existing_ids:
            src_id = f"custom_{slug}_{idx}"
            idx += 1

        raw_adapter = str(body.get("adapter", "web")).lower()
        src = SourceConfig(
            id=src_id,
            name=name,
            adapter=raw_adapter if raw_adapter in ("rss", "web", "controlling_feed") else "web",
            url=url,
            jurisdiction="EU" if str(body.get("jurisdiction", "HU")).upper() == "EU" else "HU",
            description=normalize_whitespace(str(body.get("description", "Egyéni felhasználói forrás"))),
            badge_color="#2563eb" if modules == ["kontrolling"] else "#7c3aed",
            enabled=True,
            is_builtin=False,
            modules=modules,
        )
        config.sources.append(src)
        config.save()
        return jsonify({"ok": True, "source": src.to_dict()}), 201

    @app.patch("/api/sources/<source_id>")
    def api_patch_source(source_id: str) -> tuple[Response, int]:
        body = request.get_json(silent=True) or {}
        for src in config.sources:
            if src.id == source_id:
                if "enabled" in body:
                    src.enabled = bool(body["enabled"])
                if "name" in body and normalize_whitespace(str(body["name"])):
                    src.name = normalize_whitespace(str(body["name"]))
                if "url" in body and str(body["url"]).strip().startswith(("http://", "https://")):
                    src.url = str(body["url"]).strip()
                if "modules" in body and isinstance(body["modules"], list):
                    src.modules = normalize_modules(body["modules"], default=src.modules)
                config.save()
                return jsonify({"ok": True, "source": src.to_dict()}), 200
        return jsonify({"error": "Ismeretlen forrás."}), 404

    @app.delete("/api/sources/<source_id>")
    def api_delete_source(source_id: str) -> tuple[Response, int]:
        for idx, src in enumerate(config.sources):
            if src.id == source_id:
                if src.is_builtin:
                    return jsonify({"error": "Beépített forrás nem törölhető, csak kikapcsolható."}), 400
                config.sources.pop(idx)
                config.save()
                return jsonify({"ok": True}), 200
        return jsonify({"error": "Ismeretlen forrás."}), 404

    @app.put("/api/settings")
    def api_update_settings() -> Any:
        user = get_current_user()
        body = request.get_json(silent=True) or {}
        explicit_mod = str(body.get("module") or request.args.get("module") or "")
        if explicit_mod:
            mod, err_resp = _resolve_api_module(user, explicit_module=explicit_mod)
            if err_resp is not None or mod is None:
                return err_resp
        else:
            mod = _pick_user_module(user)

        if "custom_keywords" in body and isinstance(body["custom_keywords"], list):
            seen: set[str] = set()
            cleaned: list[str] = []
            for kw in body["custom_keywords"]:
                k = normalize_whitespace(str(kw))
                if k and k.lower() not in seen:
                    seen.add(k.lower())
                    cleaned.append(k)
            if mod == "kontrolling":
                config.controlling_custom_keywords = cleaned
            else:
                config.custom_keywords = cleaned

        if "auto_scan_interval_minutes" in body:
            try:
                config.auto_scan_interval_minutes = max(0, int(body["auto_scan_interval_minutes"]))
            except (TypeError, ValueError):
                pass

        if "retention_days" in body:
            try:
                config.retention_days = max(0, int(body["retention_days"]))
            except (TypeError, ValueError):
                pass

        notif_payload = body.get("notifications") if isinstance(body.get("notifications"), dict) else body
        notif_keys = {
            "notify_enabled",
            "notify_webhook_url",
            "clear_webhook",
            "notify_on_scan",
            "notify_on_comments",
            "notify_min_relevance",
            "notify_eu_enabled",
            "notify_eu_mode",
            "notify_eu_min_relevance",
            "notify_eu_max_per_mail",
            "notify_max_emails_per_day",
            "smtp_host",
            "smtp_port",
            "smtp_user",
            "smtp_pass",
            "clear_smtp_pass",
            "smtp_from",
            "notify_emails",
        }
        has_notif_update = isinstance(body.get("notifications"), dict) or any(k in body for k in notif_keys)
        if has_notif_update:
            if auth_enabled and (not user or not user["is_admin"]):
                return (
                    jsonify({"error": "Admin jogosultság szükséges az értesítési beállítások módosításához."}),
                    403,
                )
            if "notify_enabled" in notif_payload:
                config.notify_enabled = bool(notif_payload["notify_enabled"])
            if bool(notif_payload.get("clear_webhook")):
                config.notify_webhook_url = ""
            elif "notify_webhook_url" in notif_payload and str(notif_payload["notify_webhook_url"]).strip():
                config.notify_webhook_url = str(notif_payload["notify_webhook_url"]).strip()
            if "notify_on_scan" in notif_payload:
                config.notify_on_scan = bool(notif_payload["notify_on_scan"])
            if "notify_on_comments" in notif_payload:
                config.notify_on_comments = bool(notif_payload["notify_on_comments"])
            if "notify_min_relevance" in notif_payload:
                try:
                    config.notify_min_relevance = max(1, int(notif_payload["notify_min_relevance"]))
                except (TypeError, ValueError):
                    pass
            if "notify_eu_enabled" in notif_payload:
                config.notify_eu_enabled = bool(notif_payload["notify_eu_enabled"])
            if "notify_eu_mode" in notif_payload:
                mode = str(notif_payload["notify_eu_mode"] or "").strip().lower()
                if mode in ("off", "summary", "full"):
                    config.notify_eu_mode = mode
            if "notify_eu_min_relevance" in notif_payload:
                try:
                    config.notify_eu_min_relevance = max(
                        1, int(notif_payload["notify_eu_min_relevance"])
                    )
                except (TypeError, ValueError):
                    pass
            if "notify_eu_max_per_mail" in notif_payload:
                try:
                    config.notify_eu_max_per_mail = max(
                        0, int(notif_payload["notify_eu_max_per_mail"])
                    )
                except (TypeError, ValueError):
                    pass
            if "notify_max_emails_per_day" in notif_payload:
                try:
                    config.notify_max_emails_per_day = max(
                        0, int(notif_payload["notify_max_emails_per_day"])
                    )
                except (TypeError, ValueError):
                    pass
            if "smtp_host" in notif_payload:
                config.smtp_host = str(notif_payload["smtp_host"] or "").strip()
            if "smtp_port" in notif_payload:
                try:
                    config.smtp_port = max(1, int(notif_payload["smtp_port"]))
                except (TypeError, ValueError):
                    pass
            if "smtp_user" in notif_payload:
                config.smtp_user = str(notif_payload["smtp_user"] or "").strip()
            if "smtp_from" in notif_payload:
                config.smtp_from = str(notif_payload["smtp_from"] or "").strip()
            if bool(notif_payload.get("clear_smtp_pass")):
                config.smtp_pass = ""
            elif "smtp_pass" in notif_payload and str(notif_payload["smtp_pass"]):
                config.smtp_pass = str(notif_payload["smtp_pass"])
            if "notify_emails" in notif_payload:
                raw_emails = notif_payload["notify_emails"]
                if isinstance(raw_emails, str):
                    config.notify_emails = [
                        e.strip() for e in raw_emails.replace(";", ",").split(",") if e.strip()
                    ]
                elif isinstance(raw_emails, list):
                    config.notify_emails = [str(e).strip() for e in raw_emails if str(e).strip()]

        config.save()

        reclassified = db.reclassify_items(
            TaxClassifier(custom_keywords=config.custom_keywords, module="ado"),
            source_tax_context={s.id: s.always_include_tax_context for s in config.sources},
            source_names={s.id: s.name for s in config.sources},
            controlling_classifier=TaxClassifier(
                custom_keywords=config.controlling_custom_keywords,
                module="kontrolling",
            ),
            source_modules={s.id: s.modules for s in config.sources},
        )

        scan_started = False
        if bool(body.get("rescan", False)):
            scan_started = coordinator.start_background_scan()

        is_admin = (not auth_enabled) or bool(user and user["is_admin"])
        return jsonify(
            {
                "ok": True,
                "module": mod,
                "custom_keywords": config.get_keywords_for_module(mod),
                "auto_scan_interval_minutes": config.auto_scan_interval_minutes,
                "notifications": config.get_masked_notification_settings() if is_admin else None,
                "reclassified": reclassified,
                "scan_started": scan_started,
            }
        )

    def _today() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    def _make_send_log() -> tuple[Callable[[int], int], Callable[[int], None]]:
        """Napi e-mail kvóta (a Beállításokban állítható; 0 = korlátlan)."""
        limit = int(config.notify_max_emails_per_day or 0)
        day = _today()
        return (
            lambda count: db.try_reserve_email_slots(day, count, limit),
            lambda count: db.release_email_slots(day, count),
        )

    def _notification_recipients() -> list[dict[str, Any]]:
        """Értesítési címzettek a felhasználói adatbázisból (modul-szűrt címzéshez)."""
        try:
            users = db.list_users()
        except Exception:
            return []
        out: list[dict[str, Any]] = []
        for u in users:
            email = (u.get("email") or "").strip()
            if not email:
                continue
            mods = list(u.get("allowed_modules") or [])
            if u.get("is_admin") and not mods:
                mods = ["ado", "kontrolling"]
            out.append({"email": email, "allowed_modules": mods})
        return out

    @app.post("/api/notifications/test")
    def api_test_notification() -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges a teszt értesítéshez."}), 403
        requester = (user["display_name"] or user["username"]) if user else "Helyi Admin"
        res = send_test_notification(
            config, requester_name=requester, user_recipients=_notification_recipients()
        )
        status = 200 if res["sent"] else 400
        return jsonify(res), status

    @app.post("/api/maintenance/compact")
    def api_compact_items() -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges."}), 403
        before = db.get_stats()["total"]
        merged = db.merge_duplicate_items()
        after = db.get_stats()["total"]
        return jsonify(
            {
                "ok": True,
                "merged": merged,
                "before": before,
                "after": after,
                "message": (
                    f"{merged} duplikátum összevonva ({before} → {after} egyedi tétel)."
                    if merged
                    else "Nem találtam duplikátumot – minden tétel egyedi."
                ),
            }
        ), 200

    @app.post("/api/notifications/digest-now")
    def api_digest_now() -> tuple[Response, int]:
        user = get_current_user()
        if auth_enabled and (not user or not user["is_admin"]):
            return jsonify({"error": "Admin jogosultság szükséges az összefoglaló küldéséhez."}), 403
        body = request.get_json(silent=True) or {}
        try:
            days = max(1, int(body.get("days", 90) or 90))
        except (TypeError, ValueError):
            days = 90
        items = db.query_items(
            module="",
            days=days,
            sort_by="relevance",
            limit=12,
        )
        requester = (user["display_name"] or user["username"]) if user else "Helyi Admin"
        send_log, release_log = _make_send_log()
        res = notify_digest_now(
            config,
            items,
            requester_name=requester,
            user_recipients=_notification_recipients(),
            days=days,
            send_log=send_log,
            release_log=release_log,
        )
        status = 200 if res.get("sent") else 400
        return jsonify(res), status

    @app.get("/api/export/<fmt>")
    def api_export(fmt: str) -> Any:
        user = get_current_user()
        uid = user["id"] if user else None
        mod, err_resp = _resolve_api_module(user)
        if err_resp is not None or mod is None:
            return err_resp

        days_raw = request.args.get("days", "").strip()
        days = int(days_raw) if days_raw.isdigit() and int(days_raw) > 0 else None

        items = db.query_items(
            jurisdiction=request.args.get("jurisdiction", ""),
            category=request.args.get("category", ""),
            source_id=request.args.get("source_id", ""),
            search=request.args.get("search", ""),
            only_new=request.args.get("only_new", "").lower() in ("1", "true", "yes"),
            only_unread=request.args.get("only_unread", "").lower() in ("1", "true", "yes"),
            only_read=request.args.get("only_read", "").lower() in ("1", "true", "yes"),
            only_bills=request.args.get("only_bills", "").lower() in ("1", "true", "yes"),
            only_bookmarked=request.args.get("only_bookmarked", "").lower() in ("1", "true", "yes"),
            only_effective_changes=request.args.get("only_effective_changes", "").lower() in ("1", "true", "yes"),
            module=mod,
            days=days,
            user_id=uid,
        )
        prefix = "kontrolling-agent" if mod == "kontrolling" else "ado-agent"
        fmt_low = fmt.lower()
        if fmt_low == "xlsx":
            data = export_items_xlsx(items, latest_run=db.get_latest_scan_run(), module=mod)
            mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            filename = f"{prefix}-jelentes.xlsx"
        elif fmt_low == "csv":
            data = export_items_csv(items, module=mod)
            mime = "text/csv; charset=utf-8"
            filename = f"{prefix}-jelentes.csv"
        elif fmt_low == "html":
            data = export_items_html(items, module=mod)
            mime = "text/html; charset=utf-8"
            filename = f"{prefix}-jelentes.html"
        elif fmt_low == "md":
            data = export_items_markdown(items, module=mod)
            mime = "text/markdown; charset=utf-8"
            filename = f"{prefix}-jelentes.md"
        elif fmt_low == "json":
            data = export_items_json(items, module=mod)
            mime = "application/json; charset=utf-8"
            filename = f"{prefix}-jelentes.json"
        else:
            return jsonify({"error": "Nem támogatott formátum"}), 400

        return Response(
            data,
            mimetype=mime,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/shutdown")
    def api_shutdown() -> tuple[Response, int]:
        if web_mode:
            return jsonify({"error": "Webes szerver módban a leállítás le van tiltva."}), 403
        coordinator.stop_scheduler()
        if shutdown_callback is not None:
            threading.Timer(0.25, shutdown_callback).start()
        return jsonify({"ok": True, "message": "ADÓ Agent leáll..."}), 200

    return app


def find_free_port(host: str, preferred_port: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if s.connect_ex((host if host != "0.0.0.0" else "127.0.0.1", preferred_port)) != 0:
            return preferred_port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def run_web_server(
    config: AppConfig,
    db: Database,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    scan_on_start: bool = False,
    auth_enabled: bool = False,
) -> None:
    chosen_port = port if host == "0.0.0.0" else find_free_port(host, port)
    server_holder: dict[str, Any] = {}

    def stop_server() -> None:
        srv = server_holder.get("server")
        if srv is not None:
            try:
                srv.close()
            except Exception:
                pass
        os._exit(0)

    app = create_app(
        config,
        db,
        shutdown_callback=None if auth_enabled else stop_server,
        auth_enabled=auth_enabled,
    )
    coordinator: ScanCoordinator = app.extensions["coordinator"]
    coordinator.start_scheduler()

    if scan_on_start:
        coordinator.start_background_scan()

    srv = create_server(app, host=host, port=chosen_port, threads=8)
    server_holder["server"] = srv

    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    url = f"http://{display_host}:{chosen_port}"
    try:
        log_file = config.data_dir / "ado-agent.log"
        handlers: list[logging.Handler] = [logging.FileHandler(str(log_file), encoding="utf-8")]
        if host == "0.0.0.0":
            handlers.append(logging.StreamHandler(sys.stdout))
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            handlers=handlers,
        )
    except Exception:
        pass

    if sys.stdout is not None:
        print(f"\n  ADÓ & Kontrolling Agent v{__version__} elindult! (Auth: {'BE' if auth_enabled else 'KI'})")
        print(f"  Felület:      {url}")
        print(f"  Adatkönyvtár: {config.data_dir}\n", flush=True)

    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        srv.run()
    except KeyboardInterrupt:
        print("\nADÓ Agent leállítva.", flush=True)
    finally:
        coordinator.stop_scheduler()
        try:
            srv.close()
        except Exception:
            pass
