"""Local dashboard for indexing GST Extractor exports and documents."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask


BASE_DIR = Path(__file__).resolve().parent
ACCOUNT_CONFIG_PATH = BASE_DIR / "config" / "accounts.json"


def resolve_downloads_dir() -> Path:
    configured_root = os.environ.get("GST_DOWNLOADS_DIR")
    if configured_root:
        path = Path(configured_root)
        return path if path.is_absolute() else BASE_DIR / path

    candidates = [BASE_DIR / "downloads", BASE_DIR / "downloads_1"]
    for candidate in candidates:
        if not candidate.is_dir():
            continue
        for account_root in candidate.iterdir():
            if not account_root.is_dir():
                continue
            summary_path = account_root / f"gst_notices_orders_{account_root.name}.csv"
            if summary_path.is_file():
                return candidate
    return next(
        (candidate for candidate in candidates if candidate.is_dir()),
        candidates[0],
    )


DOWNLOADS_DIR = resolve_downloads_dir()
APP_DATA_DIR = BASE_DIR / "Data"
DATABASE_PATH = APP_DATA_DIR / "dashboard.sqlite3"
DASHBOARD_PATH = BASE_DIR / "dashboard.html"

@asynccontextmanager
async def app_lifespan(_app: FastAPI):
    initialize_database()
    with connect_database() as connection:
        connection.execute(
            """UPDATE portal_jobs
               SET status = 'interrupted', phase = 'interrupted',
                   message = 'Dashboard restarted before this portal check finished. Run it again.',
                   finished_at = ?, updated_at = ?
               WHERE status IN (
                   'queued', 'waiting_login', 'navigating', 'scanning',
                   'processing', 'comparing'
               )""",
            (utc_now(), utc_now()),
        )
    yield


app = FastAPI(title="GST Extractor Local Dashboard", lifespan=app_lifespan)


SCHEMA = """
PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    root_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notices (
    account_id TEXT NOT NULL,
    notice_id TEXT NOT NULL,
    case_type TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    issue_date TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL DEFAULT '',
    case_status TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY (account_id, notice_id, case_type),
    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
);
CREATE TABLE IF NOT EXISTS documents (
    document_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    notice_id TEXT NOT NULL DEFAULT '',
    case_type TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL UNIQUE,
    filename TEXT NOT NULL,
    document_type TEXT NOT NULL DEFAULT '',
    indexed_at TEXT NOT NULL,
    FOREIGN KEY (account_id) REFERENCES accounts(account_id)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    status TEXT NOT NULL,
    accounts_seen INTEGER NOT NULL DEFAULT 0,
    notices_seen INTEGER NOT NULL DEFAULT 0,
    new_notice_count INTEGER NOT NULL DEFAULT 0,
    documents_seen INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS portal_jobs (
    job_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    total_ids INTEGER NOT NULL DEFAULT 0,
    new_ids INTEGER NOT NULL DEFAULT 0,
    retry_cases INTEGER NOT NULL DEFAULT 0,
    processed_cases INTEGER NOT NULL DEFAULT 0,
    total_cases INTEGER NOT NULL DEFAULT 0,
    failed_cases INTEGER NOT NULL DEFAULT 0,
    pages_read INTEGER NOT NULL DEFAULT 0,
    notices_seen INTEGER NOT NULL DEFAULT 0,
    current_notice_id TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS submissions (
    submission_id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    notice_id TEXT NOT NULL,
    case_type TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL,
    filed_at TEXT NOT NULL DEFAULT '',
    arn TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (account_id, notice_id, case_type)
);
CREATE INDEX IF NOT EXISTS idx_notices_account_type
    ON notices(account_id, case_type);
CREATE INDEX IF NOT EXISTS idx_documents_account_notice
    ON documents(account_id, notice_id);
CREATE INDEX IF NOT EXISTS idx_submissions_account_status
    ON submissions(account_id, status);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect_database(path: Path = DATABASE_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(path: Path = DATABASE_PATH) -> None:
    with connect_database(path) as connection:
        connection.executescript(SCHEMA)
        job_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(portal_jobs)")
        }
        if "retry_cases" not in job_columns:
            connection.execute(
                "ALTER TABLE portal_jobs ADD COLUMN retry_cases INTEGER NOT NULL DEFAULT 0"
            )


class SubmissionPayload(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    notice_id: str = Field(min_length=1, max_length=180)
    case_type: str = Field(default="", max_length=180)
    status: Literal["Draft", "In Progress", "Ready", "Submitted", "Acknowledged", "Rejected"]
    filed_at: str = Field(default="", max_length=10)
    arn: str = Field(default="", max_length=180)
    notes: str = Field(default="", max_length=2000)


class AccountCredentialsPayload(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=512)


class PortalRetryPayload(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    notice_id: str = Field(min_length=1, max_length=180)
    case_type: str = Field(max_length=180)


class SingleCaseExtractPayload(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    notice_id: str = Field(min_length=1, max_length=180)
    case_type: str = Field(default="", max_length=180)


class ArchiveDeletePayload(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    case_type: str = Field(max_length=180)
    notice_id: str | None = Field(default=None, max_length=180)


def list_submissions(
    account_id: str = "",
    database_path: Path | None = None,
) -> list[dict[str, Any]]:
    database_path = database_path or DATABASE_PATH
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        rows = connection.execute(
            """SELECT submission_id, account_id, notice_id, case_type, status,
                      filed_at, arn, notes, created_at, updated_at
               FROM submissions
               WHERE (? = '' OR account_id = ?)
               ORDER BY updated_at DESC, notice_id""",
            (account_id, account_id),
        )
        return [dict(row) for row in rows]


def save_submission(
    payload: SubmissionPayload,
    database_path: Path | None = None,
) -> dict[str, Any]:
    database_path = database_path or DATABASE_PATH
    initialize_database(database_path)
    now = utc_now()
    with connect_database(database_path) as connection:
        connection.execute(
            """INSERT INTO submissions (
                   account_id, notice_id, case_type, status, filed_at, arn,
                   notes, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(account_id, notice_id, case_type) DO UPDATE SET
                   status = excluded.status,
                   filed_at = excluded.filed_at,
                   arn = excluded.arn,
                   notes = excluded.notes,
                   updated_at = excluded.updated_at""",
            (
                payload.account_id.strip(),
                payload.notice_id.strip(),
                payload.case_type.strip(),
                payload.status,
                payload.filed_at.strip(),
                payload.arn.strip(),
                payload.notes.strip(),
                now,
                now,
            ),
        )
        row = connection.execute(
            """SELECT submission_id, account_id, notice_id, case_type, status,
                      filed_at, arn, notes, created_at, updated_at
               FROM submissions
               WHERE account_id = ? AND notice_id = ? AND case_type = ?""",
            (payload.account_id.strip(), payload.notice_id.strip(), payload.case_type.strip()),
        ).fetchone()
        return dict(row)


def read_manual_review_entries(path: Path = BASE_DIR / "needs_manual_review.txt") -> list[dict[str, str]]:
    if not path.exists():
        return []
    entries: list[dict[str, str]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        value = raw_line.strip()
        if not value:
            continue
        if " | " in value:
            notice_id, case_type = value.split(" | ", 1)
        else:
            notice_id, case_type = value, ""
        notice_id = notice_id.strip()
        case_type = case_type.strip()
        if notice_id:
            entries.append({"notice_id": notice_id, "case_type": case_type})
    return entries


def write_manual_review_entries(entries: list[dict[str, str]], path: Path = BASE_DIR / "needs_manual_review.txt") -> None:
    unique_entries: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for entry in entries:
        notice_id = str(entry.get("notice_id", "")).strip()
        case_type = str(entry.get("case_type", "")).strip()
        item = (notice_id, case_type)
        if not notice_id or item in seen:
            continue
        seen.add(item)
        unique_entries.append({"notice_id": notice_id, "case_type": case_type})
    if not unique_entries:
        path.unlink(missing_ok=True)
        return
    path.write_text(
        "\n".join(
            f"{entry['notice_id']} | {entry['case_type']}" if entry['case_type'] else entry['notice_id']
            for entry in unique_entries
        ) + "\n",
        encoding="utf-8",
    )


class ManualReviewPayload(BaseModel):
    notice_id: str = Field(default="", max_length=180)
    case_type: str = Field(default="", max_length=180)


def reset_all_generated_data() -> dict[str, Any]:
    """Clear indexed data and generated archives while preserving app source files."""
    deleted_paths: list[str] = []
    connection = connect_database(DATABASE_PATH)
    try:
        for table in (
            "documents", "notices", "submissions", "accounts", "runs", "portal_jobs"
        ):
            connection.execute(f"DELETE FROM {table}")
        connection.execute(
            "DELETE FROM sqlite_sequence WHERE name IN "
            "('documents', 'runs', 'submissions')"
        )
        connection.commit()
    finally:
        connection.close()

    target_paths = [
        APP_DATA_DIR / "archives",
        BASE_DIR / "downloads",
        BASE_DIR / "downloads_1",
        BASE_DIR / "down",
        BASE_DIR / "needs_manual_review.txt",
    ]
    for pattern in ("gst_notices_orders*.csv", "gst_notices_orders_dates*.csv"):
        for path in BASE_DIR.glob(pattern):
            if path.is_file():
                target_paths.append(path)

    for target in target_paths:
        if target is None:
            continue
        if target.is_dir():
            shutil.rmtree(target)
            deleted_paths.append(
                str(target.relative_to(BASE_DIR))
                if target.is_relative_to(BASE_DIR)
                else str(target)
            )
        elif target.exists():
            target.unlink()
            deleted_paths.append(
                str(target.relative_to(BASE_DIR))
                if target.is_relative_to(BASE_DIR)
                else str(target)
            )

    global DOWNLOADS_DIR
    DOWNLOADS_DIR = resolve_downloads_dir()
    initialize_database()
    return {
        "status": "reset",
        "deleted_paths": deleted_paths,
        "message": "Deleted local archive database and generated folders.",
    }


def _remove_summary_rows(
    path: Path,
    case_type: str,
    notice_id: str | None,
) -> int:
    if not path.is_file():
        return 0
    with path.open("r", newline="", encoding="utf-8-sig") as source:
        reader = csv.DictReader(source)
        fieldnames = reader.fieldnames or []
        rows = list(reader)
    retained = [
        row for row in rows
        if not (
            (row.get("Type") or "").strip() == case_type
            and (notice_id is None
                 or (row.get("Notice_Demand_Order_Id") or "").strip() == notice_id)
        )
    ]
    removed = len(rows) - len(retained)
    if removed:
        temporary_path = path.with_name(f"{path.name}.tmp")
        with temporary_path.open("w", newline="", encoding="utf-8-sig") as output:
            writer = csv.DictWriter(output, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(retained)
        temporary_path.replace(path)
    return removed


def delete_archive_scope(
    account_id: str,
    case_type: str,
    notice_id: str | None = None,
    *,
    database_path: Path | None = None,
    downloads_dir: Path | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Delete one case or one account/category from the local archive."""
    import main as scraper

    database_path = Path(database_path or DATABASE_PATH)
    downloads_dir = Path(downloads_dir or DOWNLOADS_DIR).resolve()
    base_dir = Path(base_dir or BASE_DIR).resolve()
    account_id = account_id.strip()
    case_type = case_type.strip()
    notice_id = notice_id.strip() if notice_id is not None else None
    initialize_database(database_path)

    with connect_database(database_path) as connection:
        active_job = connection.execute(
            """SELECT 1 FROM portal_jobs WHERE status IN (
                   'queued', 'waiting_login', 'navigating', 'scanning',
                   'processing', 'comparing'
               ) LIMIT 1"""
        ).fetchone()
        if active_job:
            raise HTTPException(
                status_code=409,
                detail="Archive deletion is unavailable while a portal check is running.",
            )
        account = connection.execute(
            "SELECT root_path FROM accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if account is None:
            raise HTTPException(status_code=404, detail="Archive account not found.")
        account_root = (base_dir / account["root_path"]).resolve()
        if not account_root.is_relative_to(downloads_dir):
            raise HTTPException(status_code=409, detail="Archive path is outside downloads.")

        if notice_id is None:
            records = connection.execute(
                """SELECT notice_id FROM notices
                   WHERE account_id = ? AND case_type = ?""",
                (account_id, case_type),
            ).fetchall()
        else:
            records = connection.execute(
                """SELECT notice_id FROM notices
                   WHERE account_id = ? AND case_type = ? AND notice_id = ?""",
                (account_id, case_type, notice_id),
            ).fetchall()
        if not records:
            raise HTTPException(status_code=404, detail="Archive case/category not found.")

        params = (account_id, case_type) if notice_id is None else (
            account_id, case_type, notice_id
        )
        if notice_id is None:
            connection.execute(
                "DELETE FROM documents WHERE account_id = ? AND case_type = ?", params
            )
            connection.execute(
                "DELETE FROM submissions WHERE account_id = ? AND case_type = ?", params
            )
            connection.execute(
                "DELETE FROM notices WHERE account_id = ? AND case_type = ?", params
            )
        else:
            connection.execute(
                """DELETE FROM documents
                   WHERE account_id = ? AND case_type = ? AND notice_id = ?""",
                params,
            )
            connection.execute(
                """DELETE FROM submissions
                   WHERE account_id = ? AND case_type = ? AND notice_id = ?""",
                params,
            )
            connection.execute(
                """DELETE FROM notices
                   WHERE account_id = ? AND case_type = ? AND notice_id = ?""",
                params,
            )

    safe_type = scraper.normalize_case_type_name(case_type)
    category_root = (account_root / safe_type).resolve()
    if not category_root.is_relative_to(account_root):
        raise HTTPException(status_code=409, detail="Category path is outside account folder.")
    target_root = category_root
    if notice_id is not None:
        target_root = (
            category_root / scraper.notice_folder_name(notice_id, case_type)
        ).resolve()
        if not target_root.is_relative_to(category_root):
            raise HTTPException(status_code=409, detail="Case path is outside category folder.")
    if target_root.is_dir():
        shutil.rmtree(target_root)

    export_name = scraper.sanitize_account_name(account_id)
    summary_path = account_root / f"gst_notices_orders_{export_name}.csv"
    dates_path = account_root / f"gst_notices_orders_dates_{export_name}.csv"
    removed_rows = _remove_summary_rows(summary_path, case_type, notice_id)
    _remove_summary_rows(dates_path, case_type, notice_id)
    return {
        "status": "deleted",
        "deleted_records": len(records),
        "deleted_summary_rows": removed_rows,
        "message": (
            f"Deleted {notice_id} from {case_type or 'Uncategorized'}."
            if notice_id is not None
            else f"Deleted category {case_type or 'Uncategorized'}."
        ),
    }


def upsert_summary_rows(
    connection: sqlite3.Connection,
    account_id: str,
    rows: list[dict[str, str]],
    baseline: bool,
) -> tuple[int, int]:
    """Import CSV rows and return (valid row count, IDs first seen this sync)."""
    now = utc_now()
    row_count = 0
    new_count = 0
    for row in rows:
        notice_id = (row.get("Notice_Demand_Order_Id") or "").strip()
        if not notice_id:
            continue
        row_count += 1
        known = connection.execute(
            "SELECT 1 FROM notices WHERE account_id = ? AND notice_id = ? LIMIT 1",
            (account_id, notice_id),
        ).fetchone()
        if known is None and not baseline:
            new_count += 1
        connection.execute(
            """
            INSERT INTO notices (
                account_id, notice_id, case_type, description, issue_date,
                due_date, case_status, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, notice_id, case_type) DO UPDATE SET
                case_type = excluded.case_type,
                description = excluded.description,
                issue_date = excluded.issue_date,
                due_date = excluded.due_date,
                case_status = excluded.case_status,
                last_seen_at = excluded.last_seen_at
            """,
            (
                account_id,
                notice_id,
                (row.get("Type") or "").strip(),
                (row.get("Description") or "").strip(),
                (row.get("Date_of_Issuance") or "").strip(),
                (row.get("Due_Date") or "").strip(),
                (row.get("Status") or "").strip(),
                now,
                now,
            ),
        )
    return row_count, new_count


def find_notice_id(path: Path, account_root: Path) -> str:
    """Infer the notice ID from a case folder named ID__Case_Type."""
    for parent in path.parents:
        if parent == account_root:
            break
        if "__" in parent.name:
            return parent.name.split("__", 1)[0]
    return ""


def find_case_folder(path: Path, account_root: Path) -> Path | None:
    account_root = account_root.resolve()
    for parent in path.resolve().parents:
        if parent == account_root:
            break
        if "__" in parent.name:
            return parent
    return None


def normalize_case_type(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", value or "").strip("._")
    return normalized or "Other_Type"


def index_account_files(
    connection: sqlite3.Connection,
    account_id: str,
    account_root: Path,
) -> int:
    if not account_root.exists():
        return 0
    connection.execute(
        "DELETE FROM documents WHERE account_id = ? AND lower(filename) LIKE '%.csv'",
        (account_id,),
    )
    now = utc_now()
    file_count = 0
    for path in account_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        notice_id = find_notice_id(path, account_root)
        if not notice_id:
            continue
        case_folder = find_case_folder(path, account_root)
        case_type = case_folder.parent.name if case_folder else ""
        relative_path = path.relative_to(BASE_DIR).as_posix()
        connection.execute(
            """
            INSERT INTO documents (
                account_id, notice_id, case_type, file_path, filename,
                document_type, indexed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(file_path) DO UPDATE SET
                account_id = excluded.account_id,
                notice_id = excluded.notice_id,
                case_type = excluded.case_type,
                filename = excluded.filename,
                document_type = excluded.document_type,
                indexed_at = excluded.indexed_at
            """,
            (
                account_id,
                notice_id,
                case_type,
                relative_path,
                path.name,
                path.parent.name,
                now,
            ),
        )
        file_count += 1

    existing_records = connection.execute(
        "SELECT document_id, file_path FROM documents WHERE account_id = ?",
        (account_id,),
    ).fetchall()
    stale_ids = [
        row["document_id"]
        for row in existing_records
        if not (BASE_DIR / row["file_path"]).is_file()
    ]
    if stale_ids:
        connection.executemany(
            "DELETE FROM documents WHERE document_id = ?",
            [(doc_id,) for doc_id in stale_ids],
        )
    return file_count


def discover_account_roots(
    downloads_dir: Path = DOWNLOADS_DIR,
) -> list[tuple[str, Path, Path]]:
    """Find account folders containing the scraper's summary CSV export."""
    if not downloads_dir.exists():
        return []
    discovered = []
    for account_root in sorted(downloads_dir.iterdir()):
        if not account_root.is_dir():
            continue
        account_id = account_root.name
        summary_path = account_root / f"gst_notices_orders_{account_id}.csv"
        if summary_path.is_file():
            discovered.append((account_id, account_root, summary_path))
    return discovered


def sync_local_exports(
    downloads_dir: Path = DOWNLOADS_DIR,
    database_path: Path = DATABASE_PATH,
) -> dict[str, Any]:
    """Index current local CSV/PDF files; this does not contact the GST portal."""
    initialize_database(database_path)
    started_at = utc_now()
    account_count = 0
    notice_count = 0
    new_notice_count = 0
    document_count = 0
    errors: list[str] = []
    baseline_accounts: list[str] = []
    account_roots = discover_account_roots(downloads_dir)

    with connect_database(database_path) as connection:
        for account_id, account_root, summary_path in account_roots:
            previous_count = connection.execute(
                "SELECT COUNT(*) FROM notices WHERE account_id = ?",
                (account_id,),
            ).fetchone()[0]
            connection.execute(
                """INSERT INTO accounts(account_id, display_name, root_path, created_at)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(account_id) DO UPDATE SET
                     display_name = excluded.display_name,
                     root_path = excluded.root_path""",
                (account_id, account_id, account_root.relative_to(BASE_DIR).as_posix(), started_at),
            )
            try:
                with summary_path.open(
                    "r", newline="", encoding="utf-8-sig"
                ) as source:
                    reader = csv.DictReader(source)
                    if not reader.fieldnames or "Notice_Demand_Order_Id" not in reader.fieldnames:
                        raise ValueError("summary CSV has no Notice_Demand_Order_Id column")
                    rows = list(reader)
                imported_count, account_new_count = upsert_summary_rows(
                    connection,
                    account_id,
                    rows,
                    baseline=(previous_count == 0),
                )
                if previous_count == 0 and imported_count:
                    baseline_accounts.append(account_id)
                notice_count += imported_count
                new_notice_count += account_new_count
                account_count += 1
            except (OSError, csv.Error, UnicodeError, ValueError) as error:
                errors.append(f"{account_id}: {error}")
            try:
                document_count += index_account_files(
                    connection, account_id, account_root
                )
            except OSError as error:
                errors.append(f"{account_id} files: {error}")

        if errors:
            status = "incomplete"
            message = "Some local exports could not be read. This sync cannot confirm that no new IDs exist."
        elif not account_roots:
            status = "no_sources"
            message = "No account summary CSVs found under downloads/<account>/. This was not a portal check."
        elif baseline_accounts:
            status = "baseline"
            names = ", ".join(baseline_accounts)
            message = f"Registered existing cases as a baseline for {names}; they were not counted as new."
        elif new_notice_count == 0:
            status = "no_new_ids"
            message = "No new Notice/Demand Order IDs found in local exports. This was not a portal check."
        else:
            status = "new_ids"
            message = f"Found {new_notice_count} new Notice/Demand Order ID(s) in local exports."

        finished_at = utc_now()
        connection.execute(
            """INSERT INTO runs(
                started_at, finished_at, status, accounts_seen, notices_seen,
                new_notice_count, documents_seen, message
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                started_at,
                finished_at,
                status,
                account_count,
                notice_count,
                new_notice_count,
                document_count,
                message,
            ),
        )

    return {
        "status": status,
        "accounts_seen": account_count,
        "notices_seen": notice_count,
        "new_notice_count": new_notice_count,
        "documents_seen": document_count,
        "message": message,
        "errors": errors,
    }


def read_dashboard_state(
    query: str = "",
    account_id: str = "",
    case_type: str = "",
    database_path: Path = DATABASE_PATH,
    max_notices: int | None = 500,
    sort_by_issue_date: bool = False,
) -> dict[str, Any]:
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        accounts = [dict(row) for row in connection.execute(
            """SELECT a.account_id, a.display_name,
                      (SELECT COUNT(*) FROM notices n
                       WHERE n.account_id = a.account_id) AS notice_count,
                      (SELECT COUNT(*) FROM documents d
                       WHERE d.account_id = a.account_id
                         AND lower(d.filename) LIKE '%.pdf') AS document_count
               FROM accounts a ORDER BY a.display_name"""
        )]
        account_ids = {account["account_id"] for account in accounts}
        try:
            with ACCOUNT_CONFIG_PATH.open("r", encoding="utf-8") as source:
                payload = json.load(source)
            configured_accounts = payload.get("accounts", [])
        except (OSError, json.JSONDecodeError, AttributeError):
            configured_accounts = []
        for configured in configured_accounts:
            username = str(configured.get("username") or "").strip()
            configured_id = re.sub(r"[^A-Za-z0-9_.-]", "_", username).strip("._")
            if configured_id and configured_id not in account_ids:
                accounts.append({
                    "account_id": configured_id,
                    "display_name": configured_id,
                    "notice_count": 0,
                    "document_count": 0,
                })
                account_ids.add(configured_id)
        account_case_types = [dict(row) for row in connection.execute(
            """SELECT n.account_id, n.case_type,
                      COUNT(DISTINCT n.notice_id) AS notice_count,
                      COUNT(DISTINCT CASE WHEN lower(d.filename) LIKE '%.pdf'
                                          THEN d.document_id END) AS pdf_count
               FROM notices n
               LEFT JOIN documents d
                 ON d.account_id = n.account_id
                AND d.notice_id = n.notice_id
                AND d.case_type = n.case_type
               GROUP BY n.account_id, n.case_type
               ORDER BY n.account_id, n.case_type"""
        )]
        filters = []
        parameters: list[Any] = []
        if account_id:
            filters.append("n.account_id = ?")
            parameters.append(account_id)
        if case_type == "__UNCATEGORIZED__":
            filters.append("n.case_type = ''")
        elif case_type:
            filters.append("n.case_type = ?")
            parameters.append(case_type)
        if query:
            filters.append("(n.notice_id LIKE ? OR n.case_type LIKE ? OR n.case_status LIKE ?)")
            pattern = f"%{query}%"
            parameters.extend((pattern, pattern, pattern))
        where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""
        notices = [dict(row) for row in connection.execute(
            f"""SELECT n.account_id, n.notice_id, n.case_type, n.description,
                       n.issue_date, n.due_date, n.case_status
                FROM notices n
                {where_clause}
                GROUP BY n.account_id, n.notice_id, n.case_type
                ORDER BY n.last_seen_at DESC, n.notice_id DESC
                """,
            parameters,
        )]
        if sort_by_issue_date:
            def issue_date_sort_key(notice: dict[str, Any]) -> tuple[Any, ...]:
                issue_date = str(notice.get("issue_date") or "").strip()
                parsed_date = None
                for date_format in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
                    try:
                        parsed_date = datetime.strptime(issue_date, date_format).date()
                        break
                    except ValueError:
                        continue
                return (
                    parsed_date is not None,
                    parsed_date or date.min,
                    str(notice.get("notice_id") or "").casefold(),
                    str(notice.get("case_type") or "").casefold(),
                    str(notice.get("account_id") or "").casefold(),
                )

            notices.sort(key=issue_date_sort_key, reverse=True)
        if max_notices is not None:
            notices = notices[:max_notices]
        document_counts = {
            (row["account_id"], row["notice_id"], row["case_type"]): row["pdf_count"]
            for row in connection.execute(
                """SELECT account_id, notice_id, case_type, COUNT(*) AS pdf_count
                   FROM documents WHERE lower(filename) LIKE '%.pdf'
                   GROUP BY account_id, notice_id, case_type"""
            )
        }
        manual_review_entries = read_manual_review_entries()
        manual_review_notice_ids = {
            entry["notice_id"].strip() for entry in manual_review_entries if entry.get("notice_id", "").strip()
        }
        manual_review_identities = {
            (entry["notice_id"].strip(), normalize_case_type(entry.get("case_type", "").strip()))
            for entry in manual_review_entries if entry.get("notice_id", "").strip()
        }
        for notice in notices:
            case_key = (
                notice["account_id"],
                notice["notice_id"],
                normalize_case_type(notice["case_type"]),
            )
            notice["pdf_count"] = document_counts.get(case_key, 0)
            notice["manual_review"] = (
                notice["notice_id"].strip() in manual_review_notice_ids
                or (
                    notice["notice_id"].strip(),
                    normalize_case_type(notice["case_type"]),
                ) in manual_review_identities
            )
        last_run_row = connection.execute(
            "SELECT * FROM runs ORDER BY run_id DESC LIMIT 1"
        ).fetchone()
        portal_job_row = connection.execute(
            "SELECT * FROM portal_jobs ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        totals = connection.execute(
            """SELECT COUNT(*) AS notices, COUNT(*) AS case_records
               FROM (SELECT DISTINCT account_id, notice_id, case_type FROM notices)"""
        ).fetchone()
        pdfs = connection.execute(
            "SELECT COUNT(*) AS documents FROM documents WHERE lower(filename) LIKE '%.pdf'"
        ).fetchone()
        new_ids_last_24h = connection.execute(
            """SELECT COUNT(*) FROM (
                   SELECT DISTINCT account_id, notice_id, case_type
                   FROM notices WHERE first_seen_at >= ?
               )""",
            ((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat(timespec="seconds"),),
        ).fetchone()[0]
        last_run = dict(last_run_row) if last_run_row else None
        return {
            "accounts": accounts,
            "account_case_types": account_case_types,
            "notices": notices,
            "last_run": last_run,
            "portal_job": dict(portal_job_row) if portal_job_row else None,
            "totals": {
                "accounts": len(accounts),
                "notices": totals["notices"],
                "case_records": totals["case_records"],
                "pdfs": pdfs["documents"],
                "new_ids_last_24h": new_ids_last_24h,
            },
            "mode": "local_exports_only",
        }


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    if not DASHBOARD_PATH.exists():
        raise HTTPException(status_code=500, detail="dashboard.html is missing")
    return HTMLResponse(DASHBOARD_PATH.read_text(encoding="utf-8"))


@app.get("/api/state")
def api_state(q: str = "", account: str = "", case_type: str = "") -> dict[str, Any]:
    return read_dashboard_state(
        q.strip(),
        account.strip(),
        case_type.strip(),
        sort_by_issue_date=True,
    )


@app.post("/api/accounts")
def api_add_account(payload: AccountCredentialsPayload) -> dict[str, str]:
    username = payload.username.strip()
    account_id = re.sub(r"[^A-Za-z0-9_.-]", "_", username).strip("._")
    if not username or not account_id:
        raise HTTPException(status_code=422, detail="Enter a valid GST username.")

    config_path = ACCOUNT_CONFIG_PATH
    try:
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    except (OSError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=500, detail="Could not read account configuration.") from error
    if not isinstance(config, dict) or not isinstance(config.get("accounts", []), list):
        raise HTTPException(status_code=500, detail="Account configuration has an invalid format.")

    accounts = config.get("accounts", [])
    for configured in accounts:
        configured_username = str(configured.get("username") or "").strip() if isinstance(configured, dict) else ""
        configured_id = re.sub(r"[^A-Za-z0-9_.-]", "_", configured_username).strip("._")
        if configured_id == account_id:
            raise HTTPException(status_code=409, detail="That GST username is already configured.")

    config["accounts"] = [*accounts, {"username": username, "password": payload.password}]
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=config_path.parent,
        suffix=".tmp",
        delete=False,
    ) as temporary:
        json.dump(config, temporary, indent=2)
        temporary.write("\n")
        temporary_path = Path(temporary.name)
    os.replace(temporary_path, config_path)
    return {"status": "created", "account_id": account_id}


@app.get("/api/archive")
def api_archive(account: str = "", case_type: str = "") -> dict[str, Any]:
    return read_dashboard_state(
        account_id=account.strip(),
        case_type=case_type.strip(),
        database_path=DATABASE_PATH,
        max_notices=None,
    )


@app.get("/api/manual-review")
def api_manual_review() -> dict[str, Any]:
    return {"entries": read_manual_review_entries()}


@app.post("/api/manual-review/clear")
def api_clear_manual_review(payload: ManualReviewPayload) -> dict[str, Any]:
    entries = read_manual_review_entries()
    if not payload.notice_id.strip():
        write_manual_review_entries([])
        return {"status": "cleared", "cleared": len(entries), "entries": []}
    filtered = [
        entry for entry in entries
        if not (
            entry["notice_id"].strip() == payload.notice_id.strip()
            and (
                not payload.case_type.strip()
                or entry.get("case_type", "").strip() == payload.case_type.strip()
            )
        )
    ]
    write_manual_review_entries(filtered)
    return {"status": "cleared", "cleared": len(entries) - len(filtered), "entries": filtered}


@app.get("/api/submissions")
def api_list_submissions(account: str = "") -> dict[str, Any]:
    return {"submissions": list_submissions(account.strip())}


@app.post("/api/submissions")
def api_save_submission(payload: SubmissionPayload) -> dict[str, Any]:
    account_ids = {
        account["account_id"] for account in read_dashboard_state()["accounts"]
    }
    if payload.account_id.strip() not in account_ids:
        raise HTTPException(status_code=422, detail="Choose a configured GST account.")
    if payload.filed_at.strip():
        try:
            date.fromisoformat(payload.filed_at.strip())
        except ValueError as error:
            raise HTTPException(
                status_code=422,
                detail="Filing date must use YYYY-MM-DD format.",
            ) from error
    submission = save_submission(payload)
    return {"status": "saved", "submission": submission}


@app.post("/api/sync")
def api_sync() -> dict[str, Any]:
    initialize_database()
    with connect_database() as connection:
        active_job = connection.execute(
            """SELECT 1 FROM portal_jobs WHERE status IN (
                   'queued', 'waiting_login', 'navigating', 'scanning',
                   'processing', 'comparing'
               ) LIMIT 1"""
        ).fetchone()
    if active_job:
        raise HTTPException(
            status_code=409,
            detail="Local file sync is unavailable while a portal check is running.",
        )
    return sync_local_exports()


@app.post("/api/reset-all")
def api_reset_all() -> dict[str, Any]:
    initialize_database()
    connection = connect_database()
    try:
        active_job = connection.execute(
            """SELECT 1 FROM portal_jobs WHERE status IN (
                   'queued', 'waiting_login', 'navigating', 'scanning',
                   'processing', 'comparing'
               ) LIMIT 1"""
        ).fetchone()
    finally:
        connection.close()
    if active_job:
        raise HTTPException(
            status_code=409,
            detail="Reset is unavailable while a portal check is running.",
        )
    return reset_all_generated_data()


@app.post("/api/archive/delete-category")
def api_delete_archive_category(payload: ArchiveDeletePayload) -> dict[str, Any]:
    if payload.notice_id is not None:
        raise HTTPException(
            status_code=422,
            detail="Category deletion cannot include a notice ID.",
        )
    return delete_archive_scope(payload.account_id, payload.case_type)


@app.post("/api/archive/delete-case")
def api_delete_archive_case(payload: ArchiveDeletePayload) -> dict[str, Any]:
    if payload.notice_id is None:
        raise HTTPException(
            status_code=422,
            detail="Case deletion requires a notice ID.",
        )
    return delete_archive_scope(
        payload.account_id,
        payload.case_type,
        payload.notice_id,
    )


@app.post("/api/portal-check")
def api_start_portal_check(account: str) -> dict[str, str]:
    from gst_portal_worker import start_portal_job

    return start_portal_job(account.strip())


@app.post("/api/portal-retry")
def api_start_portal_retry(payload: PortalRetryPayload) -> dict[str, str]:
    from gst_portal_worker import start_portal_job

    return start_portal_job(
        payload.account_id.strip(),
        target_notice_id=payload.notice_id.strip(),
        target_case_type=payload.case_type.strip(),
    )


@app.post("/api/portal-extract-case")
def api_extract_single_case(payload: SingleCaseExtractPayload) -> dict[str, Any]:
    import main as scraper
    from gst_portal_worker import start_portal_job

    account_id = payload.account_id.strip()
    notice_id = payload.notice_id.strip()
    requested_type = payload.case_type.strip()
    if not notice_id:
        raise HTTPException(status_code=422, detail="Enter a Notice / Demand Order ID.")

    account = next(
        (
            configured
            for configured in scraper.resolve_accounts()
            if scraper.sanitize_account_name(configured.get("username") or "")
            == account_id
        ),
        None,
    )
    if account is None:
        raise HTTPException(status_code=404, detail="Select a configured GST account first.")

    scraper.set_active_account(account)
    saved_rows = []
    if os.path.isfile(scraper.OUTPUT_CSV):
        try:
            with open(scraper.OUTPUT_CSV, newline="", encoding="utf-8-sig") as source:
                saved_rows = [
                    row for row in csv.DictReader(source)
                    if row.get("Notice_Demand_Order_Id", "").strip() == notice_id
                    and (
                        not requested_type
                        or row.get("Type", "").strip() == requested_type
                    )
                ]
        except (OSError, csv.Error, UnicodeError) as error:
            raise HTTPException(
                status_code=500,
                detail="Could not read the account’s saved extraction summary.",
            ) from error

    matching_types = sorted({row.get("Type", "").strip() for row in saved_rows})
    if not requested_type and len(matching_types) > 1:
        return {
            "status": "choose_category",
            "notice_id": notice_id,
            "case_types": matching_types,
        }
    case_type = requested_type or (matching_types[0] if matching_types else "")

    for row in saved_rows:
        if scraper.has_complete_saved_case_artifacts(row):
            return {
                "status": "available",
                "notice_id": notice_id,
                "case_type": row.get("Type", "").strip(),
                "pdf_count": len([
                    path for path in row.get("PDF_Files", "").split("|") if path.strip()
                ]),
                "tab_csv_count": len([
                    path for path in row.get("Tab_CSV_Files", "").split("|") if path.strip()
                ]),
            }

    job = start_portal_job(
        account_id,
        target_notice_id=notice_id,
        target_case_type=case_type,
    )
    return {**job, "notice_id": notice_id, "case_type": case_type}


@app.get("/api/portal-jobs/{job_id}")
def api_portal_job(job_id: str) -> dict[str, Any]:
    with connect_database() as connection:
        row = connection.execute(
            "SELECT * FROM portal_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Portal job not found")
    return dict(row)


def create_pdf_archive(
    account_id: str,
    notice_id: str,
    case_type: str,
    downloads_dir: Path = DOWNLOADS_DIR,
    database_path: Path = DATABASE_PATH,
    archive_dir: Path | None = None,
) -> tuple[Path, str]:
    initialize_database(database_path)
    with connect_database(database_path) as connection:
        rows = connection.execute(
            """SELECT file_path FROM documents
               WHERE account_id = ? AND notice_id = ? AND case_type = ?
                 AND lower(filename) LIKE '%.pdf'
               ORDER BY document_type, filename""",
            (account_id, notice_id, normalize_case_type(case_type)),
        ).fetchall()

    downloads_root = downloads_dir.resolve()
    case_files: list[tuple[Path, str]] = []
    for row in rows:
        file_path = (BASE_DIR / row["file_path"]).resolve()
        if not file_path.is_relative_to(downloads_root) or not file_path.is_file():
            continue
        case_folder = find_case_folder(file_path, downloads_root / account_id)
        if case_folder is None:
            continue
        case_files.append((file_path, file_path.relative_to(case_folder).as_posix()))

    if not case_files:
        raise FileNotFoundError("No indexed PDF files found for this case.")

    archive_dir = archive_dir or APP_DATA_DIR / "archives"
    archive_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(
        r"[^A-Za-z0-9_.-]+", "_", f"{account_id}_{notice_id}_{case_type}_PDFs"
    ).strip("._")
    descriptor, archive_path = tempfile.mkstemp(
        prefix=f"{safe_name}_", suffix=".zip", dir=archive_dir
    )
    os.close(descriptor)
    try:
        with zipfile.ZipFile(
            archive_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for file_path, archive_name in case_files:
                archive.write(file_path, arcname=archive_name)
    except Exception:
        os.remove(archive_path)
        raise
    return Path(archive_path), f"{safe_name}.zip"


@app.get("/api/download-pdf-folder")
def api_download_pdf_folder(
    account: str,
    notice: str,
    case_type: str,
) -> FileResponse:
    try:
        archive_path, archive_name = create_pdf_archive(
            account,
            notice,
            case_type,
        )
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=archive_name,
        background=BackgroundTask(os.remove, archive_path),
    )


@app.get("/api/download-pdf")
def api_download_pdf(
    document_id: int,
    account: str,
    notice: str,
    case_type: str,
) -> FileResponse:
    initialize_database(DATABASE_PATH)
    with connect_database(DATABASE_PATH) as connection:
        row = connection.execute(
            """SELECT file_path, filename FROM documents
               WHERE document_id = ? AND account_id = ? AND notice_id = ?
                 AND case_type = ? AND lower(filename) LIKE '%.pdf'""",
            (document_id, account, notice, normalize_case_type(case_type)),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Indexed PDF not found.")
    file_path = (BASE_DIR / row["file_path"]).resolve()
    if not file_path.is_relative_to(DOWNLOADS_DIR.resolve()) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Indexed PDF file is unavailable.")
    return FileResponse(
        file_path,
        media_type="application/pdf",
        filename=row["filename"],
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8765, reload=False)
