"""ALIRVANCE local API, SQLite demo authentication, and Firestore-backed shared data."""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "alirvance.sqlite3"
PBKDF2_ROUNDS = 240_000
SESSION_TTL = 12 * 60 * 60
MAX_BODY_BYTES = 10 * 1024 * 1024
MAX_UPLOAD_BYTES = 600 * 1024
FIREBASE_CREDENTIALS_PATH = os.environ.get("ALIRVANCE_FIREBASE_CREDENTIALS", "").strip()
FIRESTORE_STATE_DOC = ("alirvance", "appState", "shared")
_firestore_client = None

DEMO_USERS = [
    ("warga@alirvance.demo", "Ibu Ratna Sari", "warga", "Warga123!"),
    ("admin@alirvance.demo", "Command Center 112 Surabaya", "admin", "Admin123!"),
    ("petugas@alirvance.demo", "Pak Hendro Prasetyo", "petugas", "Petugas123!"),
]


def connect_db() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def password_digest(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ROUNDS)


def merge_state_for_role(current: dict, incoming: dict, user: dict) -> dict:
    """Apply only the parts of shared state the signed-in role may change."""
    if user["role"] == "admin":
        return incoming

    merged = dict(current)
    current_reports = list(current.get("reports") or [])
    incoming_reports = list(incoming.get("reports") or [])
    current_report_ids = {item.get("id") for item in current_reports}
    current_by_id = {item.get("id"): item for item in current_reports}
    current_activities = list(current.get("activities") or [])
    current_activity_ids = {item.get("id") for item in current_activities}
    new_activities = [item for item in incoming.get("activities", []) if item.get("id") not in current_activity_ids]

    if user["role"] == "warga":
        new_reports = [
            item for item in incoming_reports
            if item.get("id") not in current_report_ids
            and item.get("reporter") == user["name"]
            and item.get("status") == "Baru"
        ]
        merged["reports"] = new_reports + current_reports
        owned_ids = {item.get("id") for item in merged["reports"] if item.get("reporter") == user["name"]}
        for item in incoming_reports:
            existing = current_by_id.get(item.get("id"))
            if existing and item.get("id") in owned_ids and item.get("status") == "Damkar Meluncur":
                existing["status"] = "Damkar Meluncur"
        current_undo = list(current.get("undoHistory") or [])
        current_undo_ids = {item.get("id") for item in current_undo}
        merged["undoHistory"] = (current_undo + [
            item for item in incoming.get("undoHistory", [])
            if item.get("id") not in current_undo_ids
            and item.get("reportId") in owned_ids
            and item.get("nextStatus") == "Damkar Meluncur"
        ])[-50:]
        current_dispatches = list(current.get("damkarDispatches") or [])
        dispatch_ids = {item.get("id") for item in current_dispatches}
        owned_locations = [item.get("location", "") for item in current_reports if item.get("reporter") == user["name"]]
        new_dispatches = [
            item for item in incoming.get("damkarDispatches", [])
            if item.get("id") not in dispatch_ids and any(location and (location in item.get("location", "") or item.get("location", "") in location) for location in owned_locations)
        ]
        merged["damkarDispatches"] = new_dispatches + current_dispatches
    elif user["role"] == "petugas":
        pending_tasks = list(current.get("officerTasks") or [])
        pending_ids = {item.get("id") for item in pending_tasks}
        completed = list(current.get("completedInspections") or [])
        completed_ids = {item.get("id") for item in completed}
        additions = [
            item for item in incoming.get("completedInspections", [])
            if item.get("id") in pending_ids and item.get("id") not in completed_ids
        ]
        valid_completed_ids = {item.get("id") for item in additions}
        merged["completedInspections"] = additions + completed
        merged["officerTasks"] = [item for item in pending_tasks if item.get("id") not in valid_completed_ids]
        current_dispatches = list(current.get("damkarDispatches") or [])
        dispatch_ids = {item.get("id") for item in current_dispatches}
        merged["damkarDispatches"] = [item for item in incoming.get("damkarDispatches", []) if item.get("id") not in dispatch_ids] + current_dispatches
    merged["activities"] = (current_activities + new_activities)[-200:]
    return merged


def initialize_db() -> None:
    with connect_db() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                email TEXT NOT NULL UNIQUE COLLATE NOCASE,
                name TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('warga', 'admin', 'petugas')),
                salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS app_state (
                id INTEGER PRIMARY KEY CHECK(id = 1),
                state_json TEXT,
                revision INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER,
                updated_by INTEGER REFERENCES users(id)
            );
            INSERT OR IGNORE INTO app_state(id, state_json, revision) VALUES (1, NULL, 0);
            """
        )
        for email, name, role, password in DEMO_USERS:
            salt = secrets.token_bytes(16)
            db.execute(
                "INSERT OR IGNORE INTO users(email,name,role,salt,password_hash,created_at) VALUES(?,?,?,?,?,?)",
                (email, name, role, salt, password_digest(password, salt), int(time.time())),
            )


def initialize_firestore():
    """Use Firestore for shared application state when credentials are configured."""
    global _firestore_client
    if not FIREBASE_CREDENTIALS_PATH:
        return None
    try:
        import firebase_admin
        from firebase_admin import credentials, firestore
    except ImportError as exc:
        raise RuntimeError("Firebase aktif tetapi paket belum terpasang. Jalankan: pip install -r requirements.txt") from exc

    try:
        firebase_admin.get_app()
    except ValueError:
        firebase_admin.initialize_app(credentials.Certificate(FIREBASE_CREDENTIALS_PATH))
    _firestore_client = firestore.client()
    # Carry forward an existing shared SQLite snapshot once when Firebase is empty.
    collection, document, key = FIRESTORE_STATE_DOC
    reference = _firestore_client.collection(collection).document(document).collection(key).document("current")
    if not reference.get().exists:
        with connect_db() as db:
            row = db.execute("SELECT state_json, revision, updated_at FROM app_state WHERE id=1").fetchone()
        if row and row["state_json"]:
            migrated_state = migrate_inline_photos(json.loads(row["state_json"]))
            reference.set({
                "state": migrated_state,
                "revision": row["revision"],
                "updatedAt": row["updated_at"],
                "migratedFrom": "sqlite",
            })
    return _firestore_client


def store_uploaded_photo(data_url: str, user: dict) -> str:
    if _firestore_client is None:
        raise RuntimeError("Firebase Firestore belum dikonfigurasi.")
    if not isinstance(data_url, str) or "," not in data_url:
        raise ValueError("Format foto tidak valid.")
    header, encoded = data_url.split(",", 1)
    mime_type = header[5:].split(";", 1)[0].lower() if header.startswith("data:") else ""
    extensions = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
    if mime_type not in extensions or ";base64" not in header:
        raise ValueError("Gunakan foto JPG, PNG, atau WebP.")
    try:
        content = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Isi file foto tidak valid.") from exc
    if not content or len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("Ukuran foto setelah kompresi maksimal 600 KB.")
    media_id = uuid.uuid4().hex
    _firestore_client.collection("alirvanceMedia").document(media_id).set({
        "content": content,
        "contentType": mime_type,
        "uploadedBy": str(user["id"]),
        "createdAt": time.time(),
    })
    return f"firestore-media/{media_id}"


def migrate_inline_photos(state: dict) -> dict:
    """Move old data-URL photos out of the shared snapshot before Firestore migration."""
    image_fields = [("reports", "photo"), ("completedInspections", "beforePhoto"), ("completedInspections", "afterPhoto")]
    for collection_name, field_name in image_fields:
        for item in state.get(collection_name, []) or []:
            data_url = item.get(field_name)
            if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
                continue
            try:
                header, encoded = data_url.split(",", 1)
                mime_type = header[5:].split(";", 1)[0].lower()
                content = base64.b64decode(encoded, validate=True)
                if mime_type not in {"image/jpeg", "image/png", "image/webp"} or len(content) > MAX_UPLOAD_BYTES:
                    raise ValueError("legacy image too large or unsupported")
                media_id = uuid.uuid4().hex
                _firestore_client.collection("alirvanceMedia").document(media_id).set({
                    "content": content,
                    "contentType": mime_type,
                    "uploadedBy": "sqlite-migration",
                    "createdAt": time.time(),
                })
                item[field_name] = f"firestore-media/{media_id}"
            except Exception:
                item[field_name] = ""
                print(f"Foto lama pada {collection_name}.{field_name} dilewati saat migrasi (format/ukuran tidak didukung).")
    return state


def get_shared_state():
    if _firestore_client is not None:
        collection, document, key = FIRESTORE_STATE_DOC
        snapshot = _firestore_client.collection(collection).document(document).collection(key).document("current").get()
        data = snapshot.to_dict() if snapshot.exists else None
        if data and hasattr(data.get("updatedAt"), "isoformat"):
            data["updatedAt"] = data["updatedAt"].isoformat()
        return data
    with connect_db() as db:
        row = db.execute("SELECT state_json, revision, updated_at FROM app_state WHERE id=1").fetchone()
    return {
        "state": json.loads(row["state_json"]) if row["state_json"] else None,
        "revision": row["revision"],
        "updatedAt": row["updated_at"],
    }


def save_shared_state(state: dict, expected_revision: int, user: dict):
    """Atomically save shared state and reject stale writes in either database."""
    if _firestore_client is not None:
        from firebase_admin import firestore
        collection, document, key = FIRESTORE_STATE_DOC
        reference = _firestore_client.collection(collection).document(document).collection(key).document("current")
        transaction = _firestore_client.transaction()

        @firestore.transactional
        def update(transaction):
            snapshot = reference.get(transaction=transaction)
            current = snapshot.to_dict() if snapshot.exists else None
            current_revision = int((current or {}).get("revision", 0))
            if expected_revision != current_revision:
                return {"conflict": True, "revision": current_revision, "state": (current or {}).get("state")}
            current_state = (current or {}).get("state")
            stored_state = state if current_state is None else merge_state_for_role(current_state, state, user)
            revision = current_revision + 1
            transaction.set(reference, {
                "state": stored_state,
                "revision": revision,
                "updatedAt": firestore.SERVER_TIMESTAMP,
                "updatedBy": user["email"],
            })
            return {"conflict": False, "revision": revision, "state": stored_state}

        return update(transaction)

    with connect_db() as db:
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT revision, state_json FROM app_state WHERE id=1").fetchone()
        if expected_revision != current["revision"]:
            db.execute("ROLLBACK")
            return {
                "conflict": True,
                "revision": current["revision"],
                "state": json.loads(current["state_json"]) if current["state_json"] else None,
            }
        revision = current["revision"] + 1
        current_state = json.loads(current["state_json"]) if current["state_json"] else None
        stored_state = state if current_state is None else merge_state_for_role(current_state, state, user)
        db.execute(
            "UPDATE app_state SET state_json=?, revision=?, updated_at=?, updated_by=? WHERE id=1",
            (json.dumps(stored_state, ensure_ascii=False, separators=(",", ":")), revision, int(time.time()), user["id"]),
        )
        db.execute("COMMIT")
    return {"conflict": False, "revision": revision, "state": stored_state}


class Handler(SimpleHTTPRequestHandler):
    server_version = "ALIRVANCE/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.log_date_time_string(), fmt % args))

    def translate_path(self, path: str) -> str:
        # The SQLite database and its journal must never be served as static files.
        parsed = urlparse(path)
        relative = parsed.path.lstrip("/")
        if relative == "data" or relative.startswith("data/"):
            return str(ROOT / "__blocked_data_path__")
        return super().translate_path(path)

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _image(self, content_type: str, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("Content-Length tidak valid.") from exc
        if size < 0 or size > MAX_BODY_BYTES:
            raise ValueError("Ukuran permintaan melebihi batas 10 MB.")
        raw = self.rfile.read(size)
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Isi permintaan harus berupa JSON yang valid.") from exc
        if not isinstance(value, dict):
            raise ValueError("Isi permintaan harus berupa objek JSON.")
        return value

    def _current_user(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return None
        token_hash = hashlib.sha256(header[7:].encode("utf-8")).hexdigest()
        now = int(time.time())
        with connect_db() as db:
            row = db.execute(
                "SELECT users.id, users.email, users.name, users.role "
                "FROM sessions JOIN users ON users.id=sessions.user_id "
                "WHERE sessions.token_hash=? AND sessions.expires_at>?",
                (token_hash, now),
            ).fetchone()
        return dict(row) if row else None

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/api/health":
            self._json(200, {
                "ok": True,
                "database": "firestore" if _firestore_client is not None else "sqlite",
                "photoStorage": "firestore-media" if _firestore_client is not None else "not-configured",
            })
            return
        if path == "/api/uploads":
            user = self._current_user()
            if not user:
                self._json(401, {"error": "Sesi tidak valid atau sudah berakhir."})
                return
            if _firestore_client is None:
                self._json(503, {"error": "Firebase Firestore belum dikonfigurasi."})
                return
            object_name = parse_qs(urlparse(self.path).query).get("path", [""])[0]
            parts = object_name.split("/")
            if len(parts) != 2 or parts[0] != "firestore-media" or not re.fullmatch(r"[a-f0-9]{32}", parts[1]):
                self._json(400, {"error": "Lokasi foto tidak valid."})
                return
            try:
                photo = _firestore_client.collection("alirvanceMedia").document(parts[1]).get()
                if not photo.exists:
                    self._json(404, {"error": "Foto tidak ditemukan."})
                    return
                record = photo.to_dict() or {}
                self._image(record.get("contentType", "application/octet-stream"), record.get("content", b""))
            except Exception as exc:
                print(f"Gagal membaca foto Firestore: {exc}")
                self._json(503, {"error": "Foto tidak dapat dimuat dari Firestore."})
            return
        if path == "/api/state":
            user = self._current_user()
            if not user:
                self._json(401, {"error": "Sesi tidak valid atau sudah berakhir."})
                return
            try:
                snapshot = get_shared_state()
            except Exception as exc:
                print(f"Gagal membaca state: {exc}")
                self._json(503, {"error": "Database tidak dapat membaca data. Periksa koneksi Firebase dan kredensial server."})
                return
            self._json(200, {
                "state": snapshot.get("state") if snapshot else None,
                "revision": snapshot.get("revision", 0) if snapshot else 0,
                "updatedAt": snapshot.get("updatedAt") if snapshot else None,
                "user": user,
            })
            return
        super().do_GET()

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/logout":
            header = self.headers.get("Authorization", "")
            if header.startswith("Bearer "):
                token_hash = hashlib.sha256(header[7:].encode("utf-8")).hexdigest()
                with connect_db() as db:
                    db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
            self._json(200, {"ok": True})
            return
        try:
            payload = self._body()
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return

        if path == "/api/uploads":
            user = self._current_user()
            if not user:
                self._json(401, {"error": "Sesi tidak valid atau sudah berakhir."})
                return
            try:
                object_name = store_uploaded_photo(payload.get("dataUrl"), user)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
                return
            except Exception as exc:
                print(f"Gagal menyimpan foto Firestore: {exc}")
                self._json(503, {"error": str(exc) if isinstance(exc, RuntimeError) else "Foto gagal disimpan ke Firestore."})
                return
            self._json(201, {"path": object_name})
            return

        if path == "/api/register":
            name = str(payload.get("name", "")).strip()
            email = str(payload.get("email", "")).strip().lower()
            password = str(payload.get("password", ""))
            if len(name) < 2 or len(name) > 80:
                self._json(400, {"error": "Nama harus berisi 2–80 karakter."})
                return
            if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
                self._json(400, {"error": "Format email tidak valid."})
                return
            if len(password) < 8 or len(password) > 128:
                self._json(400, {"error": "Kata sandi harus berisi 8–128 karakter."})
                return
            salt = secrets.token_bytes(16)
            try:
                with connect_db() as db:
                    db.execute(
                        "INSERT INTO users(email,name,role,salt,password_hash,created_at) VALUES(?,?,?,?,?,?)",
                        (email, name, "warga", salt, password_digest(password, salt), int(time.time())),
                    )
            except sqlite3.IntegrityError:
                self._json(409, {"error": "Email tersebut sudah terdaftar."})
                return
            self._json(201, {"ok": True, "message": "Akun warga berhasil dibuat. Silakan masuk."})
            return

        if path == "/api/login":
            email = str(payload.get("email", "")).strip().lower()
            password = str(payload.get("password", ""))
            with connect_db() as db:
                row = db.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
                if not row or not hmac.compare_digest(password_digest(password, row["salt"]), row["password_hash"]):
                    self._json(401, {"error": "Email atau kata sandi tidak sesuai."})
                    return
                token = secrets.token_urlsafe(32)
                db.execute("DELETE FROM sessions WHERE expires_at<=?", (int(time.time()),))
                db.execute(
                    "INSERT INTO sessions(token_hash,user_id,expires_at) VALUES(?,?,?)",
                    (hashlib.sha256(token.encode("utf-8")).hexdigest(), row["id"], int(time.time()) + SESSION_TTL),
                )
            self._json(200, {
                "token": token,
                "user": {"email": row["email"], "name": row["name"], "role": row["role"]},
            })
            return

        self._json(404, {"error": "Endpoint tidak ditemukan."})

    def do_PUT(self):
        if urlparse(self.path).path != "/api/state":
            self._json(404, {"error": "Endpoint tidak ditemukan."})
            return
        user = self._current_user()
        if not user:
            self._json(401, {"error": "Sesi tidak valid atau sudah berakhir."})
            return
        try:
            payload = self._body()
            state = payload.get("state")
            expected_revision = int(payload.get("revision", -1))
            if not isinstance(state, dict):
                raise ValueError("Data aplikasi harus berupa objek.")
            for key in ("sensors", "reports", "damkarDispatches", "officerTasks", "completedInspections", "activities", "undoHistory"):
                if not isinstance(state.get(key), list):
                    raise ValueError(f"Properti {key} harus berupa daftar.")
            if not isinstance(state.get("thresholds"), dict):
                raise ValueError("Properti thresholds harus berupa objek.")
        except (ValueError, TypeError) as exc:
            self._json(400, {"error": str(exc)})
            return

        try:
            result = save_shared_state(state, expected_revision, user)
        except Exception as exc:
            print(f"Gagal menyimpan state: {exc}")
            self._json(503, {"error": "Database tidak dapat menyimpan data. Periksa koneksi Firebase dan kredensial server."})
            return
        if result["conflict"]:
            self._json(409, {
                "error": "Data telah diperbarui pengguna lain.",
                "revision": result["revision"],
                "state": result["state"],
            })
            return
        self._json(200, {"ok": True, "revision": result["revision"], "state": result["state"]})

    def send_error(self, code, message=None, explain=None):
        if urlparse(self.path).path.startswith("/api/"):
            self._json(code, {"error": message or "Permintaan tidak dapat diproses."})
            return
        super().send_error(code, message, explain)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Jalankan ALIRVANCE dengan SQLite atau Firebase Firestore untuk state aplikasi.")
    parser.add_argument("--host", default="127.0.0.1", help="Default hanya komputer ini; gunakan 0.0.0.0 untuk akses LAN.")
    parser.add_argument("--port", default=8000, type=int)
    args = parser.parse_args()
    initialize_db()
    try:
        initialize_firestore()
    except Exception as exc:
        raise SystemExit(f"Firebase tidak dapat diinisialisasi: {exc}") from exc
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"ALIRVANCE berjalan di http://{args.host}:{args.port}")
    print(f"Database state dan media: {'Firebase Firestore' if _firestore_client is not None else 'SQLite (lokal)'}; akun dan sesi: SQLite")
    print("Akun demo: warga@alirvance.demo / Warga123! | admin@alirvance.demo / Admin123! | petugas@alirvance.demo / Petugas123!")
    print("Tekan Ctrl+C untuk berhenti.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer ALIRVANCE dihentikan.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
