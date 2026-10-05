import sqlite3

import pytest
from fastapi import HTTPException

import main
import gst_dashboard
import gst_portal_worker


def test_job_progress_and_failure_keep_scan_totals(tmp_path):
    database_path = tmp_path / "portal-jobs.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as connection:
        connection.execute(
            """INSERT INTO portal_jobs(
                job_id, account_id, status, phase, message, started_at, updated_at
            ) VALUES ('job-1', 'account-1', 'queued', 'queued', '', 'start', 'start')"""
        )

    gst_portal_worker._report_progress(
        "job-1",
        {
            "phase": "scanning",
            "pages_read": 2,
            "notices_seen": 140,
            "processed": 3,
            "failed": 1,
            "message": "Read portal list page 2",
        },
        database_path=database_path,
    )
    gst_portal_worker._finish_job(
        "job-1",
        "failed",
        "Portal pagination could not be verified.",
        database_path=database_path,
    )

    with gst_dashboard.connect_database(database_path) as connection:
        job = connection.execute(
            "SELECT * FROM portal_jobs WHERE job_id = 'job-1'"
        ).fetchone()

    assert job["status"] == "failed"
    assert job["phase"] == "failed"
    assert job["pages_read"] == 2
    assert job["notices_seen"] == 140
    assert job["processed_cases"] == 3
    assert job["failed_cases"] == 1
    assert job["message"] == "Portal pagination could not be verified."
    assert job["finished_at"]


def test_failed_case_summary_deduplicates_manual_review_ids():
    result = {
        "new_ids": 24,
        "failed_cases": 1,
        "failed_notice_ids": [
            "ZD3306260176099 | Appeal",
            "ZD3306260176099 | Appeal",
        ],
    }

    message = gst_portal_worker._build_failed_case_message(result)

    assert message == (
        "Processed 24 new ID(s); 1 case(s) need review. "
        "Manual review: ZD3306260176099 | Appeal"
    )


def test_start_portal_job_rejects_unconfigured_account_without_launching_browser():
    with pytest.raises(HTTPException) as error:
        gst_portal_worker.start_portal_job("not-a-configured-account")

    assert error.value.status_code == 404
    assert not gst_portal_worker._job_lock.locked()


def test_folder_detector_marks_only_the_case_whose_folder_was_deleted(
    tmp_path, monkeypatch
):
    downloads = tmp_path / "downloads"
    existing = downloads / "SRS_Imp17" / "Appeal" / "ID-1__Appeal"
    existing.mkdir(parents=True)
    monkeypatch.setattr(main, "PDF_ROOT", str(downloads))
    monkeypatch.setattr(main, "USERNAME", "SRS_Imp17")

    missing = gst_portal_worker.missing_case_folder_identities(
        main,
        [
            {"notice_id": "ID-1", "case_type": "Appeal"},
            {"notice_id": "ID-2", "case_type": "Determination Of Tax MFY"},
        ],
    )

    assert missing == {("ID-2", "Determination Of Tax MFY")}


def test_initialize_adds_retry_counter_to_existing_job_table(tmp_path):
    database_path = tmp_path / "older-dashboard.sqlite3"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """CREATE TABLE portal_jobs (
                job_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                status TEXT NOT NULL,
                phase TEXT NOT NULL,
                message TEXT NOT NULL DEFAULT '',
                total_ids INTEGER NOT NULL DEFAULT 0,
                new_ids INTEGER NOT NULL DEFAULT 0,
                processed_cases INTEGER NOT NULL DEFAULT 0,
                total_cases INTEGER NOT NULL DEFAULT 0,
                failed_cases INTEGER NOT NULL DEFAULT 0,
                pages_read INTEGER NOT NULL DEFAULT 0,
                notices_seen INTEGER NOT NULL DEFAULT 0,
                current_notice_id TEXT NOT NULL DEFAULT '',
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT NOT NULL DEFAULT ''
            )"""
        )

    gst_dashboard.initialize_database(database_path)

    with gst_dashboard.connect_database(database_path) as connection:
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(portal_jobs)")
        }

    assert "retry_cases" in columns
