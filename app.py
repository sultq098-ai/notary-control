from __future__ import annotations

import datetime as dt
import email.message
import hashlib
import hmac
import json
import mimetypes
import os
import re
import shutil
import smtplib
import sqlite3
import ssl
import threading
import warnings
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

warnings.simplefilter("ignore", DeprecationWarning)
import cgi


ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
UPLOADS_DIR = ROOT / "uploads"
STATIC_DIR = ROOT / "static"
DB_PATH = DATA_DIR / "notary_control.sqlite3"
HOST = os.environ.get("HOST") or ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
PORT = int(os.environ.get("PORT") or os.environ.get("NOTARY_CONTROL_PORT", "8765"))
APP_PASSWORD = os.environ.get("NOTARY_CONTROL_PASSWORD", "123456")
APP_SECRET = os.environ.get("NOTARY_CONTROL_SECRET", "change-this-secret-before-hosting")
AUTH_COOKIE = "notary_control_session"

DOC_TYPES = {
    "statement": "Заявление",
    "turnover": "Оборотная ведомость",
    "registry": "Реестр",
    "personal_file": "Личное дело",
}


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    UPLOADS_DIR.mkdir(exist_ok=True)
    with connect() as conn:
        conn.executescript(
            """
            create table if not exists notaries (
                id integer primary key autoincrement,
                name text not null,
                email text not null,
                phone text default '',
                notes text default '',
                created_at text not null
            );

            create table if not exists cases (
                id integer primary key autoincrement,
                debtor_name text not null,
                creditor_name text not null,
                amount text default '',
                contract_number text default '',
                notary_id integer,
                status text not null default 'draft',
                sent_at text,
                due_at text,
                completed_at text,
                comment text default '',
                created_at text not null,
                foreign key(notary_id) references notaries(id)
            );

            create table if not exists documents (
                id integer primary key autoincrement,
                case_id integer not null,
                doc_type text not null,
                original_name text not null,
                stored_name text not null,
                size integer not null,
                uploaded_at text not null,
                foreign key(case_id) references cases(id)
            );

            create table if not exists settings (
                key text primary key,
                value text not null
            );
            """
        )


def now_iso() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def today() -> dt.date:
    return dt.date.today()


def add_workdays(start: dt.date, days: int) -> dt.date:
    current = start
    added = 0
    while added < days:
        current += dt.timedelta(days=1)
        if current.weekday() < 5:
            added += 1
    return current


def row_to_dict(row: sqlite3.Row | None) -> dict | None:
    return dict(row) if row else None


def slugify_filename(name: str) -> str:
    name = Path(name).name
    cleaned = re.sub(r"[^A-Za-zА-Яа-я0-9._ -]+", "_", name, flags=re.UNICODE).strip()
    cleaned = cleaned.replace(" ", "_")
    return cleaned or "document"


def read_settings(conn: sqlite3.Connection) -> dict:
    rows = conn.execute("select key, value from settings").fetchall()
    return {row["key"]: row["value"] for row in rows}


def write_settings(conn: sqlite3.Connection, payload: dict) -> None:
    allowed = {
        "smtp_host",
        "smtp_port",
        "smtp_user",
        "smtp_password",
        "smtp_from",
        "smtp_tls",
        "mail_subject",
        "mail_body",
    }
    for key, value in payload.items():
        if key in allowed:
            conn.execute(
                "insert into settings(key, value) values(?, ?) "
                "on conflict(key) do update set value=excluded.value",
                (key, str(value)),
            )


def auth_token() -> str:
    return hmac.new(APP_SECRET.encode("utf-8"), b"notary-control-auth", hashlib.sha256).hexdigest()


def case_status(case: dict) -> str:
    if case.get("completed_at"):
        return "completed"
    if case.get("due_at"):
        due = dt.date.fromisoformat(case["due_at"])
        if due < today():
            return "overdue"
        return "sent"
    return case.get("status") or "draft"


def enrich_case(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    item = dict(row)
    item["status"] = case_status(item)
    item["notary"] = None
    if item.get("notary_id"):
        item["notary"] = row_to_dict(
            conn.execute("select * from notaries where id = ?", (item["notary_id"],)).fetchone()
        )
    docs = conn.execute(
        "select id, doc_type, original_name, size from documents where case_id = ? order by doc_type",
        (item["id"],),
    ).fetchall()
    item["documents"] = [dict(doc) for doc in docs]
    if item.get("due_at") and item["status"] in {"sent", "overdue"}:
        due = dt.date.fromisoformat(item["due_at"])
        item["days_left"] = (due - today()).days
    else:
        item["days_left"] = None
    return item


def list_cases(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("select * from cases order by coalesce(due_at, created_at) asc, id desc").fetchall()
    return [enrich_case(conn, row) for row in rows]


def required_documents_present(case: dict) -> tuple[bool, list[str]]:
    present = {doc["doc_type"] for doc in case["documents"]}
    missing = [label for key, label in DOC_TYPES.items() if key not in present]
    return not missing, missing


def send_case_email(conn: sqlite3.Connection, case_id: int) -> None:
    case_row = conn.execute("select * from cases where id = ?", (case_id,)).fetchone()
    if not case_row:
        raise ValueError("Заявка не найдена.")
    case = enrich_case(conn, case_row)
    if not case.get("notary"):
        raise ValueError("Выберите нотариуса для заявки.")
    ok, missing = required_documents_present(case)
    if not ok:
        raise ValueError("Не хватает документов: " + ", ".join(missing) + ".")

    settings = read_settings(conn)
    host = settings.get("smtp_host", "").strip()
    port = int(settings.get("smtp_port", "587") or "587")
    user = settings.get("smtp_user", "").strip()
    password = settings.get("smtp_password", "")
    sender = settings.get("smtp_from", "").strip() or user
    if not host or not sender:
        raise ValueError("Заполните настройки почты: SMTP-сервер и адрес отправителя.")

    subject_template = settings.get(
        "mail_subject",
        "Пакет документов для исполнительной надписи: {debtor_name}",
    )
    body_template = settings.get(
        "mail_body",
        "Здравствуйте.\n\nНаправляю пакет документов для вынесения исполнительной надписи.\n"
        "Должник: {debtor_name}\nКредитор: {creditor_name}\nСумма: {amount}\n"
        "Договор: {contract_number}\n\nС уважением.",
    )
    context = {key: case.get(key) or "" for key in case.keys()}

    msg = email.message.EmailMessage()
    msg["From"] = sender
    msg["To"] = case["notary"]["email"]
    msg["Subject"] = subject_template.format_map(context)
    msg.set_content(body_template.format_map(context))

    for doc in case["documents"]:
        doc_row = conn.execute("select * from documents where id = ?", (doc["id"],)).fetchone()
        path = UPLOADS_DIR / str(case_id) / doc_row["stored_name"]
        content_type, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (content_type or "application/octet-stream").split("/", 1)
        with path.open("rb") as fh:
            msg.add_attachment(
                fh.read(),
                maintype=maintype,
                subtype=subtype,
                filename=doc_row["original_name"],
            )

    use_tls = settings.get("smtp_tls", "true").lower() in {"1", "true", "yes", "on"}
    if use_tls:
        with smtplib.SMTP(host, port, timeout=30) as smtp:
            smtp.starttls(context=ssl.create_default_context())
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)
    else:
        with smtplib.SMTP_SSL(host, port, timeout=30) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(msg)

    sent_date = today()
    due_date = add_workdays(sent_date, 15)
    conn.execute(
        "update cases set status = 'sent', sent_at = ?, due_at = ?, completed_at = null where id = ?",
        (sent_date.isoformat(), due_date.isoformat(), case_id),
    )


class App(BaseHTTPRequestHandler):
    server_version = "NotaryControl/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/login":
                self.send_file(STATIC_DIR / "login.html", "text/html; charset=utf-8")
            elif parsed.path == "/":
                if not self.is_authenticated():
                    self.redirect("/login")
                    return
                self.send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
            elif parsed.path.startswith("/static/"):
                filename = parsed.path.removeprefix("/static/")
                self.send_static(filename)
            elif parsed.path == "/api/session":
                self.json_response({"authenticated": self.is_authenticated()})
            elif parsed.path == "/api/notaries":
                if not self.require_auth():
                    return
                self.json_response(self.get_notaries())
            elif parsed.path == "/api/cases":
                if not self.require_auth():
                    return
                self.json_response(self.get_cases())
            elif parsed.path == "/api/settings":
                if not self.require_auth():
                    return
                self.json_response(self.get_settings())
            elif parsed.path.startswith("/files/"):
                if not self.require_auth():
                    return
                self.send_document(parsed.path)
            else:
                self.error_response(HTTPStatus.NOT_FOUND, "Страница не найдена.")
        except Exception as exc:
            self.error_response(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/login":
                self.login()
            elif parsed.path == "/api/logout":
                self.logout()
            elif not self.require_auth():
                return
            elif parsed.path == "/api/notaries":
                self.create_notary()
            elif parsed.path == "/api/cases":
                self.create_case()
            elif parsed.path.startswith("/api/cases/") and parsed.path.endswith("/send"):
                case_id = int(parsed.path.split("/")[3])
                self.send_case(case_id)
            elif parsed.path.startswith("/api/cases/") and parsed.path.endswith("/complete"):
                case_id = int(parsed.path.split("/")[3])
                self.complete_case(case_id)
            elif parsed.path == "/api/settings":
                self.save_settings()
            else:
                self.error_response(HTTPStatus.NOT_FOUND, "Маршрут не найден.")
        except ValueError as exc:
            self.error_response(HTTPStatus.BAD_REQUEST, str(exc))
        except Exception as exc:
            self.error_response(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        try:
            if not self.require_auth():
                return
            if parsed.path.startswith("/api/cases/"):
                self.delete_case(int(parsed.path.split("/")[3]))
            elif parsed.path.startswith("/api/notaries/"):
                self.delete_notary(int(parsed.path.split("/")[3]))
            else:
                self.error_response(HTTPStatus.NOT_FOUND, "Маршрут не найден.")
        except Exception as exc:
            self.error_response(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))

    def parse_json(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8") or "{}")

    def cookie_value(self, name: str) -> str:
        cookies = self.headers.get("Cookie", "")
        for part in cookies.split(";"):
            if "=" not in part:
                continue
            key, value = part.strip().split("=", 1)
            if key == name:
                return value
        return ""

    def is_authenticated(self) -> bool:
        return hmac.compare_digest(self.cookie_value(AUTH_COOKIE), auth_token())

    def require_auth(self) -> bool:
        if self.is_authenticated():
            return True
        if self.path.startswith("/api/") or self.path.startswith("/files/"):
            self.error_response(HTTPStatus.UNAUTHORIZED, "Требуется вход по паролю.")
        else:
            self.redirect("/login")
        return False

    def login(self) -> None:
        payload = self.parse_json()
        password = str(payload.get("password", ""))
        if not hmac.compare_digest(password, APP_PASSWORD):
            self.error_response(HTTPStatus.UNAUTHORIZED, "Неверный пароль.")
            return
        data = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Set-Cookie", f"{AUTH_COOKIE}={auth_token()}; HttpOnly; SameSite=Lax; Path=/")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def logout(self) -> None:
        data = json.dumps({"ok": True}, ensure_ascii=False).encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Set-Cookie", f"{AUTH_COOKIE}=; HttpOnly; SameSite=Lax; Path=/; Max-Age=0")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def parse_form(self) -> cgi.FieldStorage:
        return cgi.FieldStorage(
            fp=self.rfile,
            headers=self.headers,
            environ={
                "REQUEST_METHOD": "POST",
                "CONTENT_TYPE": self.headers.get("Content-Type"),
                "CONTENT_LENGTH": self.headers.get("Content-Length", "0"),
            },
            keep_blank_values=True,
        )

    def get_notaries(self) -> list[dict]:
        with connect() as conn:
            rows = conn.execute("select * from notaries order by name").fetchall()
            return [dict(row) for row in rows]

    def get_cases(self) -> list[dict]:
        with connect() as conn:
            return list_cases(conn)

    def get_settings(self) -> dict:
        with connect() as conn:
            settings = read_settings(conn)
            settings.setdefault("smtp_port", "587")
            settings.setdefault("smtp_tls", "true")
            settings.pop("smtp_password", None)
            return settings

    def create_notary(self) -> None:
        payload = self.parse_json()
        name = payload.get("name", "").strip()
        email_addr = payload.get("email", "").strip()
        if not name or not email_addr:
            raise ValueError("Укажите имя нотариуса и email.")
        with connect() as conn:
            conn.execute(
                "insert into notaries(name, email, phone, notes, created_at) values(?, ?, ?, ?, ?)",
                (
                    name,
                    email_addr,
                    payload.get("phone", "").strip(),
                    payload.get("notes", "").strip(),
                    now_iso(),
                ),
            )
            conn.commit()
        self.json_response(self.get_notaries(), HTTPStatus.CREATED)

    def create_case(self) -> None:
        form = self.parse_form()
        debtor = self.field_value(form, "debtor_name")
        creditor = self.field_value(form, "creditor_name")
        if not debtor or not creditor:
            raise ValueError("Укажите должника и взыскателя.")
        notary_id = self.field_value(form, "notary_id")
        with connect() as conn:
            cur = conn.execute(
                """
                insert into cases(debtor_name, creditor_name, amount, contract_number, notary_id, comment, created_at)
                values(?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    debtor,
                    creditor,
                    self.field_value(form, "amount"),
                    self.field_value(form, "contract_number"),
                    int(notary_id) if notary_id else None,
                    self.field_value(form, "comment"),
                    now_iso(),
                ),
            )
            case_id = cur.lastrowid
            case_dir = UPLOADS_DIR / str(case_id)
            case_dir.mkdir(exist_ok=True)
            for doc_type in DOC_TYPES:
                field = form[doc_type] if doc_type in form else None
                if field is not None and getattr(field, "filename", None):
                    original = slugify_filename(field.filename)
                    stored = f"{doc_type}_{original}"
                    target = case_dir / stored
                    with target.open("wb") as fh:
                        shutil.copyfileobj(field.file, fh)
                    conn.execute(
                        """
                        insert into documents(case_id, doc_type, original_name, stored_name, size, uploaded_at)
                        values(?, ?, ?, ?, ?, ?)
                        """,
                        (case_id, doc_type, field.filename, stored, target.stat().st_size, now_iso()),
                    )
            self.json_response(enrich_case(conn, conn.execute("select * from cases where id = ?", (case_id,)).fetchone()), HTTPStatus.CREATED)

    def send_case(self, case_id: int) -> None:
        with connect() as conn:
            send_case_email(conn, case_id)
            self.json_response(enrich_case(conn, conn.execute("select * from cases where id = ?", (case_id,)).fetchone()))

    def complete_case(self, case_id: int) -> None:
        with connect() as conn:
            conn.execute(
                "update cases set status = 'completed', completed_at = ? where id = ?",
                (today().isoformat(), case_id),
            )
            self.json_response(enrich_case(conn, conn.execute("select * from cases where id = ?", (case_id,)).fetchone()))

    def delete_case(self, case_id: int) -> None:
        with connect() as conn:
            conn.execute("delete from documents where case_id = ?", (case_id,))
            conn.execute("delete from cases where id = ?", (case_id,))
        shutil.rmtree(UPLOADS_DIR / str(case_id), ignore_errors=True)
        self.json_response({"ok": True})

    def delete_notary(self, notary_id: int) -> None:
        with connect() as conn:
            conn.execute("update cases set notary_id = null where notary_id = ?", (notary_id,))
            conn.execute("delete from notaries where id = ?", (notary_id,))
        self.json_response({"ok": True})

    def save_settings(self) -> None:
        payload = self.parse_json()
        with connect() as conn:
            current = read_settings(conn)
            if not payload.get("smtp_password") and current.get("smtp_password"):
                payload["smtp_password"] = current["smtp_password"]
            write_settings(conn, payload)
            conn.commit()
        self.json_response(self.get_settings())

    def field_value(self, form: cgi.FieldStorage, name: str) -> str:
        if name not in form:
            return ""
        item = form[name]
        if isinstance(item, list):
            item = item[0]
        return (item.value or "").strip() if not getattr(item, "filename", None) else ""

    def send_static(self, filename: str) -> None:
        safe = Path(unquote(filename)).name
        path = STATIC_DIR / safe
        if not path.exists():
            self.error_response(HTTPStatus.NOT_FOUND, "Файл не найден.")
            return
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_file(path, content_type)

    def send_document(self, path_value: str) -> None:
        parts = path_value.strip("/").split("/")
        if len(parts) != 3:
            self.error_response(HTTPStatus.NOT_FOUND, "Файл не найден.")
            return
        _, case_id, doc_id = parts
        with connect() as conn:
            doc = conn.execute(
                "select * from documents where id = ? and case_id = ?",
                (int(doc_id), int(case_id)),
            ).fetchone()
        if not doc:
            self.error_response(HTTPStatus.NOT_FOUND, "Файл не найден.")
            return
        file_path = UPLOADS_DIR / str(case_id) / doc["stored_name"]
        self.send_file(file_path, mimetypes.guess_type(doc["original_name"])[0] or "application/octet-stream", doc["original_name"])

    def send_file(self, path: Path, content_type: str, download_name: str | None = None) -> None:
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name.encode("ascii", "ignore").decode() or "document"}"')
        self.end_headers()
        self.wfile.write(data)

    def json_response(self, payload, status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def error_response(self, status: HTTPStatus, message: str) -> None:
        self.json_response({"error": message}, status)

    def redirect(self, target: str) -> None:
        self.send_response(HTTPStatus.FOUND)
        self.send_header("Location", target)
        self.end_headers()

    def log_message(self, format: str, *args) -> None:
        print("[%s] %s" % (self.log_date_time_string(), format % args))


def main() -> None:
    init_db()
    server = ThreadingHTTPServer((HOST, PORT), App)
    display_host = "127.0.0.1" if HOST == "0.0.0.0" else HOST
    url = f"http://{display_host}:{PORT}"
    if HOST in {"127.0.0.1", "localhost"}:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    print(f"Service is running: {url}")
    print("Keep this window open while you use the service locally.")
    print("Press Ctrl+C to stop.")
    server.serve_forever()


if __name__ == "__main__":
    main()
