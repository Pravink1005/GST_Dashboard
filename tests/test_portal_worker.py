import csv
import sqlite3
from pathlib import Path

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


def test_finish_job_preserves_total_case_count(tmp_path):
    database_path = tmp_path / "portal-jobs.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as connection:
        connection.execute(
            """INSERT INTO portal_jobs(
                job_id, account_id, status, phase, message, started_at, updated_at
            ) VALUES ('job-2', 'account-2', 'queued', 'queued', '', 'start', 'start')"""
        )

    gst_portal_worker._finish_job(
        "job-2",
        "completed",
        "Finished.",
        result={
            "total_ids": 9,
            "new_ids": 3,
            "retry_cases": 1,
            "processed_cases": 2,
            "total_cases": 5,
            "failed_cases": 0,
        },
        database_path=database_path,
    )

    with gst_dashboard.connect_database(database_path) as connection:
        job = connection.execute(
            "SELECT total_cases, processed_cases, retry_cases FROM portal_jobs WHERE job_id = 'job-2'"
        ).fetchone()

    assert job["total_cases"] == 5
    assert job["processed_cases"] == 2
    assert job["retry_cases"] == 1


def test_unique_download_path_reuses_existing_valid_pdf(tmp_path):
    folder = tmp_path / "case"
    folder.mkdir()
    existing = folder / "file.pdf"
    existing.write_bytes(b"%PDF-1.4\n1234")

    reused = main.unique_download_path(str(folder), "file.pdf")

    assert reused == str(existing)


def test_complete_saved_case_artifacts_survive_temporary_portal_failure(tmp_path):
    pdf_path = tmp_path / "case.pdf"
    tab_path = tmp_path / "APPLICATIONS.csv"
    pdf_path.write_bytes(b"%PDF-1.4\nvalid")
    tab_path.write_text("Column\nvalue\n", encoding="utf-8")
    saved_row = {
        "PDF_Downloaded": "Yes",
        "PDF_Files": str(pdf_path),
        "Tab_CSV_Files": str(tab_path),
    }

    assert main.has_complete_saved_case_artifacts(saved_row)

    tab_path.unlink()

    assert not main.has_complete_saved_case_artifacts(saved_row)


def test_single_case_api_reports_complete_local_data_without_starting_job(
    tmp_path, monkeypatch
):
    downloads = tmp_path / "downloads"
    account_root = downloads / "AccountOne"
    pdf_path = account_root / "Appeal" / "ID-1__Appeal" / "ORDERS" / "order.pdf"
    tab_path = account_root / "Appeal" / "ID-1__Appeal" / "tab_data" / "ORDERS.csv"
    pdf_path.parent.mkdir(parents=True)
    tab_path.parent.mkdir(parents=True)
    pdf_path.write_bytes(b"%PDF-1.4\nvalid")
    tab_path.write_text("Order\nIssued\n", encoding="utf-8")
    summary_path = account_root / "gst_notices_orders_AccountOne.csv"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "Notice_Demand_Order_Id", "Type", "PDF_Downloaded", "PDF_Files",
        "Tab_CSV_Files",
    ]
    with summary_path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerow({
            "Notice_Demand_Order_Id": "ID-1",
            "Type": "Appeal",
            "PDF_Downloaded": "Yes",
            "PDF_Files": str(pdf_path),
            "Tab_CSV_Files": str(tab_path),
        })

    monkeypatch.setattr(main, "PDF_ROOT", str(downloads))
    monkeypatch.setattr(
        main,
        "resolve_accounts",
        lambda: [{"username": "AccountOne", "password": "unused"}],
    )
    monkeypatch.setattr(
        gst_portal_worker,
        "start_portal_job",
        lambda *args, **kwargs: pytest.fail("available data must not start a portal job"),
    )

    result = gst_dashboard.api_extract_single_case(
        gst_dashboard.SingleCaseExtractPayload(
            account_id="AccountOne",
            notice_id="ID-1",
        )
    )

    assert result == {
        "status": "available",
        "notice_id": "ID-1",
        "case_type": "Appeal",
        "pdf_count": 1,
        "tab_csv_count": 1,
    }


def test_single_case_api_starts_target_job_when_data_is_not_available(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(main, "PDF_ROOT", str(tmp_path / "downloads"))
    monkeypatch.setattr(
        main,
        "resolve_accounts",
        lambda: [{"username": "AccountOne", "password": "unused"}],
    )
    started = {}

    def start_job(*args, **kwargs):
        started["args"] = args
        started["kwargs"] = kwargs
        return {"job_id": "job-1", "status": "queued", "account_id": args[0]}

    monkeypatch.setattr(gst_portal_worker, "start_portal_job", start_job)

    result = gst_dashboard.api_extract_single_case(
        gst_dashboard.SingleCaseExtractPayload(
            account_id="AccountOne",
            notice_id="ID-NEW",
        )
    )

    assert result == {
        "job_id": "job-1",
        "status": "queued",
        "account_id": "AccountOne",
        "notice_id": "ID-NEW",
        "case_type": "",
    }
    assert started["kwargs"] == {
        "target_notice_id": "ID-NEW",
        "target_case_type": "",
    }


def test_manual_review_queue_clears_processed_cases_and_keeps_unrelated_entries(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(main, "BASE_DIR", str(tmp_path))
    queue_path = tmp_path / "needs_manual_review.txt"
    queue_path.write_text(
        "resolved | Appeal\nunrelated | Audit\n",
        encoding="utf-8",
    )
    processed_rows = [
        {"Notice_Demand_Order_Id": "resolved", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "failed", "Type": "Appeal"},
    ]

    main.update_manual_review_queue(processed_rows, [("failed", "Appeal")])

    assert queue_path.read_text(encoding="utf-8").splitlines() == [
        "failed | Appeal",
        "unrelated | Audit",
    ]

    main.update_manual_review_queue(
        [{"Notice_Demand_Order_Id": "failed", "Type": "Appeal"}],
        [],
    )

    assert queue_path.read_text(encoding="utf-8").splitlines() == [
        "unrelated | Audit",
    ]


def test_start_portal_job_rejects_unconfigured_account_without_launching_browser():
    with pytest.raises(HTTPException) as error:
        gst_portal_worker.start_portal_job("not-a-configured-account")

    assert error.value.status_code == 404
    assert not gst_portal_worker._job_lock.locked()


def test_start_portal_job_dispatches_exact_target_identity(tmp_path, monkeypatch):
    database_path = tmp_path / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    monkeypatch.setattr(gst_dashboard, "DATABASE_PATH", database_path)
    connect_database = gst_dashboard.connect_database
    monkeypatch.setattr(
        gst_dashboard,
        "connect_database",
        lambda path=None: connect_database(path or database_path),
    )
    monkeypatch.setattr(
        main,
        "resolve_accounts",
        lambda: [{"username": "SRS_Imp17", "password": "unused-in-test"}],
    )
    with gst_dashboard.connect_database(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES ('SRS_Imp17', 'SRS_Imp17', 'downloads/SRS_Imp17', 'now')"
        )
        connection.execute(
            """INSERT INTO notices(
                account_id, notice_id, case_type, first_seen_at, last_seen_at
            ) VALUES ('SRS_Imp17', 'ID-1', 'Appeal', 'now', 'now')"""
        )

    started_threads = []

    class FakeThread:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            started_threads.append(self)

        def start(self):
            pass

    monkeypatch.setattr(gst_portal_worker.threading, "Thread", FakeThread)
    try:
        result = gst_portal_worker.start_portal_job(
            "SRS_Imp17",
            target_notice_id="ID-1",
            target_case_type="Appeal",
        )
    finally:
        if gst_portal_worker._job_lock.locked():
            gst_portal_worker._job_lock.release()

    assert result["status"] == "queued"
    assert len(started_threads) == 1
    assert started_threads[0].kwargs["args"][2] == ("ID-1", "Appeal")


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
    assert "est_seconds_left" in columns


def test_captcha_session_registration_and_action_flow():
    import threading
    import gst_portal_worker

    job_id = "test-job-captcha-1"
    b64_img = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="

    # 1. Register session
    session = gst_portal_worker.register_captcha_session(job_id, b64_img, timeout_seconds=120)
    assert session.job_id == job_id
    assert session.image_b64 == b64_img
    assert session.is_active is True
    assert session.seconds_remaining > 0
    assert session.is_expired is False

    # 2. Retrieve session
    active = gst_portal_worker.get_active_captcha_session(job_id)
    assert active is session

    # 3. Simulate reload action from separate thread
    def reload_request():
        res = gst_portal_worker.request_captcha_reload(job_id, timeout=5.0)
        assert res.get("status") == "ok"
        assert res.get("captcha_image") == "data:image/png;base64,new_image_bytes"

    th = threading.Thread(target=reload_request)
    th.start()

    action = gst_portal_worker.get_pending_captcha_action(timeout=2.0)
    assert action is not None
    assert action.action_type == "reload"
    action.complete({"status": "ok", "captcha_image": "data:image/png;base64,new_image_bytes"})
    th.join()

    # 4. Simulate solve action
    def solve_request():
        res = gst_portal_worker.submit_captcha_solution(job_id, "654321", timeout=5.0)
        assert res.get("success") is True

    th = threading.Thread(target=solve_request)
    th.start()

    action = gst_portal_worker.get_pending_captcha_action(timeout=2.0)
    assert action is not None
    assert action.action_type == "solve"
    assert action.payload == "654321"
    action.complete({"success": True})
    th.join()

    # 5. Clear session
    gst_portal_worker.clear_captcha_session(job_id)
    assert gst_portal_worker.get_active_captcha_session(job_id) is None


def test_captcha_session_expiry_and_cleanup():
    import gst_portal_worker

    job_id = "test-job-captcha-expired"
    session = gst_portal_worker.register_captcha_session(job_id, "data:image/png;base64,abc", timeout_seconds=0)
    assert session.is_expired is True
    assert gst_portal_worker.get_active_captcha_session(job_id) is None
    gst_portal_worker.clear_captcha_session(job_id)
