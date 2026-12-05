"""Local dashboard for indexing GST Extractor exports and documents."""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape as xml_escape

import hashlib
import time
from fastapi import FastAPI, HTTPException, File, UploadFile, Form
from fastapi.responses import FileResponse, HTMLResponse, Response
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
    case_id TEXT NOT NULL DEFAULT '',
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
    est_seconds_left INTEGER NOT NULL DEFAULT 0,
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
CREATE TABLE IF NOT EXISTS annual_returns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    financial_year TEXT NOT NULL,
    return_type TEXT NOT NULL DEFAULT 'GSTR-9',
    status TEXT NOT NULL,
    due_date TEXT NOT NULL DEFAULT '',
    pdf_path TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    checked_at TEXT NOT NULL,
    UNIQUE (account_id, financial_year, return_type)
);
CREATE INDEX IF NOT EXISTS idx_notices_account_type
    ON notices(account_id, case_type);
CREATE INDEX IF NOT EXISTS idx_documents_account_notice
    ON documents(account_id, notice_id);
CREATE INDEX IF NOT EXISTS idx_submissions_account_status
    ON submissions(account_id, status);
CREATE INDEX IF NOT EXISTS idx_annual_returns_acc_fy
    ON annual_returns(account_id, financial_year);
CREATE TABLE IF NOT EXISTS case_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    notice_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT NOT NULL DEFAULT '',
    new_value TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_case_events_acc_nid
    ON case_events(account_id, notice_id);
CREATE TABLE IF NOT EXISTS annual_return_attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    financial_year TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'General',
    description TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL,
    storage_filename TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    mime_type TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    is_locked INTEGER NOT NULL DEFAULT 0,
    uploaded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ar_attachments_acc_fy
    ON annual_return_attachments(account_id, financial_year);
CREATE TABLE IF NOT EXISTS annual_return_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id TEXT NOT NULL,
    financial_year TEXT NOT NULL,
    notes_text TEXT NOT NULL DEFAULT '',
    is_locked INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    UNIQUE(account_id, financial_year)
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect_database(path: Path | None = None) -> sqlite3.Connection:
    target_path = DATABASE_PATH if path is None else path
    target_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(target_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(path: Path | None = None) -> None:
    target_path = DATABASE_PATH if path is None else path
    with connect_database(target_path) as connection:
        connection.executescript(SCHEMA)
        job_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(portal_jobs)")
        }
        if "retry_cases" not in job_columns:
            connection.execute(
                "ALTER TABLE portal_jobs ADD COLUMN retry_cases INTEGER NOT NULL DEFAULT 0"
            )
        if "est_seconds_left" not in job_columns:
            connection.execute(
                "ALTER TABLE portal_jobs ADD COLUMN est_seconds_left INTEGER NOT NULL DEFAULT 0"
            )
        ar_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(annual_return_attachments)")
        }
        if "is_locked" not in ar_columns:
            connection.execute(
                "ALTER TABLE annual_return_attachments ADD COLUMN is_locked INTEGER NOT NULL DEFAULT 0"
            )
        if "description" not in ar_columns:
            connection.execute(
                "ALTER TABLE annual_return_attachments ADD COLUMN description TEXT NOT NULL DEFAULT ''"
            )
        notice_columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(notices)")
        }
        if "case_id" not in notice_columns:
            connection.execute(
                "ALTER TABLE notices ADD COLUMN case_id TEXT NOT NULL DEFAULT ''"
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


class AccountUpdatePayload(BaseModel):
    password: str = Field(min_length=1, max_length=512)



class AnnualReturnNotesPayload(BaseModel):
    notes: str = Field(default="", max_length=5000)
    is_locked: bool = Field(default=False)


class PortalCaptchaSolvePayload(BaseModel):
    solution: str = Field(..., min_length=1, max_length=10)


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


class DeleteAccountDataPayload(BaseModel):
    account_id: str = Field(min_length=1, max_length=120)
    delete_files: bool = True
    delete_db: bool = True
    delete_credentials: bool = False
    delete_browser_session: bool = False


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


def _safe_remove_target(target: Path) -> bool:
    """Robust removal of files or directory trees on Windows, handling locks gracefully."""
    import stat
    import time

    def _on_rm_error(func, path, exc_info):
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except Exception:
            pass

    if target.is_dir():
        for attempt in range(4):
            try:
                shutil.rmtree(target, onerror=_on_rm_error)
                return True
            except (PermissionError, OSError):
                if attempt < 3:
                    time.sleep(0.15)
                else:
                    for item in sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=True):
                        try:
                            if item.is_file() or item.is_symlink():
                                os.chmod(item, stat.S_IWRITE)
                                item.unlink(missing_ok=True)
                            elif item.is_dir():
                                item.rmdir()
                        except Exception:
                            pass
                    try:
                        target.rmdir()
                        return True
                    except Exception:
                        return False
    elif target.exists():
        for attempt in range(4):
            try:
                os.chmod(target, stat.S_IWRITE)
                target.unlink(missing_ok=True)
                return True
            except (PermissionError, OSError):
                if attempt < 3:
                    time.sleep(0.15)
                else:
                    return False
    return False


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
        if target is None or not target.exists():
            continue
        _safe_remove_target(target)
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
        _safe_remove_target(target_root)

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


def delete_account_data(
    account_id: str,
    delete_files: bool = True,
    delete_db: bool = True,
    delete_credentials: bool = False,
    delete_browser_session: bool = False,
    *,
    database_path: Path | None = None,
    downloads_dir: Path | None = None,
    base_dir: Path | None = None,
) -> dict[str, Any]:
    """Delete files and/or database records for a single account or all accounts."""
    import main as scraper

    database_path = Path(database_path or DATABASE_PATH)
    downloads_dir = Path(downloads_dir or DOWNLOADS_DIR).resolve()
    base_dir = Path(base_dir or BASE_DIR).resolve()
    account_id = account_id.strip()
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
                detail="Deletion is unavailable while a portal check is running.",
            )

    deleted_paths: list[str] = []
    removed_records = 0

    if account_id == "__ALL__":
        if delete_db:
            with connect_database(database_path) as connection:
                for table in (
                    "documents", "notices", "submissions", "accounts", "runs", "portal_jobs"
                ):
                    res = connection.execute(f"DELETE FROM {table}")
                    removed_records += res.rowcount
                connection.execute(
                    "DELETE FROM sqlite_sequence WHERE name IN ('documents', 'runs', 'submissions')"
                )
                connection.commit()

        if delete_files:
            target_paths = [
                APP_DATA_DIR / "archives",
                downloads_dir,
                base_dir / "needs_manual_review.txt",
            ]
            for pattern in ("gst_notices_orders*.csv", "gst_notices_orders_dates*.csv"):
                for path in base_dir.glob(pattern):
                    if path.is_file():
                        target_paths.append(path)
            for target in target_paths:
                if target is not None and target.exists():
                    _safe_remove_target(target)
                    deleted_paths.append(
                        str(target.relative_to(base_dir)) if target.is_relative_to(base_dir) else str(target)
                    )
            downloads_dir.mkdir(parents=True, exist_ok=True)

        if delete_credentials:
            config_path = ACCOUNT_CONFIG_PATH
            if config_path.exists():
                try:
                    config = json.loads(config_path.read_text(encoding="utf-8"))
                    config["accounts"] = []
                    _save_account_config(config_path, config)
                except Exception:
                    pass

        if delete_browser_session:
            for p in base_dir.glob(".chrome_profile*"):
                if p.exists():
                    _safe_remove_target(p)
                    deleted_paths.append(str(p.relative_to(base_dir)))

        initialize_database(database_path)
        return {
            "status": "deleted",
            "account_id": "__ALL__",
            "message": "All accounts and local data reset successfully.",
            "deleted_paths": deleted_paths,
            "removed_records": removed_records,
        }

    # Scope: Single Account
    with connect_database(database_path) as connection:
        account_row = connection.execute(
            "SELECT root_path FROM accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()

        if delete_db:
            for table in ("documents", "submissions", "notices", "accounts", "portal_jobs"):
                res = connection.execute(f"DELETE FROM {table} WHERE account_id = ?", (account_id,))
                removed_records += res.rowcount
            connection.commit()

    if delete_files:
        account_root = (downloads_dir / account_id).resolve()
        if account_row and account_row["root_path"]:
            possible_root = (base_dir / account_row["root_path"]).resolve()
            if possible_root.is_relative_to(downloads_dir):
                account_root = possible_root

        if account_root.exists() and account_root.is_relative_to(downloads_dir):
            _safe_remove_target(account_root)
            deleted_paths.append(
                str(account_root.relative_to(base_dir)) if account_root.is_relative_to(base_dir) else str(account_root)
            )

        export_name = scraper.sanitize_account_name(account_id)
        for f in (
            downloads_dir / f"gst_notices_orders_{export_name}.csv",
            downloads_dir / f"gst_notices_orders_dates_{export_name}.csv",
            base_dir / f"gst_notices_orders_{export_name}.csv",
            base_dir / f"gst_notices_orders_dates_{export_name}.csv",
        ):
            if f.is_file():
                _safe_remove_target(f)
                deleted_paths.append(str(f.relative_to(base_dir)))

    if delete_credentials:
        config_path = ACCOUNT_CONFIG_PATH
        if config_path.exists():
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
                accounts = config.get("accounts", [])
                filtered = []
                for configured in accounts:
                    if isinstance(configured, dict):
                        configured_username = str(configured.get("username") or "").strip()
                        configured_id = re.sub(r"[^A-Za-z0-9_.-]", "_", configured_username).strip("._")
                        if configured_id == account_id:
                            continue
                    filtered.append(configured)
                config["accounts"] = filtered
                _save_account_config(config_path, config)
            except Exception:
                pass

    if delete_browser_session:
        for profile_name in (f".chrome_profile_{account_id}", f".chrome_profile_{account_id.lower()}"):
            p = base_dir / profile_name
            if p.exists():
                _safe_remove_target(p)
                deleted_paths.append(str(p.relative_to(base_dir)))

    return {
        "status": "deleted",
        "account_id": account_id,
        "message": f"Data for account '{account_id}' deleted successfully.",
        "deleted_paths": deleted_paths,
        "removed_records": removed_records,
    }


def upsert_summary_rows(
    connection: sqlite3.Connection,
    account_id: str,
    rows: list[dict[str, str]],
    baseline: bool,
) -> tuple[int, int, list[dict], list[dict]]:
    """Import CSV rows and return (valid row count, IDs first seen, status changes, date changes)."""
    now = utc_now()
    row_count = 0
    new_count = 0
    status_changes: list[dict] = []
    date_changes: list[dict] = []
    for row in rows:
        notice_id = (row.get("Notice_Demand_Order_Id") or "").strip()
        if not notice_id:
            continue
        row_count += 1
        case_type_raw = (row.get("Type") or "").strip()
        existing = connection.execute(
            "SELECT case_status, case_type, description, issue_date, due_date FROM notices"
            " WHERE account_id = ? AND notice_id = ? AND case_type = ? LIMIT 1",
            (account_id, notice_id, case_type_raw),
        ).fetchone()
        known = existing is not None
        if not known and not baseline:
            new_count += 1

        case_type_curr = existing["case_type"] if known and existing["case_type"] else case_type_raw
        desc_curr = existing["description"] if known and existing["description"] else (row.get("Description") or "").strip()
        issue_curr = existing["issue_date"] if known and existing["issue_date"] else (row.get("Date_of_Issuance") or "").strip()

        # 1. Detect status change for existing notices
        new_status = (row.get("Status") or "").strip()
        if known and new_status and existing["case_status"] != new_status:
            status_changes.append({
                "account_id": account_id,
                "notice_id": notice_id,
                "case_type": case_type_curr,
                "description": desc_curr,
                "issue_date": issue_curr,
                "old_status": existing["case_status"],
                "new_status": new_status,
            })
            try:
                connection.execute(
                    """INSERT INTO case_events (account_id, notice_id, event_type, field_name, old_value, new_value, created_at)
                       VALUES (?, ?, 'STATUS_CHANGE', 'case_status', ?, ?, ?)""",
                    (account_id, notice_id, existing["case_status"] or "", new_status, now),
                )
            except Exception:
                pass

        # 2. Detect due date change / extension for existing notices
        new_due = (row.get("Due_Date") or "").strip()
        old_due = (existing["due_date"] or "").strip() if known else ""
        if known and old_due and new_due and old_due != new_due:
            date_changes.append({
                "account_id": account_id,
                "notice_id": notice_id,
                "case_type": case_type_curr,
                "description": desc_curr,
                "issue_date": issue_curr,
                "date_type": "SCN Reply Due Date",
                "old_date": old_due,
                "new_date": new_due,
            })
            try:
                connection.execute(
                    """INSERT INTO case_events (account_id, notice_id, event_type, field_name, old_value, new_value, created_at)
                       VALUES (?, ?, 'DATE_CHANGE', 'due_date', ?, ?, ?)""",
                    (account_id, notice_id, old_due, new_due, now),
                )
            except Exception:
                pass

        # 3. Detect internal orders from case tab_data if available
        folder_clean = f"{re.sub(r'[^A-Za-z0-9_.-]', '_', notice_id)}__{re.sub(r'[^A-Za-z0-9_.-]', '_', case_type_raw)}"
        case_dir = BASE_DIR / "downloads" / account_id / re.sub(r'[^A-Za-z0-9_.-]', '_', case_type_raw) / folder_clean

        orders_csv = case_dir / "tab_data" / "ORDERS.csv"
        if not baseline and orders_csv.is_file():
            try:
                with open(orders_csv, newline="", encoding="utf-8-sig") as ofile:
                    for o_row in csv.DictReader(ofile):
                        order_num = (o_row.get("Order Number") or "").strip()
                        order_date = (o_row.get("Order Date") or "").strip()
                        order_type = (o_row.get("Type") or "Adjudication Order").strip()
                        if known and order_date and existing["case_status"] and "order" not in existing["case_status"].lower():
                            order_match = order_num if order_num else order_date
                            already_logged = connection.execute(
                                """SELECT 1 FROM case_events
                                   WHERE account_id = ? AND notice_id = ? AND event_type = 'ORDER_ISSUED'
                                     AND new_value LIKE ? LIMIT 1""",
                                (account_id, notice_id, f"%{order_match}%"),
                            ).fetchone()
                            if not already_logged:
                                date_changes.append({
                                    "account_id": account_id,
                                    "notice_id": notice_id,
                                    "case_type": case_type_curr,
                                    "description": desc_curr,
                                    "issue_date": issue_curr,
                                    "date_type": f"Final Order ({order_type})",
                                    "old_date": "No prior order",
                                    "new_date": order_date,
                                    "order_number": order_num,
                                })
                                try:
                                    connection.execute(
                                        """INSERT INTO case_events (account_id, notice_id, event_type, field_name, old_value, new_value, created_at)
                                           VALUES (?, ?, 'ORDER_ISSUED', 'order_date', 'No prior order', ?, ?)""",
                                        (account_id, notice_id, f"{order_date} ({order_num})", now),
                                    )
                                except Exception:
                                    pass
            except Exception:
                pass
        case_id = (row.get("Case_ID") or "").strip()
        if not case_id:
            case_type_raw = (row.get("Type") or "").strip()
            folder_clean = f"{re.sub(r'[^A-Za-z0-9_.-]', '_', notice_id)}__{re.sub(r'[^A-Za-z0-9_.-]', '_', case_type_raw)}"
            banner_file = BASE_DIR / "downloads" / account_id / re.sub(r'[^A-Za-z0-9_.-]', '_', case_type_raw) / folder_clean / "banner.json"
            if banner_file.is_file():
                try:
                    b_data = json.loads(banner_file.read_text(encoding="utf-8"))
                    case_id = (b_data.get("Case_ID") or "").strip()
                except Exception:
                    pass
        connection.execute(
            """
            INSERT INTO notices (
                account_id, notice_id, case_type, description, issue_date,
                due_date, case_status, first_seen_at, last_seen_at, case_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id, notice_id, case_type) DO UPDATE SET
                case_type = excluded.case_type,
                description = excluded.description,
                issue_date = excluded.issue_date,
                due_date = excluded.due_date,
                case_status = excluded.case_status,
                case_id = CASE WHEN excluded.case_id != '' THEN excluded.case_id ELSE notices.case_id END,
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
                case_id,
            ),
        )
    return row_count, new_count, status_changes, date_changes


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
    all_status_changes: list[dict] = []
    all_date_changes: list[dict] = []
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
                imported_count, account_new_count, account_status_changes, account_date_changes = upsert_summary_rows(
                    connection,
                    account_id,
                    rows,
                    baseline=(previous_count == 0),
                )
                if previous_count == 0 and imported_count:
                    baseline_accounts.append(account_id)
                notice_count += imported_count
                new_notice_count += account_new_count
                all_status_changes.extend(account_status_changes)
                all_date_changes.extend(account_date_changes)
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
        "status_changes": all_status_changes,
        "date_changes": all_date_changes,
    }


def parse_issue_date_asc(val: str) -> tuple[int, Any]:
    text = (val or "").strip()
    if not text:
        return (1, date.min)
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return (0, datetime.strptime(text, fmt).date())
        except ValueError:
            pass
    return (1, date.min)


def parse_date_str(val: str) -> date | None:
    text = (val or "").strip()
    if not text:
        return None
    if "|" in text:
        text = text.split("|")[0].strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def clean_single_date(val: str) -> str:
    text = (val or "").strip()
    if not text:
        return ""
    if "|" in text:
        parts = [p.strip() for p in text.split("|") if p.strip()]
        for p in parts:
            if parse_date_str(p):
                return p
        return parts[0] if parts else ""
    return text


def build_grouped_cases(notices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for n in notices:
        acc = n.get("account_id", "")
        c_id = (n.get("case_id") or "").strip()
        c_type = n.get("case_type") or "General"
        key = (acc, c_id if c_id else f"__DIRECT__{n.get('notice_id', '')}")
        if key not in groups:
            groups[key] = {
                "account_id": acc,
                "case_id": c_id,
                "is_direct_order": not bool(c_id),
                "case_type": c_type,
                "notices": [],
                "total_pdfs": 0,
            }
        groups[key]["notices"].append(dict(n))
        groups[key]["total_pdfs"] += int(n.get("pdf_count", 0) or 0)

    cases_list = list(groups.values())
    for case in cases_list:
        case["notices"].sort(
            key=lambda item: (parse_issue_date_asc(item.get("issue_date", "")), item.get("notice_id", ""))
        )
        for idx, item in enumerate(case["notices"], start=1):
            item["step_index"] = idx
        dates = [item.get("issue_date") for item in case["notices"] if item.get("issue_date")]
        case["earliest_date"] = dates[0] if dates else ""
        case["latest_date"] = dates[-1] if dates else ""
        case["notice_count"] = len(case["notices"])

    cases_list.sort(
        key=lambda c: (
            not c["is_direct_order"],
            parse_issue_date_asc(c.get("latest_date", ""))[1] if not c["is_direct_order"] else date.min,
            c.get("case_id", ""),
        ),
        reverse=True,
    )
    return cases_list


def read_dashboard_state(
    query: str = "",
    account_id: str = "",
    case_type: str = "",
    database_path: Path = DATABASE_PATH,
    max_notices: int | None = 500,
    sort_by_issue_date: bool = False,
    year: str = "",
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
        if year:
            filters.append("(n.issue_date LIKE ? OR n.issue_date LIKE ? OR n.issue_date LIKE ?)")
            parameters.extend((f"%/{year}", f"{year}-%", f"%-{year}"))
        if query:
            filters.append("(n.notice_id LIKE ? OR n.case_type LIKE ? OR n.case_status LIKE ?)")
            pattern = f"%{query}%"
            parameters.extend((pattern, pattern, pattern))
        where_clause = f"WHERE {' AND '.join(filters)}" if filters else ""
        notices = [dict(row) for row in connection.execute(
            f"""SELECT n.account_id, n.notice_id, n.case_id, n.case_type, n.description,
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
        today = datetime.now().date()
        dates_cache: dict[str, dict[str, dict[str, str]]] = {}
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
            acc = notice["account_id"]
            if acc not in dates_cache:
                d_map: dict[str, dict[str, str]] = {}
                d_file = DOWNLOADS_DIR / acc / f"gst_notices_orders_dates_{acc}.csv"
                if d_file.is_file():
                    try:
                        with d_file.open("r", newline="", encoding="utf-8-sig") as df:
                            for r in csv.DictReader(df):
                                nid = (r.get("Notice_Demand_Order_Id") or "").strip()
                                if nid:
                                    d_map[nid] = r
                    except Exception:
                        pass
                dates_cache[acc] = d_map

            d_row = dates_cache[acc].get(notice["notice_id"], {})
            reply_due = clean_single_date(
                d_row.get("NOTICES_Due_Date_to_Reply_PH")
                or d_row.get("NOTICES_Due_Date_to_Reply")
                or d_row.get("NOTICES_Due_Date_To_Respond")
                or notice.get("due_date")
                or ""
            )
            if reply_due and reply_due != "As Applicable*":
                dt_due = parse_date_str(reply_due)
                if dt_due:
                    diff_r = (dt_due - today).days
                    notice["reply_due_date"] = reply_due
                    notice["reply_days_left"] = diff_r
                    if diff_r < 0:
                        notice["reply_badge"] = {"text": f"Overdue ({abs(diff_r)}d)", "class": "danger"}
                    elif diff_r <= 3:
                        notice["reply_badge"] = {"text": f"Urgent: {diff_r}d left", "class": "danger"}
                    elif diff_r <= 7:
                        notice["reply_badge"] = {"text": f"Due in {diff_r}d", "class": "warning"}
                    else:
                        notice["reply_badge"] = {"text": f"{diff_r}d left", "class": "info"}

            order_date = clean_single_date(
                d_row.get("ORDERS_Order_Date")
                or d_row.get("ORDERS_Date_of_Order")
                or ""
            )
            if not order_date and ("order" in (notice.get("case_status") or "").lower() or "DRC-07" in (notice.get("description") or "").upper()):
                order_date = clean_single_date(notice.get("issue_date") or "")
            if order_date:
                dt_ord = parse_date_str(order_date)
                if dt_ord:
                    limit_dt = dt_ord + timedelta(days=90)
                    diff_a = (limit_dt - today).days
                    notice["appeal_limitation_date"] = limit_dt.strftime("%d/%m/%Y")
                    notice["appeal_days_left"] = diff_a
                    if diff_a < 0:
                        notice["appeal_badge"] = {"text": f"Appeal limit expired ({abs(diff_a)}d ago)", "class": "danger"}
                    elif diff_a <= 30:
                        notice["appeal_badge"] = {"text": f"Appeal: {diff_a}d left!", "class": "danger"}
                    elif diff_a <= 60:
                        notice["appeal_badge"] = {"text": f"Appeal: {diff_a}d left", "class": "warning"}
                    else:
                        notice["appeal_badge"] = {"text": f"Appeal: {diff_a}d left", "class": "info"}
        years_set = set()
        for y_row in connection.execute(
            "SELECT DISTINCT issue_date FROM notices WHERE issue_date IS NOT NULL AND issue_date != ''"
        ):
            d_val = str(y_row[0] or "").strip()
            if "/" in d_val:
                y_str = d_val.split("/")[-1].strip()
                if len(y_str) == 4 and y_str.isdigit():
                    years_set.add(y_str)
            elif "-" in d_val:
                parts = d_val.split("-")
                if len(parts[0]) == 4 and parts[0].isdigit():
                    years_set.add(parts[0])
                elif len(parts[-1]) == 4 and parts[-1].isdigit():
                    years_set.add(parts[-1])
        available_years = sorted(list(years_set), reverse=True)

        cases = build_grouped_cases(notices)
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
        urgent_replies_count = sum(
            1 for n in notices
            if n.get("reply_days_left") is not None and 0 <= n["reply_days_left"] <= 7
        )
        active_appeals_count = sum(
            1 for n in notices
            if n.get("appeal_days_left") is not None and 0 <= n["appeal_days_left"] <= 90
        )
        last_run = dict(last_run_row) if last_run_row else None
        return {
            "accounts": accounts,
            "account_case_types": account_case_types,
            "notices": notices,
            "cases": cases,
            "available_years": available_years,
            "last_run": last_run,
            "portal_job": dict(portal_job_row) if portal_job_row else None,
            "totals": {
                "accounts": len(accounts),
                "notices": totals["notices"],
                "case_records": totals["case_records"],
                "pdfs": pdfs["documents"],
                "cases": len(cases),
                "new_ids_last_24h": new_ids_last_24h,
                "urgent_replies_count": urgent_replies_count,
                "active_appeals_count": active_appeals_count,
            },
            "mode": "local_exports_only",
        }


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    if not DASHBOARD_PATH.exists():
        raise HTTPException(status_code=500, detail="dashboard.html is missing")
    return HTMLResponse(DASHBOARD_PATH.read_text(encoding="utf-8"))


@app.get("/api/state")
def api_state(q: str = "", account: str = "", case_type: str = "", year: str = "") -> dict[str, Any]:
    return read_dashboard_state(
        q.strip(),
        account.strip(),
        case_type.strip(),
        sort_by_issue_date=True,
        year=year.strip(),
    )


def _normalize_account_id(username: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(username or "").strip()).strip("._")


def _load_account_config(config_path: Path) -> dict[str, Any]:
    try:
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    except (OSError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=500, detail="Could not read account configuration.") from error
    if not isinstance(config, dict) or not isinstance(config.get("accounts", []), list):
        raise HTTPException(status_code=500, detail="Account configuration has an invalid format.")
    if "accounts" not in config:
        config["accounts"] = []
    return config


def _save_account_config(config_path: Path, config: dict[str, Any]) -> None:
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


def _xml_local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _col_letters_to_index(cell_ref: str) -> int | None:
    match = re.match(r"^\s*([A-Za-z]+)", str(cell_ref or ""))
    if not match:
        return None
    idx = 0
    for ch in match.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _build_accounts_xlsx_template() -> bytes:
    """Build a minimal, Excel-compatible blank .xlsx template with Text-formatted columns."""
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        "<sheets>"
        '<sheet name="GST Accounts" sheetId="1" r:id="rId1"/>'
        "</sheets>"
        "</workbook>"
    )
    workbook_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        "</Relationships>"
    )
    # Style 0: default, Style 1: bold header, Style 2: Text (@) numFmtId=49 to preserve numeric passwords/leading zeros
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="2">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        "</fills>"
        '<borders count="1">'
        "<border><left/><right/><top/><bottom/><diagonal/></border>"
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="49" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyNumberFormat="1"/>'
        '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        "</cellXfs>"
        "</styleSheet>"
    )
    sheet1_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<cols>"
        '<col min="1" max="1" width="28" customWidth="1" style="2"/>'
        '<col min="2" max="2" width="28" customWidth="1" style="2"/>'
        "</cols>"
        "<sheetData>"
        '<row r="1">'
        f'<c r="A1" t="inlineStr" s="1"><is><t>{xml_escape("username")}</t></is></c>'
        f'<c r="B1" t="inlineStr" s="1"><is><t>{xml_escape("password")}</t></is></c>'
        "</row>"
        "</sheetData>"
        "</worksheet>"
    )

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)
        zf.writestr("xl/styles.xml", styles_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1_xml)
    return buffer.getvalue()


def _parse_xlsx_sheets(raw_bytes: bytes) -> list[list[list[str]]]:
    if raw_bytes.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError(
            "Password-protected Excel files and legacy binary .xls files are not supported. "
            "Please save the workbook as an unencrypted .xlsx or .csv file."
        )
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as error:
        raise ValueError("Invalid .xlsx file. Please upload a valid Excel (.xlsx) or CSV (.csv) file.") from error

    with archive:
        names = set(archive.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            try:
                ss_root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
                for si in ss_root:
                    if _xml_local_tag(si.tag) == "si":
                        shared_strings.append(
                            "".join(el.text or "" for el in si.iter() if _xml_local_tag(el.tag) == "t")
                        )
            except ET.ParseError as error:
                raise ValueError("Could not parse Excel shared strings XML.") from error

        rels_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            try:
                rels_root = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
                for rel in rels_root:
                    if _xml_local_tag(rel.tag) == "Relationship":
                        rid = rel.attrib.get("Id", "")
                        target = rel.attrib.get("Target", "")
                        if rid and target:
                            norm = target.lstrip("/")
                            if not norm.startswith("xl/"):
                                norm = f"xl/{norm}"
                            rels_map[rid] = norm
            except ET.ParseError:
                pass

        sheet_paths: list[str] = []
        if "xl/workbook.xml" in names and rels_map:
            try:
                wb_root = ET.fromstring(archive.read("xl/workbook.xml"))
                for elem in wb_root.iter():
                    if _xml_local_tag(elem.tag) == "sheet":
                        rid = ""
                        for attr_key, attr_val in elem.attrib.items():
                            if attr_key == "id" or attr_key.endswith("}id"):
                                rid = attr_val
                                break
                        target = rels_map.get(rid, "")
                        if target and target in names and target not in sheet_paths:
                            sheet_paths.append(target)
            except ET.ParseError:
                pass

        if not sheet_paths:
            sheet_paths = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))

        if not sheet_paths:
            raise ValueError("No worksheets found inside the uploaded .xlsx file.")

        sheets_data: list[list[list[str]]] = []
        for sheet_path in sheet_paths:
            try:
                ws_root = ET.fromstring(archive.read(sheet_path))
            except ET.ParseError as error:
                raise ValueError(f"Could not read worksheet XML ({sheet_path}).") from error

            rows_out: list[list[str]] = []
            for elem in ws_root.iter():
                if _xml_local_tag(elem.tag) != "row":
                    continue
                row_cells: dict[int, str] = {}
                next_idx = 0
                for cell in elem:
                    if _xml_local_tag(cell.tag) != "c":
                        continue
                    col_idx = _col_letters_to_index(cell.attrib.get("r", ""))
                    if col_idx is None:
                        col_idx = next_idx
                    next_idx = col_idx + 1

                    ctype = cell.attrib.get("t", "")
                    val_text = ""
                    if ctype == "inlineStr":
                        for child in cell:
                            if _xml_local_tag(child.tag) == "is":
                                val_text = "".join(
                                    t.text or "" for t in child.iter() if _xml_local_tag(t.tag) == "t"
                                )
                                break
                    else:
                        raw_v = ""
                        for child in cell:
                            if _xml_local_tag(child.tag) == "v":
                                raw_v = child.text or ""
                                break
                        if ctype == "s":
                            try:
                                val_text = shared_strings[int(raw_v)]
                            except (ValueError, IndexError):
                                val_text = ""
                        elif ctype == "b":
                            val_text = "TRUE" if raw_v == "1" else "FALSE"
                        else:
                            val_text = raw_v
                    row_cells[col_idx] = val_text

                if row_cells:
                    max_col = max(row_cells.keys())
                    rows_out.append([row_cells.get(i, "") for i in range(max_col + 1)])
                else:
                    rows_out.append([])
            sheets_data.append(rows_out)
        return sheets_data


def _parse_csv_rows(raw_bytes: bytes) -> list[list[str]]:
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Could not decode CSV file. Save it using UTF-8 encoding.")

    sample = "\n".join(line for line in text.splitlines()[:10] if line.strip())
    delimiter = ","
    if sample:
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
            delimiter = dialect.delimiter
        except csv.Error:
            if ";" in sample.splitlines()[0] and "," not in sample.splitlines()[0]:
                delimiter = ";"
    return list(csv.reader(io.StringIO(text), delimiter=delimiter))


def _extract_bulk_account_entries(sheets: list[list[list[str]]]) -> list[tuple[int, str, str]]:
    primary_user_headers = {
        "username", "gstusername", "gstuserid", "userid", "user",
        "login", "portalusername", "gstusernamegstin",
    }
    fallback_user_headers = {"gstin", "account", "accountid"}
    password_headers = {"password", "gstpassword", "pass", "pwd", "passcode", "portalpassword"}

    def _norm_header(cell: str) -> str:
        return re.sub(r"[^a-z0-9]", "", str(cell or "").strip().lower())

    for rows in sheets:
        header_row_idx: int | None = None
        user_col: int | None = None
        pass_col: int | None = None

        non_empty_checked = 0
        for idx, row in enumerate(rows):
            if not any(str(c or "").strip() for c in row):
                continue
            non_empty_checked += 1
            norm_cells = [_norm_header(c) for c in row]

            p_col = next((i for i, h in enumerate(norm_cells) if h in password_headers), None)
            u_col = next((i for i, h in enumerate(norm_cells) if h in primary_user_headers), None)
            if u_col is None:
                u_col = next((i for i, h in enumerate(norm_cells) if h in fallback_user_headers), None)

            if u_col is not None and p_col is not None and u_col != p_col:
                header_row_idx = idx
                user_col = u_col
                pass_col = p_col
                break
            if non_empty_checked >= 10:
                break

        if header_row_idx is None or user_col is None or pass_col is None:
            continue

        entries: list[tuple[int, str, str]] = []
        for idx in range(header_row_idx + 1, len(rows)):
            row = rows[idx]
            if not any(str(c or "").strip() for c in row):
                continue
            raw_user = str(row[user_col] if user_col < len(row) else "")
            raw_pass = str(row[pass_col] if pass_col < len(row) else "")
            entries.append((idx + 1, raw_user, raw_pass))
        return entries

    raise ValueError(
        "Could not find 'username' and 'password' columns in the uploaded sheet. "
        "Please download the blank template or rename your headers to 'username' and 'password'."
    )


@app.get("/api/accounts/config")
def api_list_configured_accounts() -> dict[str, Any]:
    config_path = ACCOUNT_CONFIG_PATH
    try:
        config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    except (OSError, json.JSONDecodeError):
        config = {}
    accounts_raw = config.get("accounts", []) if isinstance(config, dict) else []
    result = []
    for item in accounts_raw:
        if isinstance(item, dict):
            uname = str(item.get("username") or "").strip()
            if uname:
                acc_id = _normalize_account_id(uname)
                result.append({
                    "username": uname,
                    "account_id": acc_id,
                    "has_password": bool(item.get("password")),
                })
    return {"accounts": result}


@app.get("/api/accounts/import-template")
def api_download_accounts_import_template(format: str = "xlsx") -> Response:
    fmt = format.strip().lower()
    if fmt == "csv":
        return Response(
            content=b"\xef\xbb\xbfusername,password\r\n",
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="justax_accounts_template.csv"'},
        )
    if fmt == "xlsx":
        return Response(
            content=_build_accounts_xlsx_template(),
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": 'attachment; filename="justax_accounts_template.xlsx"'},
        )
    raise HTTPException(status_code=422, detail="Template format must be 'xlsx' or 'csv'.")


@app.post("/api/accounts/bulk-import")
async def api_bulk_import_accounts(
    file: UploadFile = File(...),
    on_duplicate: str = Form("skip"),
) -> dict[str, Any]:
    filename = Path(file.filename or "accounts").name
    ext = Path(filename).suffix.lower()
    if ext == ".xls":
        raise HTTPException(
            status_code=422,
            detail="Legacy .xls format is not supported. Please save your spreadsheet as .xlsx or .csv.",
        )
    if ext not in (".xlsx", ".csv"):
        raise HTTPException(
            status_code=422,
            detail="Only .xlsx (Excel) and .csv files are supported for bulk account import.",
        )

    duplicate_mode = on_duplicate.strip().lower()
    if duplicate_mode not in ("skip", "overwrite"):
        raise HTTPException(status_code=422, detail="Invalid duplicate handling mode. Use 'skip' or 'overwrite'.")

    max_bytes = 5 * 1024 * 1024
    raw_bytes = await file.read(max_bytes + 1)
    if len(raw_bytes) > max_bytes:
        raise HTTPException(status_code=413, detail="Uploaded file exceeds the 5 MB limit.")
    if not raw_bytes.strip():
        raise HTTPException(status_code=422, detail="Uploaded file is empty.")

    try:
        if ext == ".xlsx":
            sheets = _parse_xlsx_sheets(raw_bytes)
        else:
            sheets = [_parse_csv_rows(raw_bytes)]
        entries = _extract_bulk_account_entries(sheets)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    if not entries:
        raise HTTPException(status_code=422, detail="No account rows found below the header row.")

    config_path = ACCOUNT_CONFIG_PATH
    config = _load_account_config(config_path)
    accounts = list(config.get("accounts", []))

    existing_index_by_id: dict[str, int] = {}
    for idx, configured in enumerate(accounts):
        if isinstance(configured, dict):
            cid = _normalize_account_id(configured.get("username") or "")
            if cid:
                existing_index_by_id[cid] = idx

    added_accounts: list[dict[str, str]] = []
    updated_accounts: list[dict[str, str]] = []
    skipped_rows: list[dict[str, Any]] = []
    error_rows: list[dict[str, Any]] = []
    seen_in_file: set[str] = set()

    for row_num, raw_user, raw_pass in entries:
        username = raw_user.strip()
        password = raw_pass
        account_id = _normalize_account_id(username)

        if not username or not account_id:
            error_rows.append({"row": row_num, "username": username, "reason": "Missing or invalid GST username."})
            continue
        if len(username) > 120:
            error_rows.append({"row": row_num, "username": username[:40], "reason": "Username exceeds 120 characters."})
            continue
        if not password or not password.strip():
            error_rows.append({"row": row_num, "username": username, "reason": "Password cannot be empty."})
            continue
        if len(password) > 512:
            error_rows.append({"row": row_num, "username": username, "reason": "Password exceeds 512 characters."})
            continue

        if account_id in seen_in_file:
            skipped_rows.append({
                "row": row_num,
                "username": username,
                "account_id": account_id,
                "reason": "Duplicate row inside the uploaded file.",
            })
            continue
        seen_in_file.add(account_id)

        if account_id in existing_index_by_id:
            if duplicate_mode == "overwrite":
                target_idx = existing_index_by_id[account_id]
                accounts[target_idx] = {"username": username, "password": password}
                updated_accounts.append({"username": username, "account_id": account_id})
            else:
                skipped_rows.append({
                    "row": row_num,
                    "username": username,
                    "account_id": account_id,
                    "reason": "Already configured.",
                })
        else:
            existing_index_by_id[account_id] = len(accounts)
            accounts.append({"username": username, "password": password})
            added_accounts.append({"username": username, "account_id": account_id})

    if added_accounts or updated_accounts:
        config["accounts"] = accounts
        _save_account_config(config_path, config)

    return {
        "status": "ok",
        "filename": filename,
        "total_rows": len(entries),
        "added_count": len(added_accounts),
        "updated_count": len(updated_accounts),
        "skipped_count": len(skipped_rows),
        "error_count": len(error_rows),
        "added_accounts": added_accounts,
        "updated_accounts": updated_accounts,
        "skipped_rows": skipped_rows,
        "error_rows": error_rows,
    }


@app.post("/api/accounts")
def api_add_account(payload: AccountCredentialsPayload) -> dict[str, str]:
    username = payload.username.strip()
    account_id = _normalize_account_id(username)
    if not username or not account_id:
        raise HTTPException(status_code=422, detail="Enter a valid GST username.")

    config_path = ACCOUNT_CONFIG_PATH
    config = _load_account_config(config_path)
    accounts = config.get("accounts", [])
    for configured in accounts:
        configured_username = str(configured.get("username") or "").strip() if isinstance(configured, dict) else ""
        if _normalize_account_id(configured_username) == account_id:
            raise HTTPException(status_code=409, detail="That GST username is already configured.")

    config["accounts"] = [*accounts, {"username": username, "password": payload.password}]
    _save_account_config(config_path, config)
    return {"status": "created", "account_id": account_id}


@app.put("/api/accounts/{account_id}")
def api_update_account(account_id: str, payload: AccountUpdatePayload) -> dict[str, str]:
    account_id = account_id.strip()
    if not payload.password:
        raise HTTPException(status_code=422, detail="Password cannot be empty.")
    config_path = ACCOUNT_CONFIG_PATH
    config = _load_account_config(config_path)
    accounts = config.get("accounts", [])
    found = False
    for configured in accounts:
        if isinstance(configured, dict):
            configured_username = str(configured.get("username") or "").strip()
            if _normalize_account_id(configured_username) == account_id:
                configured["password"] = payload.password
                found = True
                break
    if not found:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' was not found.")

    _save_account_config(config_path, config)
    return {"status": "updated", "account_id": account_id}


@app.delete("/api/accounts/{account_id}")
def api_delete_account(account_id: str) -> dict[str, str]:
    account_id = account_id.strip()
    config_path = ACCOUNT_CONFIG_PATH
    config = _load_account_config(config_path)
    accounts = config.get("accounts", [])
    filtered = []
    found = False
    for configured in accounts:
        if isinstance(configured, dict):
            configured_username = str(configured.get("username") or "").strip()
            if _normalize_account_id(configured_username) == account_id:
                found = True
                continue
        filtered.append(configured)

    if not found:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' was not found.")

    config["accounts"] = filtered
    _save_account_config(config_path, config)
    return {"status": "deleted", "account_id": account_id}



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


def sync_annual_returns_from_disk(
    connection: sqlite3.Connection | str | None = None,
    account_filter: str = "",
) -> None:
    """Scan downloads/<account>/Annual_Return for existing GSTR-9/9C PDFs and index them."""
    if isinstance(connection, str):
        account_filter = connection
        connection = None

    if connection is None:
        with connect_database() as conn:
            sync_annual_returns_from_disk(conn, account_filter)
            conn.commit()
        return

    downloads_path = Path(DOWNLOADS_DIR)
    if not downloads_path.exists():
        return
    accounts = [p for p in downloads_path.iterdir() if p.is_dir() and not p.name.startswith(".")]
    for acc_dir in accounts:
        acc_name = acc_dir.name
        if account_filter and acc_name.lower() != account_filter.lower():
            continue
        ar_dir = acc_dir / "Annual_Return"
        if not ar_dir.is_dir():
            continue
        for pdf_file in ar_dir.glob("*.pdf"):
            if not pdf_file.is_file():
                continue
            name_stem = pdf_file.stem
            r_type = "GSTR-9C" if "9C" in name_stem.upper() else "GSTR-9"
            fy_match = re.search(r"(\d{4}[-_]\d{2})", name_stem)
            fy = fy_match.group(1).replace("_", "-") if fy_match else "Unknown"
            rel_path = str(pdf_file.relative_to(BASE_DIR)).replace("\\", "/")
            file_size = pdf_file.stat().st_size
            now = utc_now()
            connection.execute(
                """
                INSERT INTO annual_returns (account_id, financial_year, return_type, status, pdf_path, filename, file_size, checked_at)
                VALUES (?, ?, ?, 'Filed', ?, ?, ?, ?)
                ON CONFLICT(account_id, financial_year, return_type) DO UPDATE SET
                    status = 'Filed',
                    pdf_path = excluded.pdf_path,
                    filename = excluded.filename,
                    file_size = excluded.file_size
                """,
                (acc_name, fy, r_type, rel_path, pdf_file.name, file_size, now),
            )


@app.get("/api/annual-returns")
def api_annual_returns(account: str = "") -> dict[str, Any]:
    initialize_database(DATABASE_PATH)
    account_filter = account.strip()
    with connect_database(DATABASE_PATH) as connection:
        sync_annual_returns_from_disk(connection, account_filter)
        connection.commit()
        if account_filter:
            rows = connection.execute(
                """SELECT id, account_id, financial_year, return_type, status,
                          due_date, pdf_path, filename, file_size, checked_at
                   FROM annual_returns
                   WHERE lower(account_id) = lower(?)
                   ORDER BY financial_year DESC, return_type ASC""",
                (account_filter,),
            ).fetchall()
        else:
            rows = connection.execute(
                """SELECT id, account_id, financial_year, return_type, status,
                          due_date, pdf_path, filename, file_size, checked_at
                   FROM annual_returns
                   ORDER BY financial_year DESC, return_type ASC"""
            ).fetchall()

        # Query attachment counts and lock status
        att_counts = {}
        for r in connection.execute(
            """SELECT lower(account_id) as acc, financial_year, COUNT(*) as cnt
               FROM annual_return_attachments
               GROUP BY lower(account_id), financial_year"""
        ):
            att_counts[(r["acc"], r["financial_year"])] = r["cnt"]

        notes_info = {}
        for r in connection.execute(
            """SELECT lower(account_id) as acc, financial_year, is_locked, notes_text
               FROM annual_return_notes"""
        ):
            notes_info[(r["acc"], r["financial_year"])] = {
                "is_locked": bool(r["is_locked"]),
                "has_notes": bool((r["notes_text"] or "").strip()),
            }

        annual_returns_list = []
        for row in rows:
            d = dict(row)
            key = (d["account_id"].lower(), d["financial_year"])
            d["attachment_count"] = att_counts.get(key, 0)
            n_data = notes_info.get(key, {"is_locked": False, "has_notes": False})
            d["is_locked"] = n_data["is_locked"]
            d["has_notes"] = n_data["has_notes"]
            annual_returns_list.append(d)

    return {
        "status": "ok",
        "annual_returns": annual_returns_list,
    }


@app.get("/api/annual-return-pdf")
def api_download_annual_return_pdf(
    account: str,
    fy: str,
    type: str = "GSTR-9",
    inline: bool = False,
) -> FileResponse:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account.strip())
    fy_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", fy.strip())
    type_safe = "GSTR-9C" if "9C" in type.upper() else "GSTR-9"

    initialize_database(DATABASE_PATH)
    with connect_database(DATABASE_PATH) as connection:
        row = connection.execute(
            """SELECT pdf_path, filename FROM annual_returns
               WHERE lower(account_id) = lower(?) AND financial_year = ? AND return_type = ?""",
            (account_safe, fy_safe, type_safe),
        ).fetchone()

    file_path = None
    if row and row["pdf_path"]:
        candidate = (BASE_DIR / row["pdf_path"]).resolve()
        if candidate.is_file() and candidate.is_relative_to(DOWNLOADS_DIR.resolve()):
            file_path = candidate

    if not file_path:
        ar_dir = DOWNLOADS_DIR / account_safe / "Annual_Return"
        for name in (
            f"{type_safe}_{fy_safe}.pdf",
            f"{type_safe}_{fy_safe.replace('-', '_')}.pdf",
            f"{type_safe}_{fy_safe}.PDF",
        ):
            candidate = (ar_dir / name).resolve()
            if candidate.is_file() and candidate.is_relative_to(DOWNLOADS_DIR.resolve()):
                file_path = candidate
                break

    if not file_path:
        raise HTTPException(status_code=404, detail="Annual Return PDF file not found.")

    return FileResponse(
        file_path,
        media_type="application/pdf",
        filename=file_path.name,
        content_disposition_type="inline" if inline else "attachment",
    )


ALLOWED_AR_EXTENSIONS = {
    ".xlsx", ".xls", ".csv", ".pdf", ".doc", ".docx",
    ".txt", ".png", ".jpg", ".jpeg", ".zip"
}


@app.get("/api/annual-returns/{account_id}/{financial_year}/files")
def api_get_annual_return_files(account_id: str, financial_year: str) -> dict[str, Any]:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    fy_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", financial_year.strip())
    initialize_database(DATABASE_PATH)
    with connect_database(DATABASE_PATH) as connection:
        rows = connection.execute(
            """SELECT id, account_id, financial_year, category, description, filename, storage_filename,
                      relative_path, file_size, mime_type, sha256, is_locked, uploaded_at
               FROM annual_return_attachments
               WHERE lower(account_id) = lower(?) AND financial_year = ?
               ORDER BY uploaded_at DESC, id DESC""",
            (account_safe, financial_year.strip()),
        ).fetchall()

        note_row = connection.execute(
            """SELECT notes_text, is_locked, updated_at
               FROM annual_return_notes
               WHERE lower(account_id) = lower(?) AND financial_year = ?""",
            (account_safe, financial_year.strip()),
        ).fetchone()

    files_list = []
    for r in rows:
        d = dict(r)
        target = resolve_ar_attachment_path(d["relative_path"])
        d["exists_on_disk"] = target.is_file()
        d["is_locked"] = bool(d.get("is_locked", 0))
        files_list.append(d)

    return {
        "status": "ok",
        "account_id": account_safe,
        "financial_year": financial_year.strip(),
        "total_files": len(files_list),
        "total_size": sum(f["file_size"] for f in files_list),
        "files": files_list,
        "notes": note_row["notes_text"] if note_row else "",
        "is_locked": bool(note_row["is_locked"]) if note_row else False,
    }


def resolve_ar_attachment_path(rel_str: str) -> Path:
    p = Path(rel_str)
    if p.is_absolute():
        return p.resolve()
    cand_dl = (DOWNLOADS_DIR / p).resolve()
    if cand_dl.is_file():
        return cand_dl
    cand_base = (BASE_DIR / p).resolve()
    if cand_base.is_file():
        return cand_base
    return cand_dl


@app.post("/api/annual-returns/{account_id}/{financial_year}/upload")
async def api_upload_annual_return_file(
    account_id: str,
    financial_year: str,
    file: UploadFile = File(...),
    category: str = Form("General"),
    description: str = Form(""),
) -> dict[str, Any]:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    fy_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", financial_year.strip())
    initialize_database(DATABASE_PATH)

    # Per-file lock model: users can always upload additional working papers

    orig_name = Path(file.filename or "upload").name
    ext = Path(orig_name).suffix.lower()
    if ext not in ALLOWED_AR_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"File extension '{ext}' is not permitted.")

    vault_dir = DOWNLOADS_DIR / account_safe / "Annual_Return" / fy_safe / "Working_Papers"
    vault_dir.mkdir(parents=True, exist_ok=True)

    base_stem = re.sub(r"[^A-Za-z0-9_.-]", "_", Path(orig_name).stem) or "file"
    storage_name = f"{base_stem}{ext}"
    target_path = vault_dir / storage_name
    counter = 1
    while target_path.exists():
        storage_name = f"{base_stem}_{int(time.time())}_{counter}{ext}"
        target_path = vault_dir / storage_name
        counter += 1

    hasher = hashlib.sha256()
    file_size = 0
    with target_path.open("wb") as out_f:
        while chunk := await file.read(65536):
            hasher.update(chunk)
            out_f.write(chunk)
            file_size += len(chunk)

    sha_val = hasher.hexdigest()
    try:
        rel_path = str(target_path.relative_to(DOWNLOADS_DIR)).replace("\\", "/")
    except ValueError:
        try:
            rel_path = str(target_path.relative_to(BASE_DIR)).replace("\\", "/")
        except ValueError:
            rel_path = str(target_path).replace("\\", "/")
    mime_type = file.content_type or "application/octet-stream"
    now = utc_now()

    with connect_database(DATABASE_PATH) as connection:
        cur = connection.execute(
            """INSERT INTO annual_return_attachments
               (account_id, financial_year, category, description, filename, storage_filename, relative_path, file_size, mime_type, sha256, is_locked, uploaded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (account_safe, financial_year.strip(), category.strip() or "General", description.strip(), orig_name, storage_name, rel_path, file_size, mime_type, sha_val, now),
        )
        att_id = cur.lastrowid
        connection.commit()

    return {
        "status": "ok",
        "message": f"Successfully uploaded {orig_name}",
        "file_id": att_id,
        "filename": orig_name,
        "file_size": file_size,
        "category": category.strip() or "General",
        "description": description.strip(),
    }


@app.get("/api/annual-returns/{account_id}/{financial_year}/download/{file_id}")
def api_download_annual_return_attachment(
    account_id: str,
    financial_year: str,
    file_id: int,
) -> FileResponse:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    initialize_database(DATABASE_PATH)
    with connect_database(DATABASE_PATH) as connection:
        row = connection.execute(
            """SELECT filename, storage_filename, relative_path, mime_type
               FROM annual_return_attachments
               WHERE id = ? AND lower(account_id) = lower(?) AND financial_year = ?""",
            (file_id, account_safe, financial_year.strip()),
        ).fetchone()

    if not row:
        raise HTTPException(status_code=404, detail="Attachment record not found.")

    target_path = resolve_ar_attachment_path(row["relative_path"])
    if not target_path.is_file() or not target_path.is_relative_to(DOWNLOADS_DIR.resolve()):
        raise HTTPException(status_code=404, detail="Physical file missing on disk.")

    return FileResponse(
        target_path,
        media_type=row["mime_type"] or "application/octet-stream",
        filename=row["filename"],
        content_disposition_type="attachment",
    )


@app.delete("/api/annual-returns/{account_id}/{financial_year}/files/{file_id}")
def api_delete_annual_return_attachment(
    account_id: str,
    financial_year: str,
    file_id: int,
) -> dict[str, Any]:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    initialize_database(DATABASE_PATH)
    with connect_database(DATABASE_PATH) as connection:
        # Single file lock check is performed on the specific file record below

        row = connection.execute(
            """SELECT filename, relative_path, is_locked
               FROM annual_return_attachments
               WHERE id = ? AND lower(account_id) = lower(?) AND financial_year = ?""",
            (file_id, account_safe, financial_year.strip()),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Attachment record not found.")
        if row["is_locked"]:
            raise HTTPException(status_code=400, detail="This file is locked. Unlock it before deleting.")

        target_path = resolve_ar_attachment_path(row["relative_path"])
        if target_path.is_file() and target_path.is_relative_to(DOWNLOADS_DIR.resolve()):
            try:
                target_path.unlink()
            except OSError:
                pass

        connection.execute("DELETE FROM annual_return_attachments WHERE id = ?", (file_id,))
        connection.commit()

    return {
        "status": "ok",
        "message": f"Deleted {row['filename']}",
    }


@app.post("/api/annual-returns/{account_id}/{financial_year}/files/{file_id}/toggle-lock")
def api_toggle_annual_return_file_lock(
    account_id: str,
    financial_year: str,
    file_id: int,
) -> dict[str, Any]:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    initialize_database(DATABASE_PATH)
    with connect_database(DATABASE_PATH) as connection:
        row = connection.execute(
            """SELECT id, filename, is_locked FROM annual_return_attachments
               WHERE id = ? AND lower(account_id) = lower(?) AND financial_year = ?""",
            (file_id, account_safe, financial_year.strip()),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Attachment record not found.")

        new_status = 0 if row["is_locked"] else 1
        connection.execute(
            "UPDATE annual_return_attachments SET is_locked = ? WHERE id = ?",
            (new_status, file_id),
        )
        connection.commit()

    return {
        "status": "ok",
        "file_id": file_id,
        "filename": row["filename"],
        "is_locked": bool(new_status),
        "message": f"{'Locked' if new_status else 'Unlocked'} {row['filename']}",
    }


@app.post("/api/annual-returns/{account_id}/{financial_year}/notes")
def api_update_annual_return_notes(
    account_id: str,
    financial_year: str,
    payload: AnnualReturnNotesPayload,
) -> dict[str, Any]:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    initialize_database(DATABASE_PATH)
    now = utc_now()
    with connect_database(DATABASE_PATH) as connection:
        connection.execute(
            """INSERT INTO annual_return_notes (account_id, financial_year, notes_text, is_locked, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(account_id, financial_year) DO UPDATE SET
                   notes_text = excluded.notes_text,
                   is_locked = excluded.is_locked,
                   updated_at = excluded.updated_at""",
            (account_safe, financial_year.strip(), payload.notes.strip(), 1 if payload.is_locked else 0, now),
        )
        connection.commit()

    return {
        "status": "ok",
        "notes": payload.notes.strip(),
        "is_locked": payload.is_locked,
    }


@app.get("/api/annual-returns/{account_id}/{financial_year}/export-zip")
def api_export_annual_return_binder_zip(
    account_id: str,
    financial_year: str,
) -> FileResponse:
    account_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", account_id.strip())
    fy_safe = re.sub(r"[^A-Za-z0-9_.-]", "_", financial_year.strip())
    initialize_database(DATABASE_PATH)

    with connect_database(DATABASE_PATH) as connection:
        attachments = connection.execute(
            """SELECT category, description, filename, relative_path, file_size, sha256, is_locked, uploaded_at
               FROM annual_return_attachments
               WHERE lower(account_id) = lower(?) AND financial_year = ?
               ORDER BY category ASC, filename ASC""",
            (account_safe, financial_year.strip()),
        ).fetchall()

        note_row = connection.execute(
            """SELECT notes_text, is_locked, updated_at
               FROM annual_return_notes
               WHERE lower(account_id) = lower(?) AND financial_year = ?""",
            (account_safe, financial_year.strip()),
        ).fetchone()

    archives_dir = APP_DATA_DIR / "archives"
    archives_dir.mkdir(parents=True, exist_ok=True)
    zip_path = archives_dir / f"GST_Audit_Binder_{account_safe}_{fy_safe}.zip"

    manifest_lines = [
        "GST ANNUAL RETURN AUDIT BINDER & WORKING PAPERS DOSSIER",
        "=" * 60,
        f"Taxpayer Profile : {account_safe}",
        f"Financial Year   : {financial_year.strip()}",
        f"Generated At     : {datetime.now().strftime('%d-%b-%Y %H:%M:%S')}",
        f"Dossier Status   : {'LOCKED (Finalized)' if (note_row and note_row['is_locked']) else 'ACTIVE (Draft/Open)'}",
        "",
        "CA AUDIT MEMO / FILING NOTES:",
        "-" * 60,
        note_row["notes_text"] if (note_row and note_row["notes_text"]) else "(No specific notes recorded)",
        "",
        "INDEX OF ATTACHED WORKING PAPERS & EVIDENCE:",
        "-" * 60,
    ]

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        # 1. Add Portal Filed PDFs if available
        ar_dir = DOWNLOADS_DIR / account_safe / "Annual_Return"
        if ar_dir.is_dir():
            for pdf in ar_dir.glob("*.pdf"):
                if fy_safe in pdf.name or fy_safe.replace("-", "_") in pdf.name:
                    zip_file.write(pdf, arcname=f"Portal_Filings/{pdf.name}")
                    manifest_lines.append(f"[Portal Filing] {pdf.name} ({pdf.stat().st_size} bytes)")

        # 2. Add Working Papers
        for att in attachments:
            src = resolve_ar_attachment_path(att["relative_path"])
            if src.is_file() and src.is_relative_to(DOWNLOADS_DIR.resolve()):
                cat_folder = re.sub(r"[^A-Za-z0-9_.-]", "_", att["category"] or "General")
                arc_name = f"Working_Papers/{cat_folder}/{att['filename']}"
                zip_file.write(src, arcname=arc_name)
                desc_str = f" | Note: {att['description']}" if att['description'] else ""
                lock_str = " [LOCKED]" if att['is_locked'] else ""
                manifest_lines.append(f"[{att['category']}]{lock_str} {att['filename']}{desc_str} | Size: {att['file_size']}B | SHA-256: {att['sha256'][:16]}...")

        # 3. Add Manifest Summary
        zip_file.writestr("AUDIT_BINDER_SUMMARY.txt", "\n".join(manifest_lines))

    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"GST_Audit_Binder_{account_safe}_{fy_safe}.zip",
        content_disposition_type="attachment",
    )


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


@app.post("/api/archive/delete-account-data")
def api_delete_account_data(payload: DeleteAccountDataPayload) -> dict[str, Any]:
    return delete_account_data(
        account_id=payload.account_id,
        delete_files=payload.delete_files,
        delete_db=payload.delete_db,
        delete_credentials=payload.delete_credentials,
        delete_browser_session=payload.delete_browser_session,
    )


@app.post("/api/portal-check")
def api_start_portal_check(account: str, mode: str = "smart") -> dict[str, str]:
    from gst_portal_worker import start_portal_job

    return start_portal_job(account.strip(), sync_mode=mode.strip().lower())


@app.post("/api/check-annual-returns")
def api_start_annual_return_check(account: str = "") -> dict[str, str]:
    from gst_portal_worker import start_annual_return_job

    return start_annual_return_job(account.strip())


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
    data = dict(row)
    import gst_portal_worker

    captcha_session = gst_portal_worker.get_active_captcha_session(job_id)
    if captcha_session and captcha_session.is_active:
        data["waiting_for_captcha"] = True
        data["captcha_image"] = captcha_session.image_b64
        data["captcha_seconds_left"] = captcha_session.seconds_remaining
        data["captcha_error"] = captcha_session.last_error
    else:
        data["waiting_for_captcha"] = False
    return data


@app.post("/api/portal-jobs/{job_id}/solve-captcha")
@app.post("/api/portal-job/{job_id}/solve-captcha")
def api_portal_job_solve_captcha(
    job_id: str,
    payload: PortalCaptchaSolvePayload,
) -> dict[str, Any]:
    import gst_portal_worker

    solution = payload.solution.strip()
    if not solution:
        raise HTTPException(
            status_code=422,
            detail="Please provide a valid CAPTCHA solution.",
        )
    return gst_portal_worker.submit_captcha_solution(job_id, solution)


@app.post("/api/portal-jobs/{job_id}/reload-captcha")
@app.post("/api/portal-job/{job_id}/reload-captcha")
def api_portal_job_reload_captcha(job_id: str) -> dict[str, Any]:
    import gst_portal_worker

    return gst_portal_worker.request_captcha_reload(job_id)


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
    document_id: int | None = None,
    account: str | None = None,
    notice: str | None = None,
    case_type: str | None = None,
    path: str | None = None,
    inline: bool = False,
) -> FileResponse:
    if path:
        file_path = (BASE_DIR / path.strip()).resolve()
        if (
            not file_path.is_relative_to(DOWNLOADS_DIR.resolve())
            or not file_path.is_file()
            or not file_path.name.lower().endswith(".pdf")
        ):
            raise HTTPException(status_code=404, detail="Requested PDF file is unavailable.")
        return FileResponse(
            file_path,
            media_type="application/pdf",
            filename=file_path.name,
            content_disposition_type="inline" if inline else "attachment",
        )

    if document_id is not None and account and notice:
        initialize_database(DATABASE_PATH)
        with connect_database(DATABASE_PATH) as connection:
            row = connection.execute(
                """SELECT file_path, filename FROM documents
                   WHERE document_id = ? AND account_id = ? AND notice_id = ?
                     AND case_type = ? AND lower(filename) LIKE '%.pdf'""",
                (document_id, account, notice, normalize_case_type(case_type or "")),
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
            content_disposition_type="inline" if inline else "attachment",
        )
    raise HTTPException(status_code=422, detail="Provide either path or (document_id, account, notice, case_type).")


@app.get("/api/preview-pdf")
def api_preview_pdf(
    document_id: int | None = None,
    account: str | None = None,
    notice: str | None = None,
    case_type: str | None = None,
    path: str | None = None,
) -> FileResponse:
    return api_download_pdf(
        document_id=document_id,
        account=account,
        notice=notice,
        case_type=case_type,
        path=path,
        inline=True,
    )


def generate_dossier_summary_text(
    timeline_data: dict[str, Any],
    pdf_files: list[tuple[Path, str]],
    tab_files: list[tuple[Path, str]],
) -> str:
    lines = [
        "=" * 80,
        "                      GST CASE DOSSIER SUMMARY",
        "=" * 80,
        f"Generated At:    {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"Account ID:      {timeline_data.get('account_id', '')}",
        f"Notice/Order ID: {timeline_data.get('notice_id', '')}",
        f"Case ID:         {timeline_data.get('case_id') or 'N/A'}",
        f"GSTIN:           {timeline_data.get('gstin') or 'N/A'}",
        f"Legal / Trade:   {timeline_data.get('legal_name') or 'N/A'}",
        f"Case Category:   {timeline_data.get('case_type', '')}",
        f"Current Status:  {timeline_data.get('case_status') or 'N/A'}",
        f"Date of Issue:   {timeline_data.get('issue_date') or 'N/A'}",
        f"Officer:         {timeline_data.get('officer') or 'N/A'}",
        f"Tax Period(s):   {timeline_data.get('tax_periods') or 'N/A'}",
        "-" * 80,
    ]
    pre_deposit = timeline_data.get("pre_deposit")
    if pre_deposit:
        lines.extend([
            "PRE-DEPOSIT / PAYMENT DETAILS:",
            f"  Nature:       {pre_deposit.get('nature', 'N/A')}",
            f"  Declared %:   {pre_deposit.get('percent', 'N/A')}%",
            f"  Total Amount: Rs. {pre_deposit.get('total', '0')}",
            f"  CGST:         Rs. {pre_deposit.get('cgst', '0')}",
            f"  SGST:         Rs. {pre_deposit.get('sgst', '0')}",
            f"  IGST:         Rs. {pre_deposit.get('igst', '0')}",
            "-" * 80,
        ])
    lines.append(f"INCLUDED DOCUMENTS ({len(pdf_files)} PDFs):")
    for idx, (p, arcname) in enumerate(pdf_files, 1):
        sz_kb = round(p.stat().st_size / 1024, 1) if p.is_file() else 0
        lines.append(f"  {idx}. {arcname} ({sz_kb} KB)")
    if tab_files:
        lines.extend([
            "-" * 80,
            f"EXTRACTED TAB DATA ({len(tab_files)} CSVs):",
        ])
        for idx, (p, arcname) in enumerate(tab_files, 1):
            lines.append(f"  {idx}. {arcname}")
    lines.extend([
        "=" * 80,
        "GST Extractor & Compliance Archive | Auto-Generated Case Package",
        "=" * 80,
    ])
    return "\n".join(lines)


def is_case_closed_status(status_str: str) -> tuple[bool, str, str]:
    """
    Determines if a GST case status indicates a terminal/closed matter where further
    statutory action (reply, appeal, pre-deposit) is concluded or not required.
    Returns: (is_closed: bool, closure_type: str, closure_title: str)
      closure_type: 'dropped' | 'rejected' | 'withdrawn' | 'disposed' | 'dismissed' | ''
      closure_title: Human-readable display title (e.g. 'Proceedings Dropped')
    """
    s = (status_str or "").strip().lower()
    if not s:
        return False, "", ""
    if "drop" in s:
        return True, "dropped", "Proceedings Dropped"
    if "reject" in s:
        return True, "rejected", "Application Rejected"
    if "withdrawn" in s or "withdraw" in s:
        return True, "withdrawn", "Demand Withdrawn"
    if "dispos" in s:
        return True, "disposed", "Proceedings Disposed"
    if "dismiss" in s:
        return True, "dismissed", "Dismissed"
    return False, "", ""


def build_statutory_case_journey(
    account_id: str,
    notice_id: str,
    resolved_case_type: str,
    case_folder: Path | None,
    banner_info: dict[str, str],
    notice_row: sqlite3.Row | dict[str, Any] | None,
    docs_payload: list[dict[str, Any]],
    tab_data_tables: list[dict[str, Any]],
    downloads_dir: Path,
    database_path: Path,
    order_date_fallback: str = "",
    pre_deposit_info: dict[str, str] | None = None,
) -> dict[str, Any]:
    case_status_val = (banner_info.get("Status") or (notice_row["case_status"] if notice_row else "") or "").strip()
    is_closed, closure_type, closure_title = is_case_closed_status(case_status_val)

    # 1. Tab data tables extraction
    notices_rows = next((t["rows"] for t in tab_data_tables if t.get("table_name") == "NOTICES"), [])
    replies_rows = next((t["rows"] for t in tab_data_tables if t.get("table_name") == "REPLIES"), [])
    orders_rows = next((t["rows"] for t in tab_data_tables if t.get("table_name") == "ORDERS"), [])
    apps_rows = next((t["rows"] for t in tab_data_tables if t.get("table_name") == "APPLICATIONS"), [])

    # 2. Check dates CSV summary if exists
    dates_row: dict[str, str] = {}
    dates_csv = downloads_dir / account_id / f"gst_notices_orders_dates_{account_id}.csv"
    if dates_csv.is_file():
        try:
            with dates_csv.open("r", newline="", encoding="utf-8-sig") as df:
                for row in csv.DictReader(df):
                    if (row.get("Notice_Demand_Order_Id") or "").strip() == notice_id:
                        dates_row = row
                        break
        except Exception:
            pass

    # 3. Stage 1: Notice / SCN Stage
    primary_notice = notices_rows[0] if notices_rows else {}
    ref_no = (
        primary_notice.get("Reference Number")
        or banner_info.get("Notice_Demand_Order_Id")
        or notice_id
    )
    notice_type = (
        primary_notice.get("Type")
        or banner_info.get("Type")
        or resolved_case_type
        or "Notice / SCN"
    )
    issue_date = (
        primary_notice.get("Issue Date")
        or dates_row.get("NOTICES_Issue_Date")
        or banner_info.get("Date_of_Issuance")
        or (notice_row["issue_date"] if notice_row else "")
    )
    due_date = (
        primary_notice.get("Due Date to Reply/PH")
        or primary_notice.get("Due Date to Reply / PH")
        or dates_row.get("NOTICES_Due_Date_to_Reply_PH")
        or dates_row.get("NOTICES_Due_Date_to_Reply")
        or dates_row.get("NOTICES_Due_Date_To_Respond")
        or banner_info.get("Due_Date")
        or (notice_row["due_date"] if notice_row else "")
    )
    if (not due_date or due_date == "As Applicable*") and issue_date:
        d_iss = parse_date_str(issue_date)
        if d_iss:
            due_date = (d_iss + timedelta(days=30)).strftime("%d/%m/%Y")

    personal_hearing = primary_notice.get("Personal Hearing") or "No"
    section = primary_notice.get("Section") or "Section 73"

    notice_raw_attach = primary_notice.get("Attachments") or ""
    notice_docs = [
        d for d in docs_payload
        if (d["filename"] in notice_raw_attach)
        or any(k in d["filename"].upper() for k in ("SCN", "DRC01", "DRC_01", "ASMT10", "NOTICE", "ADT01"))
    ]

    # 4. Stage 2: Taxpayer Reply Stage
    primary_reply = replies_rows[0] if replies_rows else {}
    sub_row = None
    try:
        with connect_database(database_path) as conn:
            sub_row = conn.execute(
                "SELECT * FROM submissions WHERE account_id = ? AND notice_id = ? LIMIT 1",
                (account_id, notice_id),
            ).fetchone()
    except Exception:
        pass

    has_reply = bool(primary_reply or (sub_row and sub_row["status"] in ("Submitted", "Acknowledged")))
    reply_date = (
        primary_reply.get("Reply Date")
        or dates_row.get("REPLIES_Reply_Date")
        or (sub_row["filed_at"] if sub_row else "")
    )
    reply_ref_no = (
        primary_reply.get("Reply Reference Number")
        or (sub_row["arn"] if sub_row else "")
    )
    reply_against = (
        primary_reply.get("Reply filed Against")
        or primary_reply.get("Reply against Notice Reference Number")
        or ref_no
    )
    ph_opted = primary_reply.get("Option for Personal Hearing") or "N"
    reply_raw_attach = primary_reply.get("Attachments") or ""
    reply_docs = [
        d for d in docs_payload
        if (d["filename"] in reply_raw_attach)
        or any(k in d["filename"].upper() for k in ("REPLY", "DRC03", "DRC_03", "AMYDT_REPLY"))
    ]

    # Notice Countdown Status
    today = datetime.now().date()
    notice_days_left = None
    if is_closed:
        notice_days_left = None
        if has_reply:
            notice_status = "Replied"
            notice_badge_class = "success"
            notice_badge_text = f"Replied on {reply_date}" if reply_date else "Reply Filed on Portal"
        elif closure_type == "dropped":
            notice_status = "Proceedings Dropped"
            notice_badge_class = "success"
            notice_badge_text = "Proceedings Dropped"
        elif closure_type == "rejected":
            notice_status = "Application Rejected"
            notice_badge_class = "neutral"
            notice_badge_text = "Application Rejected"
        else:
            notice_status = closure_title
            notice_badge_class = "neutral"
            notice_badge_text = closure_title
    elif has_reply:
        notice_status = "Replied"
        notice_badge_class = "success"
        notice_badge_text = f"Replied on {reply_date}" if reply_date else "Reply Filed on Portal"
    elif due_date:
        d_due = parse_date_str(due_date)
        if d_due:
            diff = (d_due - today).days
            notice_days_left = diff
            if diff < 0:
                notice_status = "Overdue"
                notice_badge_class = "danger"
                notice_badge_text = f"Overdue by {abs(diff)} days"
            elif diff <= 3:
                notice_status = "Critical"
                notice_badge_class = "danger"
                notice_badge_text = f"Urgent: {diff} day(s) left!"
            elif diff <= 7:
                notice_status = "Due Soon"
                notice_badge_class = "warning"
                notice_badge_text = f"Due in {diff} days"
            else:
                notice_status = "Active"
                notice_badge_class = "info"
                notice_badge_text = f"{diff} days left"
        else:
            notice_status = "Pending"
            notice_badge_class = "neutral"
            notice_badge_text = "Pending"
    else:
        notice_status = "Issued"
        notice_badge_class = "info"
        notice_badge_text = "Notice Issued"

    # 5. Stage 3: Assessment Order Stage
    primary_order = orders_rows[0] if orders_rows else {}
    order_number = (
        primary_order.get("Order Number")
        or (notice_id if "DRC-07" in banner_info.get("Status", "") or "ORDER" in resolved_case_type.upper() else "")
    )
    order_date = (
        primary_order.get("Order Date")
        or dates_row.get("ORDERS_Order_Date")
        or dates_row.get("ORDERS_Date_of_Order")
        or order_date_fallback
    )
    order_type = (
        primary_order.get("Type")
        or ("ASSESSMENT ORDER AND GST DRC-07" if "DRC-07" in banner_info.get("Status", "") else (banner_info.get("Status") or "Order Passed"))
    )
    has_order = bool(order_date or order_number or "ORDER" in resolved_case_type.upper() or "order" in (banner_info.get("Status") or "").lower() or is_closed)
    order_raw_attach = primary_order.get("Attachments") or ""
    order_docs = [
        d for d in docs_payload
        if (d["filename"] in order_raw_attach)
        or any(k in d["filename"].upper() for k in ("ORDER", "DRC07", "DRC_07", "FINAL_SIGN", "DRPRC", "REJECT"))
    ]

    # 6. Stage 4: Appeal Statutory Limitation (Order Date + 90 Days)
    is_appeal = "APPEAL" in resolved_case_type.upper() or bool(apps_rows) or bool(pre_deposit_info)
    d_ord = parse_date_str(order_date) if order_date else None
    appeal_docs = [
        d for d in docs_payload
        if any(k in d["filename"].upper() or k in d["document_type"].upper() for k in ("APL-01", "APL_01", "APL-02", "APL_02", "ADMIT", "MEMORANDUM"))
    ]

    if is_closed:
        diff_app = None
        limitation_str = ""
        condonation_str = ""
        if closure_type == "dropped":
            appeal_status = "Proceedings Dropped"
            appeal_badge_class = "success"
            appeal_badge_text = "Proceedings Dropped — No Appeal Required"
        elif closure_type == "rejected":
            appeal_status = "Application Rejected"
            appeal_badge_class = "neutral"
            appeal_badge_text = "Application Rejected (Concluded)"
        else:
            appeal_status = f"{closure_title} (Concluded)"
            appeal_badge_class = "neutral"
            appeal_badge_text = closure_title
    elif d_ord:
        limit_dt = d_ord + timedelta(days=90)
        cond_dt = d_ord + timedelta(days=120)
        diff_app = (limit_dt - today).days
        limitation_str = limit_dt.strftime("%d/%m/%Y")
        condonation_str = cond_dt.strftime("%d/%m/%Y")
        if is_appeal:
            appeal_status = "Appeal Filed / Admitted"
            appeal_badge_class = "success"
            appeal_badge_text = "Appeal Filed on Portal"
        elif diff_app < -30:
            appeal_status = "Barred by Limitation"
            appeal_badge_class = "danger"
            appeal_badge_text = f"Barred by limitation ({abs(diff_app)} days past)"
        elif diff_app < 0:
            appeal_status = "Condonation Window"
            appeal_badge_class = "warning"
            appeal_badge_text = f"Limitation expired ({abs(diff_app)}d ago); within 30-day condonation window"
        elif diff_app <= 30:
            appeal_status = "Critical (< 30 Days)"
            appeal_badge_class = "danger"
            appeal_badge_text = f"Urgent: {diff_app} days left to file appeal!"
        elif diff_app <= 60:
            appeal_status = "Drafting Window"
            appeal_badge_class = "warning"
            appeal_badge_text = f"{diff_app} days left for appeal"
        else:
            appeal_status = "Fresh Order"
            appeal_badge_class = "info"
            appeal_badge_text = f"{diff_app} days left (Fresh Order)"
    else:
        diff_app = None
        limitation_str = ""
        condonation_str = ""
        appeal_status = "Awaiting Final Order"
        appeal_badge_class = "neutral"
        appeal_badge_text = "Pending Final Order"

    return {
        "case_id": banner_info.get("Case_ID", "") or (notice_row["case_id"] if notice_row and "case_id" in notice_row.keys() else ""),
        "gstin": banner_info.get("Additional_Banner_GSTIN_UIN") or banner_info.get("GSTIN") or "",
        "legal_name": banner_info.get("Additional_Banner_Legal_Name_Trade_Name", ""),
        "tax_periods": banner_info.get("Tax_Periods") or banner_info.get("Additional_Banner_Tax_Periods_s", ""),
        "case_status": case_status_val,
        "is_closed": is_closed,
        "closure_type": closure_type,
        "closure_title": closure_title,
        "notice": {
            "reference_number": ref_no,
            "type": notice_type,
            "issue_date": issue_date,
            "due_date_to_reply": due_date,
            "personal_hearing": personal_hearing,
            "section": section,
            "days_remaining": notice_days_left,
            "status": notice_status,
            "badge_class": notice_badge_class,
            "badge_text": notice_badge_text,
            "documents": notice_docs,
        },
        "reply": {
            "has_reply": has_reply,
            "reply_date": reply_date,
            "reply_reference_number": reply_ref_no,
            "reply_filed_against": reply_against,
            "personal_hearing_opted": ph_opted,
            "status": "Replied on Portal" if has_reply else ("Not Required" if is_closed else "Pending Reply"),
            "badge_class": "success" if has_reply else ("neutral" if is_closed else "warning"),
            "documents": reply_docs,
        },
        "order": {
            "has_order": has_order,
            "order_number": order_number,
            "order_type": order_type,
            "order_date": order_date,
            "status": closure_title if is_closed else ("Order Passed" if has_order else "Pending Adjudication"),
            "badge_class": ("success" if closure_type in ("dropped", "withdrawn") else "neutral") if is_closed else ("danger" if any(k in order_type.upper() for k in ("DEMAND", "DRC-07", "DRC07")) else ("success" if "DROP" in order_type.upper() else "info")),
            "documents": order_docs,
        },
        "appeal": {
            "statutory_section": "Section 107(1) CGST Act, 2017 (Appeals to Appellate Authority - 90 Days)",
            "order_date": order_date,
            "limitation_date": limitation_str,
            "condonation_date": condonation_str,
            "days_remaining": diff_app,
            "status": appeal_status,
            "badge_class": appeal_badge_class,
            "badge_text": appeal_badge_text,
            "is_appeal_case": is_appeal,
            "pre_deposit": pre_deposit_info or {"rule": "Mandatory 10% pre-deposit under Section 107(6)"},
            "documents": appeal_docs,
        },
    }


def get_case_timeline_data(
    account_id: str,
    notice_id: str,
    case_type: str = "",
    downloads_dir: Path | None = None,
    database_path: Path | None = None,
) -> dict[str, Any]:
    downloads_dir = downloads_dir or DOWNLOADS_DIR
    database_path = database_path or DATABASE_PATH
    initialize_database(database_path)
    norm_type = normalize_case_type(case_type) if case_type else ""
    with connect_database(database_path) as connection:
        notice_row = connection.execute(
            """SELECT * FROM notices
               WHERE account_id = ? AND notice_id = ?
                 AND (? = '' OR case_type = ?)
               LIMIT 1""",
            (account_id, notice_id, norm_type, norm_type),
        ).fetchone()
        if not notice_row:
            notice_row = connection.execute(
                """SELECT * FROM notices WHERE account_id = ? AND notice_id = ? LIMIT 1""",
                (account_id, notice_id),
            ).fetchone()

        doc_rows = [
            dict(r)
            for r in connection.execute(
                """SELECT document_id, filename, file_path, document_type, case_type
                   FROM documents
                   WHERE account_id = ? AND notice_id = ?
                     AND (? = '' OR case_type = ?)
                     AND lower(filename) LIKE '%.pdf'
                   ORDER BY document_type, filename""",
                (account_id, notice_id, norm_type, norm_type),
            ).fetchall()
        ]

    # Read summary CSV for rich yellow banner & metadata
    banner_info: dict[str, str] = {}
    summary_path = downloads_dir / account_id / f"gst_notices_orders_{account_id}.csv"
    if summary_path.is_file():
        try:
            with summary_path.open("r", encoding="utf-8-sig") as source:
                for row in csv.DictReader(source):
                    if row.get("Notice_Demand_Order_Id", "").strip() == notice_id:
                        banner_info = row
                        break
        except Exception:
            pass

    # Locate physical case folder on disk
    case_folder: Path | None = None
    account_dir = downloads_dir / account_id
    if account_dir.is_dir():
        for candidate in account_dir.glob(f"*/*{notice_id}*"):
            if candidate.is_dir():
                case_folder = candidate
                break

    if case_folder and (case_folder / "banner.json").is_file():
        try:
            with (case_folder / "banner.json").open("r", encoding="utf-8") as bf:
                banner_info.update(json.load(bf))
        except Exception:
            pass

    # Read tab_data CSV tables
    tab_data_tables: list[dict[str, Any]] = []
    pre_deposit_info: dict[str, str] | None = None
    orders_table_info: list[dict[str, str]] = []

    if case_folder and (case_folder / "tab_data").is_dir():
        for csv_file in sorted((case_folder / "tab_data").glob("*.csv")):
            try:
                with csv_file.open("r", encoding="utf-8-sig") as source:
                    reader = csv.DictReader(source)
                    rows = [dict(row) for row in reader]
                    tab_data_tables.append({
                        "table_name": csv_file.stem,
                        "headers": reader.fieldnames or [],
                        "rows": rows[:50],
                    })
                    if csv_file.stem == "APPLICATIONS":
                        for row in rows:
                            total_amt = row.get("Total (₹)") or row.get("Total") or row.get("total") or ""
                            has_predep = (
                                row.get("Nature of Pre-deposit")
                                or row.get("% Pre-deposit(as declared by Taxpayer)")
                                or row.get("% Pre-deposit")
                                or ("APL" in row.get("Form", "") and total_amt)
                            )
                            if has_predep and not pre_deposit_info:
                                pre_deposit_info = {
                                    "nature": row.get("Nature of Pre-deposit") or "Tax/Cess",
                                    "percent": row.get("% Pre-deposit(as declared by Taxpayer)") or row.get("% Pre-deposit") or "10",
                                    "total": total_amt,
                                    "cgst": row.get("CGST") or "0",
                                    "sgst": row.get("SGST") or "0",
                                    "igst": row.get("IGST") or "0",
                                }
                    elif csv_file.stem == "ORDERS":
                        orders_table_info.extend(rows)
            except Exception:
                pass

    resolved_case_type = (
        case_type
        or (notice_row["case_type"] if notice_row else "")
        or banner_info.get("Type", "")
    )

    # Persist banner status back to DB so notice cards always show current status
    _banner_status = (banner_info.get("Status") or "").strip()
    if _banner_status and (not notice_row or not (notice_row["case_status"] or "").strip()):
        try:
            with sqlite3.connect(database_path) as _sc:
                _sc.execute(
                    "UPDATE notices SET case_status = ? WHERE account_id = ? AND notice_id = ?",
                    (_banner_status, account_id, notice_id),
                )
        except Exception:
            pass

    # Format documents with sizes and URLs
    docs_payload: list[dict[str, Any]] = []
    for d in doc_rows:
        file_path = BASE_DIR / d["file_path"]
        sz = file_path.stat().st_size if file_path.is_file() else 0
        sz_formatted = f"{round(sz / 1024, 1)} KB" if sz < 1024 * 1024 else f"{round(sz / (1024 * 1024), 2)} MB"
        docs_payload.append({
            "document_id": d["document_id"],
            "filename": d["filename"],
            "document_type": d["document_type"],
            "file_size": sz_formatted,
            "download_url": f"/api/download-pdf?document_id={d['document_id']}&account={account_id}&notice={notice_id}&case_type={resolved_case_type}",
            "preview_url": f"/api/download-pdf?document_id={d['document_id']}&account={account_id}&notice={notice_id}&case_type={resolved_case_type}",
            "relative_path": d["file_path"],
        })

    # Group documents into statutory lifecycle stages
    origin_docs = [
        d for d in docs_payload
        if any(k in d["filename"].upper() for k in ("DRC07", "DRC_07", "DEMAND", "SCN", "DRC01", "DRC_01", "FINAL_SIGN", "ADT01", "ASMT10"))
    ]
    app_docs = [
        d for d in docs_payload
        if d not in origin_docs
        and any(k in d["filename"].upper() or k in d["document_type"].upper() for k in ("APL-01", "APL_01", "ANNEXURE", "LETTER", "CONDONATION", "REPLY", "REPLIES", "APPLICATIONS"))
    ]
    order_docs = [
        d for d in docs_payload
        if d not in origin_docs and d not in app_docs
        and any(k in d["filename"].upper() or k in d["document_type"].upper() for k in ("ORDER", "ORDERS", "APL-02", "APL_02", "ADMIT"))
    ]
    remaining_docs = [
        d for d in docs_payload
        if d not in origin_docs and d not in app_docs and d not in order_docs
    ]

    timeline_stages: list[dict[str, Any]] = []
    is_appeal = "APPEAL" in resolved_case_type.upper()

    # Stage 1: Demand Order / Notice Origin
    if origin_docs or is_appeal:
        origin_date = banner_info.get("Date_of_Issuance") or (notice_row["issue_date"] if notice_row else "")
        for od in origin_docs:
            m = re.search(r"(\d{4})(\d{2})(\d{2})", od["filename"])
            if m:
                origin_date = f"{m.group(3)}/{m.group(2)}/{m.group(1)}"
                break
        timeline_stages.append({
            "stage_id": "origin",
            "title": "Demand Order (Under Appeal)" if is_appeal else "Notice / Demand Order Issued",
            "date": origin_date or "Originating Order",
            "badge": "Form DRC-07" if is_appeal else "Notice Issued",
            "category": "origin",
            "status": "Issued",
            "description": "Original Assessment Order issued creating tax demand." if is_appeal else "Show cause notice or demand order issued by the GST department.",
            "documents": origin_docs,
        })

    # Stage 2: Application / Reply
    if app_docs or pre_deposit_info or is_appeal:
        app_date = banner_info.get("Date_of_Application") or banner_info.get("Date_of_Issuance") or ""
        app_desc = "Taxpayer filed legal submissions on portal."
        if is_appeal:
            app_desc = "Appeal memorandum filed before the Appellate Authority."
            if pre_deposit_info and pre_deposit_info.get("total"):
                try:
                    tot_num = int(float(pre_deposit_info["total"]))
                    app_desc += f" Statutory Pre-deposit declared: ₹{tot_num:,} ({pre_deposit_info.get('percent', '10')}%)."
                except ValueError:
                    app_desc += f" Statutory Pre-deposit: ₹{pre_deposit_info['total']}."
        timeline_stages.append({
            "stage_id": "application",
            "title": "Appeal Application Filed" if is_appeal else "Reply / Application Submitted",
            "date": app_date or "Filed on Portal",
            "badge": "Form GST APL-01" if is_appeal else "Submissions",
            "category": "application",
            "status": "Submitted",
            "description": app_desc,
            "documents": app_docs,
        })

    # Stage 3: Adjudication / Final Order
    order_date = ""
    order_cat = ""
    officer_name = ""
    if orders_table_info:
        first_order = orders_table_info[0]
        order_date = first_order.get("Date of Order") or first_order.get("Date_of_Order") or ""
        order_cat = first_order.get("Order Category") or first_order.get("Order_Category") or ""
        officer_name = first_order.get("Passed By") or first_order.get("Passed_By") or ""
    if not order_date and notice_row:
        order_date = notice_row["issue_date"]
    if not order_cat and notice_row:
        order_cat = notice_row["case_status"]

    order_desc = f"Order Category: {order_cat or 'Adjudication Order'}."
    if officer_name:
        order_desc += f" Passed By: {officer_name}."

    timeline_stages.append({
        "stage_id": "order",
        "title": "Appeal Admission Order" if is_appeal else "Final Order / Adjudication",
        "date": order_date or "Recorded",
        "badge": order_cat or "Order Passed",
        "category": "order",
        "status": "Admitted" if "ADMIT" in (order_cat or "").upper() else "Active",
        "description": order_desc,
        "documents": order_docs,
    })

    if remaining_docs:
        timeline_stages.append({
            "stage_id": "other",
            "title": "Additional Case Documents",
            "date": "Attached Files",
            "badge": f"{len(remaining_docs)} Document(s)",
            "category": "other",
            "status": "Attached",
            "description": "Additional supporting schedules, remand materials, or rectifications.",
            "documents": remaining_docs,
        })

    # Calculate statutory appeal limitation deadline (90 days from Order Date)
    deadline_info = None
    case_status_raw = banner_info.get("Status") or (notice_row["case_status"] if notice_row else "")
    closed_case, _, _ = is_case_closed_status(case_status_raw)
    if not closed_case and order_date:
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
            try:
                dt = datetime.strptime(order_date.strip(), fmt)
                limitation_date = dt + timedelta(days=90)
                days_left = (limitation_date.date() - datetime.now().date()).days
                deadline_info = {
                    "limitation_date": limitation_date.strftime("%d/%m/%Y"),
                    "days_remaining": days_left,
                    "is_expired": days_left < 0,
                    "statutory_section": "Section 107 (Appeals to Appellate Authority - 90 Days)",
                }
                break
            except Exception:
                pass

    journey = build_statutory_case_journey(
        account_id=account_id,
        notice_id=notice_id,
        resolved_case_type=resolved_case_type,
        case_folder=case_folder,
        banner_info=banner_info,
        notice_row=notice_row,
        docs_payload=docs_payload,
        tab_data_tables=tab_data_tables,
        downloads_dir=downloads_dir,
        database_path=database_path,
        order_date_fallback=order_date,
        pre_deposit_info=pre_deposit_info,
    )

    return {
        "account_id": account_id,
        "notice_id": notice_id,
        "case_type": resolved_case_type,
        "case_id": banner_info.get("Case_ID", "") or (notice_row["notice_id"] if notice_row else ""),
        "gstin": banner_info.get("Additional_Banner_GSTIN_UIN") or banner_info.get("GSTIN") or "",
        "legal_name": banner_info.get("Additional_Banner_Legal_Name_Trade_Name", ""),
        "officer": officer_name or banner_info.get("Additional_Banner_Appeal_Assigned_to", ""),
        "tax_periods": banner_info.get("Tax_Periods") or banner_info.get("Additional_Banner_Tax_Periods_s", ""),
        "issue_date": banner_info.get("Date_of_Issuance") or (notice_row["issue_date"] if notice_row else ""),
        "due_date": banner_info.get("Due_Date") or (notice_row["due_date"] if notice_row else ""),
        "case_status": banner_info.get("Status") or (notice_row["case_status"] if notice_row else ""),
        "description": banner_info.get("Description") or (notice_row["description"] if notice_row else ""),
        "pre_deposit": pre_deposit_info,
        "documents": docs_payload,
        "timeline": timeline_stages,
        "tab_tables": tab_data_tables,
        "deadline_info": deadline_info,
        "journey": journey,
        "case_events": [
            dict(r) for r in connection.execute(
                "SELECT event_type, field_name, old_value, new_value, created_at FROM case_events WHERE account_id = ? AND notice_id = ? ORDER BY id ASC",
                (account_id, notice_id),
            ).fetchall()
        ],
        "dossier_zip_url": f"/api/download-case-dossier?account={account_id}&notice={notice_id}&case_type={resolved_case_type}",
        "all_pdfs_zip_url": f"/api/download-pdf-folder?account={account_id}&notice={notice_id}&case_type={resolved_case_type}",
    }


def create_case_dossier_archive(
    account_id: str,
    notice_id: str,
    case_type: str = "",
    downloads_dir: Path | None = None,
    database_path: Path | None = None,
    archive_dir: Path | None = None,
) -> tuple[Path, str]:
    downloads_dir = downloads_dir or DOWNLOADS_DIR
    database_path = database_path or DATABASE_PATH
    initialize_database(database_path)
    timeline_data = get_case_timeline_data(
        account_id, notice_id, case_type, downloads_dir, database_path
    )
    resolved_type = timeline_data.get("case_type") or case_type or "Case"

    downloads_root = downloads_dir.resolve()
    account_folder = downloads_root / account_id
    case_folder: Path | None = None
    if account_folder.is_dir():
        for candidate in account_folder.glob(f"*/*{notice_id}*"):
            if candidate.is_dir():
                case_folder = candidate
                break

    pdf_files: list[tuple[Path, str]] = []
    for doc in timeline_data.get("documents", []):
        file_path = (BASE_DIR / doc["relative_path"]).resolve()
        if not file_path.is_file():
            continue
        rel_in_case = (
            file_path.relative_to(case_folder).as_posix()
            if case_folder and file_path.is_relative_to(case_folder)
            else f"{doc.get('document_type', 'DOCS')}/{file_path.name}"
        )
        pdf_files.append((file_path, rel_in_case))

    if not pdf_files:
        raise FileNotFoundError("No indexed PDF files found for this case.")

    archive_dir = archive_dir or APP_DATA_DIR / "archives"
    archive_dir.mkdir(parents=True, exist_ok=True)
    safe_name = re.sub(
        r"[^A-Za-z0-9_.-]+", "_", f"{account_id}_{notice_id}_{resolved_type}_PDFs"
    ).strip("._")
    descriptor, archive_path = tempfile.mkstemp(
        prefix=f"{safe_name}_", suffix=".zip", dir=archive_dir
    )
    os.close(descriptor)
    try:
        with zipfile.ZipFile(
            archive_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as archive:
            for file_path, arcname in pdf_files:
                archive.write(file_path, arcname=arcname)
    except Exception:
        os.remove(archive_path)
        raise
    return Path(archive_path), f"{safe_name}.zip"


@app.get("/api/case-timeline")
def api_case_timeline(
    account: str,
    notice: str,
    case_type: str = "",
) -> dict[str, Any]:
    return get_case_timeline_data(account.strip(), notice.strip(), case_type.strip())


def get_compliance_journey_data(
    account: str = "",
    q: str = "",
    downloads_dir: Path | None = None,
    database_path: Path | None = None,
) -> dict[str, Any]:
    downloads_dir = downloads_dir or DOWNLOADS_DIR
    database_path = database_path or DATABASE_PATH
    today = date.today()

    case_map: dict[tuple[str, str], dict[str, str]] = {}
    case_status_by_id: dict[tuple[str, str], str] = {}
    db_rows: list[tuple[str, ...]] = []
    if database_path.is_file():
        try:
            with sqlite3.connect(database_path) as conn:
                for row in conn.execute(
                    "SELECT account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, description FROM notices"
                ):
                    acc, nid, ctype, cid, isd, dud, cstatus, desc = row
                    case_map[(acc, nid)] = {
                        "case_id": cid or nid,
                        "case_type": ctype,
                        "issue_date": isd,
                        "due_date": dud,
                        "case_status": cstatus,
                        "description": desc,
                    }
                    db_rows.append(row)
                    cstat = (cstatus or "").strip()
                    if cstat:
                        case_status_by_id[(acc, nid)] = cstat
                        if cid:
                            existing = case_status_by_id.get((acc, cid), "")
                            if is_case_closed_status(cstat)[0] or not existing:
                                case_status_by_id[(acc, cid)] = cstat
        except Exception:
            pass

    def resolve_effective_status(acc: str, ref_id: str, case_id_val: str, fallback_stat: str = "") -> tuple[bool, str, str]:
        stat = case_status_by_id.get((acc, ref_id)) or ""
        closed, ctype, ctitle = is_case_closed_status(stat)
        if closed:
            return True, ctype, ctitle
        stat = case_status_by_id.get((acc, case_id_val)) or ""
        closed, ctype, ctitle = is_case_closed_status(stat)
        if closed:
            return True, ctype, ctitle
        return is_case_closed_status(fallback_stat)

    journey_intimations: list[dict[str, Any]] = []
    journey_notices: list[dict[str, Any]] = []
    journey_orders: list[dict[str, Any]] = []
    seen_intimations: set[tuple[str, str]] = set()
    seen_notices: set[tuple[str, str]] = set()
    seen_orders: set[tuple[str, str]] = set()

    account_filter = account.strip().lower()
    search_q = q.strip().lower()

    dates_cache: dict[str, dict[str, dict[str, str]]] = {}

    def get_dates_row(acc: str, nid: str) -> dict[str, str]:
        if acc not in dates_cache:
            d_map: dict[str, dict[str, str]] = {}
            for fname in (f"gst_notices_orders_dates_{acc}.csv", f"gst_notices_orders_{acc}.csv"):
                f = downloads_dir / acc / fname
                if f.is_file():
                    try:
                        with f.open("r", encoding="utf-8-sig") as fp:
                            for r in csv.DictReader(fp):
                                item_id = (r.get("Notice_Demand_Order_Id") or "").strip()
                                cid = (r.get("Case_ID") or "").strip()
                                for k in (item_id, cid):
                                    if not k:
                                        continue
                                    if k not in d_map:
                                        d_map[k] = r
                                    else:
                                        ex_tp = (
                                            d_map[k].get("Tax_Periods")
                                            or d_map[k].get("Additional_Banner_Tax_Periods_s")
                                            or ""
                                        ).strip()
                                        new_tp = (
                                            r.get("Tax_Periods")
                                            or r.get("Additional_Banner_Tax_Periods_s")
                                            or ""
                                        ).strip()
                                        if not ex_tp and new_tp:
                                            d_map[k] = r
                    except Exception:
                        pass
            dates_cache[acc] = d_map
        return dates_cache[acc].get(nid, {})

    def resolve_tax_period(acc: str, *keys: str) -> str:
        for k in keys:
            if not k:
                continue
            row = get_dates_row(acc, k)
            tp = (
                row.get("Tax_Periods")
                or row.get("Additional_Banner_Tax_Periods_s")
                or row.get("Additional_Banner_Tax_Period_s")
                or ""
            ).strip()
            if tp:
                return tp
        return ""

    def find_pdf_url(acc_dir: Path, folder_nid: str, folder_ctype: str, subfolder: str) -> tuple[str, str]:
        case_folder = acc_dir / folder_ctype / f"{folder_nid}__{folder_ctype}"
        if not case_folder.is_dir():
            for cand in acc_dir.rglob(f"{folder_nid}*"):
                if cand.is_dir() and "tab_data" not in cand.name:
                    case_folder = cand
                    break
        if case_folder.is_dir():
            target = case_folder / subfolder
            if target.is_dir():
                for p in target.glob("*.pdf"):
                    return f"/api/download-pdf?path={p.relative_to(BASE_DIR).as_posix()}", p.name
            for p in case_folder.rglob("*.pdf"):
                if subfolder.lower() in str(p).lower():
                    return f"/api/download-pdf?path={p.relative_to(BASE_DIR).as_posix()}", p.name
            for p in case_folder.rglob("*.pdf"):
                return f"/api/download-pdf?path={p.relative_to(BASE_DIR).as_posix()}", p.name
        return "", ""

    if downloads_dir.is_dir():
        for acc_dir in sorted(downloads_dir.iterdir()):
            if not acc_dir.is_dir():
                continue
            acc_id = acc_dir.name
            if account_filter and acc_id.lower() != account_filter:
                continue

            for tab_dir in acc_dir.rglob("tab_data"):
                parent_folder = tab_dir.parent
                folder_name = parent_folder.name
                folder_nid = folder_name.split("__")[0] if "__" in folder_name else folder_name
                folder_ctype = folder_name.split("__")[1] if "__" in folder_name else parent_folder.parent.name
                cid = case_map.get((acc_id, folder_nid), {}).get("case_id", folder_nid)

                if (parent_folder / "banner.json").is_file():
                    try:
                        with (parent_folder / "banner.json").open("r", encoding="utf-8") as bf:
                            bstat = (json.load(bf).get("Status") or "").strip()
                            if bstat:
                                case_status_by_id[(acc_id, folder_nid)] = bstat
                                if cid:
                                    existing = case_status_by_id.get((acc_id, cid), "")
                                    if is_case_closed_status(bstat)[0] or not existing:
                                        case_status_by_id[(acc_id, cid)] = bstat
                    except Exception:
                        pass

                # Scan REPLIES.csv
                replies_lookup: dict[str, dict[str, str]] = {}
                replies_csv = tab_dir / "REPLIES.csv"
                if replies_csv.is_file():
                    try:
                        with replies_csv.open("r", encoding="utf-8-sig") as f:
                            for r in csv.DictReader(f):
                                rep_against = (
                                    r.get("Reply filed Against")
                                    or r.get("Reply against Notice Reference Number")
                                    or folder_nid
                                ).strip()
                                rep_date = (r.get("Reply Date") or "").strip()
                                rep_ref = (r.get("Reply Reference Number") or r.get("Type") or "").strip()
                                rep_docs = (r.get("Attachments") or r.get("Document") or "").strip()
                                if rep_against:
                                    replies_lookup[rep_against] = {
                                        "reply_date": rep_date,
                                        "reply_ref": rep_ref,
                                        "reply_docs": rep_docs,
                                    }
                    except Exception:
                        pass

                # Scan INTIMATIONS.csv and ACK._INTIMATION.csv
                for int_csv in tab_dir.glob("*INTIMATION*.csv"):
                    try:
                        with int_csv.open("r", encoding="utf-8-sig") as f:
                            for r in csv.DictReader(f):
                                ref = (
                                    r.get("Reference Number")
                                    or r.get("Notice Reference Number")
                                    or folder_nid
                                ).strip()
                                itype = (r.get("Type") or "Intimation").strip()
                                if not itype or itype.lower() == "no records found" or not ref:
                                    continue
                                if (acc_id, ref) in seen_intimations:
                                    continue
                                seen_intimations.add((acc_id, ref))

                                iss_d = clean_single_date(r.get("Issue Date") or r.get("Date") or "")
                                due_d = clean_single_date(
                                    r.get("Due Date to Reply")
                                    or r.get("Due Date to Reply/PH")
                                    or r.get("Due Date")
                                    or ""
                                )
                                sec = (r.get("Section Number") or r.get("Section") or "").strip()

                                rep_info = replies_lookup.get(ref, {})
                                rep_d = clean_single_date(rep_info.get("reply_date", ""))

                                intimation_cid = (
                                    case_map.get((acc_id, ref), {}).get("case_id")
                                    or case_map.get((acc_id, folder_nid), {}).get("case_id")
                                    or folder_nid
                                )

                                c_info = case_map.get((acc_id, ref), {}) or case_map.get((acc_id, folder_nid), {})
                                c_status = c_info.get("case_status", "")

                                int_closed, int_ctype, int_ctitle = resolve_effective_status(acc_id, ref, intimation_cid, c_status)
                                if not int_closed:
                                    int_closed, int_ctype, int_ctitle = is_case_closed_status(itype)

                                days_left = None
                                badge_class = "info"
                                badge_text = "Intimation Issued"
                                status_str = "Active"

                                if int_closed:
                                    badge_class = "success" if int_ctype in ("dropped", "withdrawn") else "neutral"
                                    badge_text = int_ctitle
                                    status_str = "Dropped" if int_ctype == "dropped" else int_ctitle
                                elif "DROP" in c_status.upper():
                                    int_closed = True
                                    int_ctype = "dropped"
                                    int_ctitle = "Proceedings Dropped"
                                    badge_class = "success"
                                    badge_text = "Proceedings Dropped"
                                    status_str = "Dropped"
                                elif "ACK" in itype.upper() or "ACK" in c_status.upper():
                                    badge_class = "success"
                                    badge_text = "Acknowledged / Paid"
                                    status_str = "Settled"
                                elif rep_d:
                                    badge_class = "success"
                                    badge_text = f"Replied on {rep_d}"
                                    status_str = "Replied"
                                else:
                                    if due_d and due_d != "As Applicable*":
                                        dt = parse_date_str(due_d)
                                        if dt:
                                            days_left = (dt - today).days
                                            if days_left < 0:
                                                badge_class = "danger"
                                                badge_text = f"Overdue ({abs(days_left)}d)"
                                                status_str = "Overdue"
                                            elif days_left <= 3:
                                                badge_class = "danger"
                                                badge_text = f"Urgent: {days_left}d left"
                                                status_str = "Urgent"
                                            elif days_left <= 7:
                                                badge_class = "warning"
                                                badge_text = f"Due in {days_left}d"
                                                status_str = "Upcoming"
                                            else:
                                                badge_class = "info"
                                                badge_text = f"{days_left}d left"
                                                status_str = "Active"

                                pdf_url, pdf_name = find_pdf_url(acc_dir, folder_nid, folder_ctype, "INTIMATIONS")
                                if not pdf_url:
                                    pdf_url, pdf_name = find_pdf_url(acc_dir, folder_nid, folder_ctype, "ACK")
                                if not pdf_url:
                                    pdf_url, pdf_name = find_pdf_url(acc_dir, folder_nid, folder_ctype, "NOTICES")

                                int_tax_period = resolve_tax_period(acc_id, ref, folder_nid, intimation_cid)

                                journey_intimations.append({
                                    "account_id": acc_id,
                                    "case_id": intimation_cid,
                                    "intimation_id": ref,
                                    "case_type": folder_ctype,
                                    "intimation_type": f"{itype} (Sec {sec})" if sec else itype,
                                    "section": sec,
                                    "tax_period": int_tax_period,
                                    "issue_date": iss_d or "-",
                                    "due_date": due_d or "As Applicable*",
                                    "reply_date": rep_d or "-",
                                    "days_left": days_left,
                                    "status": status_str,
                                    "badge_class": badge_class,
                                    "badge_text": badge_text,
                                    "is_closed": int_closed,
                                    "closure_type": int_ctype,
                                    "closure_title": int_ctitle,
                                    "pdf_url": pdf_url,
                                    "pdf_name": pdf_name,
                                })
                    except Exception:
                        pass

                # Scan NOTICES.csv
                notices_csv = tab_dir / "NOTICES.csv"
                if notices_csv.is_file():
                    try:
                        with notices_csv.open("r", encoding="utf-8-sig") as f:
                            for r in csv.DictReader(f):
                                ref = (
                                    r.get("Reference Number")
                                    or r.get("Notice Reference Number")
                                    or folder_nid
                                )
                                if not ref or (acc_id, ref) in seen_notices:
                                    continue
                                seen_notices.add((acc_id, ref))

                                ntype = (r.get("Type") or r.get("Notice Type") or "Notice").strip()
                                sec = (r.get("Section") or "").strip()
                                issue_d = clean_single_date(r.get("Issue Date") or r.get("Notice Issue Date") or "")
                                due_d = clean_single_date(
                                    r.get("Due Date to Reply/PH")
                                    or r.get("Due Date to Reply / PH")
                                    or r.get("Due Date To Respond")
                                    or ""
                                )

                                rep_info = replies_lookup.get(ref, {})
                                rep_d = clean_single_date(rep_info.get("reply_date", ""))
                                rep_ref = rep_info.get("reply_ref", "")

                                notice_cid = (
                                    case_map.get((acc_id, ref), {}).get("case_id")
                                    or case_map.get((acc_id, folder_nid), {}).get("case_id")
                                    or folder_nid
                                )

                                not_closed, not_ctype, not_ctitle = resolve_effective_status(acc_id, ref, notice_cid, ntype)
                                if not not_closed:
                                    not_closed, not_ctype, not_ctitle = is_case_closed_status(ntype)

                                days_left = None
                                badge_class = "info"
                                badge_text = "Pending Reply"

                                if not_closed:
                                    badge_class = "success" if not_ctype in ("dropped", "withdrawn") else "neutral"
                                    badge_text = not_ctitle
                                    status_str = "Dropped" if not_ctype == "dropped" else not_ctitle
                                elif rep_d:
                                    badge_class = "success"
                                    badge_text = f"Replied on {rep_d}"
                                    status_str = "Replied"
                                else:
                                    status_str = "Pending"
                                    if due_d and due_d != "As Applicable*":
                                        dt = parse_date_str(due_d)
                                        if dt:
                                            days_left = (dt - today).days
                                            if days_left < 0:
                                                badge_class = "danger"
                                                badge_text = f"Overdue ({abs(days_left)}d)"
                                                status_str = "Overdue"
                                            elif days_left <= 3:
                                                badge_class = "danger"
                                                badge_text = f"Urgent: {days_left}d left"
                                                status_str = "Urgent"
                                            elif days_left <= 7:
                                                badge_class = "warning"
                                                badge_text = f"Due in {days_left}d"
                                                status_str = "Upcoming"
                                            else:
                                                badge_class = "info"
                                                badge_text = f"{days_left}d left"
                                                status_str = "Active"

                                pdf_url, pdf_name = find_pdf_url(acc_dir, folder_nid, folder_ctype, "NOTICES")

                                not_tax_period = resolve_tax_period(acc_id, ref, folder_nid, notice_cid)

                                journey_notices.append({
                                    "account_id": acc_id,
                                    "case_id": notice_cid,
                                    "notice_id": ref,
                                    "case_type": folder_ctype,
                                    "notice_type": f"{ntype} (Sec {sec})" if sec else ntype,
                                    "section": sec,
                                    "tax_period": not_tax_period,
                                    "issue_date": issue_d,
                                    "due_date": due_d or "As Applicable*",
                                    "reply_date": rep_d or "-",
                                    "reply_ref": rep_ref,
                                    "days_left": days_left,
                                    "status": status_str,
                                    "badge_class": badge_class,
                                    "badge_text": badge_text,
                                    "is_closed": not_closed,
                                    "closure_type": not_ctype,
                                    "closure_title": not_ctitle,
                                    "pdf_url": pdf_url,
                                    "pdf_name": pdf_name,
                                })
                    except Exception:
                        pass

                # Scan ORDERS.csv
                orders_csv = tab_dir / "ORDERS.csv"
                if orders_csv.is_file():
                    try:
                        with orders_csv.open("r", encoding="utf-8-sig") as f:
                            for r in csv.DictReader(f):
                                ord_no = (
                                    r.get("Order Number")
                                    or r.get("Order/Reference Number")
                                    or folder_nid
                                ).strip()
                                ord_type = (r.get("Type") or r.get("Order Category") or "Order").strip()
                                ord_date = clean_single_date(r.get("Order Date") or r.get("Date of Order") or "")

                                if not ord_no or ord_type.lower() == "no records found" or not ord_date:
                                    continue
                                if (acc_id, ord_no) in seen_orders:
                                    continue
                                seen_orders.add((acc_id, ord_no))

                                order_cid = (
                                    case_map.get((acc_id, ord_no), {}).get("case_id")
                                    or case_map.get((acc_id, folder_nid), {}).get("case_id")
                                    or folder_nid
                                )

                                ord_closed, ord_ctype, ord_ctitle = resolve_effective_status(acc_id, ord_no, order_cid, ord_type)
                                if not ord_closed:
                                    ord_closed, ord_ctype, ord_ctitle = is_case_closed_status(ord_type)

                                dt = parse_date_str(ord_date)
                                appeal_limit_str = "-"
                                condonation_str = "-"
                                days_left = None
                                badge_class = "info"
                                badge_text = "Order Passed"
                                status_str = "Active"

                                if ord_closed:
                                    badge_class = "success" if ord_ctype in ("dropped", "withdrawn") else "neutral"
                                    badge_text = ord_ctitle
                                    status_str = "Dropped" if ord_ctype == "dropped" else ord_ctitle
                                elif "DROP" in ord_type.upper():
                                    ord_closed = True
                                    ord_ctype = "dropped"
                                    ord_ctitle = "Proceedings Dropped"
                                    badge_class = "success"
                                    badge_text = "Proceedings Dropped"
                                    status_str = "Dropped"
                                elif "ADMIT" in ord_type.upper():
                                    badge_class = "info"
                                    badge_text = "Appeal Admitted"
                                    status_str = "Appeal Admitted"
                                elif dt:
                                    lim_dt = dt + timedelta(days=90)
                                    cond_dt = dt + timedelta(days=120)
                                    appeal_limit_str = lim_dt.strftime("%d/%m/%Y")
                                    condonation_str = cond_dt.strftime("%d/%m/%Y")
                                    days_left = (lim_dt - today).days

                                    if days_left < 0:
                                        if days_left >= -30:
                                            badge_class = "warning"
                                            badge_text = f"Condonation ({abs(days_left)}d past 90d)"
                                            status_str = "Condonable"
                                        else:
                                            badge_class = "danger"
                                            badge_text = f"Limitation Expired ({abs(days_left)}d ago)"
                                            status_str = "Expired"
                                    elif days_left <= 15:
                                        badge_class = "danger"
                                        badge_text = f"Urgent: {days_left}d left!"
                                        status_str = "Urgent"
                                    elif days_left <= 45:
                                        badge_class = "warning"
                                        badge_text = f"Appeal: {days_left}d left"
                                        status_str = "Limitation Period"
                                    else:
                                        badge_class = "info"
                                        badge_text = f"Appeal: {days_left}d left"
                                        status_str = "Limitation Period"

                                pdf_url, pdf_name = find_pdf_url(acc_dir, folder_nid, folder_ctype, "ORDERS")

                                ord_tax_period = resolve_tax_period(acc_id, ord_no, folder_nid, order_cid)

                                journey_orders.append({
                                    "account_id": acc_id,
                                    "case_id": order_cid,
                                    "order_id": ord_no,
                                    "case_type": folder_ctype,
                                    "order_type": ord_type,
                                    "tax_period": ord_tax_period,
                                    "order_date": ord_date,
                                    "appeal_due_date": appeal_limit_str,
                                    "condonation_due_date": condonation_str,
                                    "days_left": days_left,
                                    "status": status_str,
                                    "badge_class": badge_class,
                                    "badge_text": badge_text,
                                    "is_closed": ord_closed,
                                    "closure_type": ord_ctype,
                                    "closure_title": ord_ctitle,
                                    "pdf_url": pdf_url,
                                    "pdf_name": pdf_name,
                                })
                    except Exception:
                        pass

    # Fallback from SQLite notices & dates csv
    for row in db_rows:
        acc, nid, ctype, cid, isd, dud, cstatus, desc = row
        if account_filter and acc.lower() != account_filter:
            continue
        d_row = get_dates_row(acc, nid)
        is_intimation = (
            "intimat" in cstatus.lower()
            or "intimat" in desc.lower()
            or "drc-01a" in desc.lower()
            or "drc01a" in desc.lower()
            or "asmt-10" in desc.lower()
            or "asmt10" in desc.lower()
            or "acknowledgement" in desc.lower()
            or "voluntary payment" in ctype.lower()
        )
        is_order = (
            (
                "order" in cstatus.lower()
                or "order" in desc.lower()
                or "drc-07" in desc.lower()
                or "drc07" in desc.lower()
                or "admit" in cstatus.lower()
                or "reject" in cstatus.lower()
                or ("drop" in cstatus.lower() and not is_intimation)
            )
            and not is_intimation
        )

        fb_closed, fb_ctype, fb_ctitle = resolve_effective_status(acc, nid, cid or nid, cstatus)
        if not fb_closed:
            fb_closed, fb_ctype, fb_ctitle = is_case_closed_status(desc)

        if is_intimation:
            if (acc, nid) not in seen_intimations and (acc, nid) not in seen_notices and (acc, nid) not in seen_orders:
                seen_intimations.add((acc, nid))
                iss_d = clean_single_date(
                    d_row.get("REPORT_Report_Issue_Date")
                    or isd
                    or d_row.get("NOTICES_Issue_Date")
                    or ""
                )
                due_d = clean_single_date(
                    d_row.get("REPORT_Due_Date_for_Reply")
                    or d_row.get("NOTICES_Due_Date_to_Reply_PH")
                    or dud
                    or ""
                )
                rep_d = clean_single_date(
                    d_row.get("REPLIES_Reply_Date")
                    or ""
                )
                days_left = None
                badge_class = "info"
                badge_text = cstatus or "Intimation Issued"
                status_str = "Active"

                if fb_closed:
                    badge_class = "success" if fb_ctype in ("dropped", "withdrawn") else "neutral"
                    badge_text = fb_ctitle
                    status_str = "Dropped" if fb_ctype == "dropped" else fb_ctitle
                elif "DROP" in cstatus.upper():
                    fb_closed = True
                    fb_ctype = "dropped"
                    fb_ctitle = "Proceedings Dropped"
                    badge_class = "success"
                    badge_text = "Proceedings Dropped"
                    status_str = "Dropped"
                elif "ACK" in cstatus.upper() or "ACK" in desc.upper():
                    badge_class = "success"
                    badge_text = "Acknowledged / Paid"
                    status_str = "Settled"
                elif rep_d:
                    badge_class = "success"
                    badge_text = f"Replied on {rep_d}"
                    status_str = "Replied"
                elif due_d and due_d != "As Applicable*":
                    dt = parse_date_str(due_d)
                    if dt:
                        days_left = (dt - today).days
                        if days_left < 0:
                            badge_class = "danger"
                            badge_text = f"Overdue ({abs(days_left)}d)"
                            status_str = "Overdue"
                        elif days_left <= 3:
                            badge_class = "danger"
                            badge_text = f"Urgent: {days_left}d left"
                            status_str = "Urgent"
                        elif days_left <= 7:
                            badge_class = "warning"
                            badge_text = f"Due in {days_left}d"
                            status_str = "Upcoming"
                        else:
                            badge_class = "info"
                            badge_text = f"{days_left}d left"
                            status_str = "Active"

                pdf_url, pdf_name = find_pdf_url(downloads_dir / acc, nid, ctype, "INTIMATIONS")
                if not pdf_url:
                    pdf_url, pdf_name = find_pdf_url(downloads_dir / acc, nid, ctype, "ACK")
                if not pdf_url:
                    pdf_url, pdf_name = find_pdf_url(downloads_dir / acc, nid, ctype, "NOTICES")

                fb_int_tp = resolve_tax_period(acc, nid, cid)

                journey_intimations.append({
                    "account_id": acc,
                    "case_id": cid or nid,
                    "intimation_id": nid,
                    "case_type": ctype,
                    "intimation_type": desc or "Intimation",
                    "section": "",
                    "tax_period": fb_int_tp,
                    "issue_date": iss_d or "-",
                    "due_date": due_d or "As Applicable*",
                    "reply_date": rep_d or "-",
                    "days_left": days_left,
                    "status": status_str,
                    "badge_class": badge_class,
                    "badge_text": badge_text,
                    "is_closed": fb_closed,
                    "closure_type": fb_ctype,
                    "closure_title": fb_ctitle,
                    "pdf_url": pdf_url,
                    "pdf_name": pdf_name,
                })
        elif is_order:
            if (acc, nid) not in seen_orders and (acc, nid) not in seen_notices and (acc, nid) not in seen_intimations:
                seen_orders.add((acc, nid))
                ord_date = clean_single_date(
                    d_row.get("ORDERS_Order_Date")
                    or d_row.get("ORDERS_Date_of_Order")
                    or isd
                    or ""
                )
                dt = parse_date_str(ord_date)
                appeal_limit_str = "-"
                condonation_str = "-"
                days_left = None
                badge_class = "info"
                badge_text = cstatus or "Order Passed"
                status_str = "Active"

                if fb_closed:
                    badge_class = "success" if fb_ctype in ("dropped", "withdrawn") else "neutral"
                    badge_text = fb_ctitle
                    status_str = "Dropped" if fb_ctype == "dropped" else fb_ctitle
                elif "DROP" in (cstatus or desc).upper():
                    fb_closed = True
                    fb_ctype = "dropped"
                    fb_ctitle = "Proceedings Dropped"
                    badge_class = "success"
                    badge_text = "Proceedings Dropped"
                    status_str = "Dropped"
                elif "ADMIT" in (cstatus or desc).upper():
                    badge_class = "info"
                    badge_text = "Appeal Admitted"
                    status_str = "Appeal Admitted"
                elif dt:
                    lim_dt = dt + timedelta(days=90)
                    cond_dt = dt + timedelta(days=120)
                    appeal_limit_str = lim_dt.strftime("%d/%m/%Y")
                    condonation_str = cond_dt.strftime("%d/%m/%Y")
                    days_left = (lim_dt - today).days
                    if days_left < 0:
                        if days_left >= -30:
                            badge_class = "warning"
                            badge_text = f"Condonation ({abs(days_left)}d past 90d)"
                            status_str = "Condonable"
                        else:
                            badge_class = "danger"
                            badge_text = f"Limitation Expired ({abs(days_left)}d ago)"
                            status_str = "Expired"
                    elif days_left <= 15:
                        badge_class = "danger"
                        badge_text = f"Urgent: {days_left}d left!"
                        status_str = "Urgent"
                    elif days_left <= 45:
                        badge_class = "warning"
                        badge_text = f"Appeal: {days_left}d left"
                        status_str = "Limitation Period"
                    else:
                        badge_class = "info"
                        badge_text = f"Appeal: {days_left}d left"
                        status_str = "Limitation Period"

                pdf_url, pdf_name = find_pdf_url(downloads_dir / acc, nid, ctype, "ORDERS")
                fb_ord_tp = resolve_tax_period(acc, nid, cid)
                journey_orders.append({
                    "account_id": acc,
                    "case_id": cid or nid,
                    "order_id": nid,
                    "case_type": ctype,
                    "order_type": desc or cstatus or "Order",
                    "tax_period": fb_ord_tp,
                    "order_date": ord_date or "-",
                    "appeal_due_date": appeal_limit_str,
                    "condonation_due_date": condonation_str,
                    "days_left": days_left,
                    "status": status_str,
                    "badge_class": badge_class,
                    "badge_text": badge_text,
                    "is_closed": fb_closed,
                    "closure_type": fb_ctype,
                    "closure_title": fb_ctitle,
                    "pdf_url": pdf_url,
                    "pdf_name": pdf_name,
                })
        else:
            if (acc, nid) not in seen_notices and (acc, nid) not in seen_orders and (acc, nid) not in seen_intimations:
                seen_notices.add((acc, nid))
                iss_d = clean_single_date(
                    d_row.get("REPORT_Report_Issue_Date")
                    or isd
                    or d_row.get("NOTICES_Issue_Date")
                    or d_row.get("NOTICES_Notice_Issue_Date")
                    or ""
                )
                due_d = clean_single_date(
                    d_row.get("REPORT_Due_Date_for_Reply")
                    or d_row.get("NOTICES_Due_Date_to_Reply_PH")
                    or d_row.get("NOTICES_Due_Date_to_Reply")
                    or d_row.get("NOTICES_Due_Date_To_Respond")
                    or dud
                    or ""
                )
                rep_d = clean_single_date(
                    d_row.get("REPLIES_Reply_Date")
                    or d_row.get("REPLIES_Reply_Date_Ph")
                    or ""
                )

                days_left = None
                badge_class = "info"
                badge_text = "Pending Reply"
                if fb_closed:
                    badge_class = "success" if fb_ctype in ("dropped", "withdrawn") else "neutral"
                    badge_text = fb_ctitle
                    status_str = "Dropped" if fb_ctype == "dropped" else fb_ctitle
                elif rep_d:
                    badge_class = "success"
                    badge_text = f"Replied on {rep_d}"
                    status_str = "Replied"
                else:
                    status_str = "Pending"
                    if due_d and due_d != "As Applicable*":
                        dt = parse_date_str(due_d)
                        if dt:
                            days_left = (dt - today).days
                            if days_left < 0:
                                badge_class = "danger"
                                badge_text = f"Overdue ({abs(days_left)}d)"
                                status_str = "Overdue"
                            elif days_left <= 3:
                                badge_class = "danger"
                                badge_text = f"Urgent: {days_left}d left"
                                status_str = "Urgent"
                            elif days_left <= 7:
                                badge_class = "warning"
                                badge_text = f"Due in {days_left}d"
                                status_str = "Upcoming"
                            else:
                                badge_class = "info"
                                badge_text = f"{days_left}d left"
                                status_str = "Active"

                pdf_url, pdf_name = find_pdf_url(downloads_dir / acc, nid, ctype, "NOTICES")
                fb_not_tp = resolve_tax_period(acc, nid, cid)
                journey_notices.append({
                    "account_id": acc,
                    "case_id": cid or nid,
                    "notice_id": nid,
                    "case_type": ctype,
                    "notice_type": desc or "Notice",
                    "section": "",
                    "tax_period": fb_not_tp,
                    "issue_date": iss_d or "-",
                    "due_date": due_d or "As Applicable*",
                    "reply_date": rep_d or "-",
                    "reply_ref": "",
                    "days_left": days_left,
                    "status": status_str,
                    "badge_class": badge_class,
                    "badge_text": badge_text,
                    "is_closed": fb_closed,
                    "closure_type": fb_ctype,
                    "closure_title": fb_ctitle,
                    "pdf_url": pdf_url,
                    "pdf_name": pdf_name,
                })

    def _sort_date(d_str: str) -> date:
        d = parse_date_str(d_str)
        return d or date.min

    journey_intimations.sort(key=lambda x: _sort_date(x["issue_date"]), reverse=True)
    journey_notices.sort(key=lambda x: _sort_date(x["issue_date"]), reverse=True)
    journey_orders.sort(key=lambda x: _sort_date(x["order_date"]), reverse=True)

    if search_q:
        journey_intimations = [
            i for i in journey_intimations
            if search_q in i["case_id"].lower()
            or search_q in i["intimation_id"].lower()
            or search_q in i["intimation_type"].lower()
            or search_q in i["account_id"].lower()
            or search_q in i.get("tax_period", "").lower()
        ]
        journey_notices = [
            n for n in journey_notices
            if search_q in n["case_id"].lower()
            or search_q in n["notice_id"].lower()
            or search_q in n["notice_type"].lower()
            or search_q in n["account_id"].lower()
            or search_q in n.get("tax_period", "").lower()
        ]
        journey_orders = [
            o for o in journey_orders
            if search_q in o["case_id"].lower()
            or search_q in o["order_id"].lower()
            or search_q in o["order_type"].lower()
            or search_q in o["account_id"].lower()
            or search_q in o.get("tax_period", "").lower()
        ]

    summary = {
        "total_intimations": len(journey_intimations),
        "settled_intimations": sum(
            1 for i in journey_intimations
            if i["status"] in ("Settled", "Replied", "Dropped", "Proceedings Dropped") or i.get("is_closed")
        ),
        "pending_intimations": sum(
            1 for i in journey_intimations
            if not i.get("is_closed") and i["status"] in ("Active", "Urgent", "Upcoming", "Overdue")
        ),
        "total_notices": len(journey_notices),
        "replied_notices": sum(1 for n in journey_notices if n["reply_date"] != "-"),
        "pending_notices": sum(1 for n in journey_notices if n["reply_date"] == "-" and not n.get("is_closed")),
        "total_orders": len(journey_orders),
        "active_appeals": sum(
            1 for o in journey_orders
            if not o.get("is_closed") and o.get("days_left") is not None and 0 <= o["days_left"] <= 90
        ),
        "active_notices": sum(1 for n in journey_notices if not n.get("is_closed")),
        "closed_notices": sum(1 for n in journey_notices if n.get("is_closed")),
        "active_orders": sum(1 for o in journey_orders if not o.get("is_closed")),
        "closed_orders": sum(1 for o in journey_orders if o.get("is_closed")),
        "active_intimations": sum(1 for i in journey_intimations if not i.get("is_closed")),
        "closed_intimations": sum(1 for i in journey_intimations if i.get("is_closed")),
        "total_closed_items": (
            sum(1 for n in journey_notices if n.get("is_closed"))
            + sum(1 for o in journey_orders if o.get("is_closed"))
            + sum(1 for i in journey_intimations if i.get("is_closed"))
        ),
    }

    return {
        "intimations": journey_intimations,
        "notices": journey_notices,
        "orders": journey_orders,
        "summary": summary,
    }


@app.get("/api/journey")
def api_journey(account: str = "", q: str = "") -> dict[str, Any]:
    return get_compliance_journey_data(
        account=account.strip(),
        q=q.strip(),
        downloads_dir=DOWNLOADS_DIR,
        database_path=DATABASE_PATH,
    )


@app.get("/api/download-case-dossier")
def api_download_case_dossier(
    account: str,
    notice: str,
    case_type: str = "",
) -> FileResponse:
    try:
        archive_path, archive_name = create_case_dossier_archive(
            account.strip(),
            notice.strip(),
            case_type.strip(),
        )
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return FileResponse(
        archive_path,
        media_type="application/zip",
        filename=archive_name,
        background=BackgroundTask(os.remove, archive_path),
    )


def _patch_uvicorn_reloader():
    try:
        from uvicorn.supervisors import statreload

        skip_dirs = {
            "downloads",
            "downloads_1",
            "down",
            "Data",
            ".venv",
            ".chrome_profile",
            "debug_screenshots",
            ".git",
            "__pycache__",
        }

        def _safe_iter_py_files(self):
            for reload_dir in self.config.reload_dirs:
                try:
                    for entry in os.scandir(reload_dir):
                        try:
                            if entry.is_file() and entry.name.endswith(".py"):
                                yield Path(entry.path).resolve()
                            elif entry.is_dir() and entry.name not in skip_dirs:
                                for root, dirs, files in os.walk(entry.path):
                                    dirs[:] = [d for d in dirs if d not in skip_dirs]
                                    for f in files:
                                        if f.endswith(".py"):
                                            yield Path(root, f).resolve()
                        except OSError:
                            continue
                except OSError:
                    continue

        statreload.StatReload.iter_py_files = _safe_iter_py_files
    except Exception:
        pass


if __name__ == "__main__":
    import uvicorn

    _patch_uvicorn_reloader()
    uvicorn.run("gst_dashboard:app", host="127.0.0.1", port=8765, reload=True)

