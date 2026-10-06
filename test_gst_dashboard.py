import csv
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import gst_dashboard


def write_summary(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "Notice_Demand_Order_Id",
        "Type",
        "Description",
        "Date_of_Issuance",
        "Due_Date",
        "Status",
    ]
    with path.open("w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_local_sync_baselines_existing_ids_and_reports_only_new_ids(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(gst_dashboard, "BASE_DIR", tmp_path)
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    summary_path = account_root / "gst_notices_orders_SRS_Imp17.csv"
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    case_root = account_root / "Appeal" / "ID-1__Appeal"
    (case_root / "tab_data").mkdir(parents=True)
    (case_root / "tab_data" / "APPLICATIONS.csv").write_text(
        "Table_Name,Column_1\nAPPLICATIONS_1,value\n",
        encoding="utf-8",
    )
    (case_root / "ORDERS").mkdir()
    (case_root / "ORDERS" / "appeal.pdf").write_bytes(b"%PDF-test")
    (case_root / "NOTICES").mkdir()
    (case_root / "NOTICES" / "notice.pdf").write_bytes(b"%PDF-notice")
    normalized_case_root = (
        account_root
        / "Determination_Of_Tax_MFY"
        / "ID-2__Determination_Of_Tax_MFY"
        / "ORDERS"
    )
    normalized_case_root.mkdir(parents=True)
    (normalized_case_root / "order.pdf").write_bytes(b"%PDF-order")

    existing_rows = [
        {"Notice_Demand_Order_Id": "ID-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "ID-1", "Type": "Audit"},
        {"Notice_Demand_Order_Id": "ID-2", "Type": "Determination Of Tax MFY"},
    ]
    write_summary(summary_path, existing_rows)

    baseline = gst_dashboard.sync_local_exports(downloads, database_path)
    assert baseline["status"] == "baseline"
    assert baseline["new_notice_count"] == 0
    assert baseline["documents_seen"] == 3

    archive_path, archive_name = gst_dashboard.create_pdf_archive(
        "SRS_Imp17",
        "ID-1",
        "Appeal",
        downloads_dir=downloads,
        database_path=database_path,
        archive_dir=tmp_path / "archives",
    )
    assert archive_name == "SRS_Imp17_ID-1_Appeal_PDFs.zip"
    with zipfile.ZipFile(archive_path) as archive:
        assert set(archive.namelist()) == {
            "NOTICES/notice.pdf",
            "ORDERS/appeal.pdf",
        }
    archive_path.unlink()

    unchanged = gst_dashboard.sync_local_exports(downloads, database_path)
    assert unchanged["status"] == "no_new_ids"
    assert unchanged["new_notice_count"] == 0

    write_summary(
        summary_path,
        existing_rows + [{"Notice_Demand_Order_Id": "ID-3", "Type": "Audit"}],
    )
    updated = gst_dashboard.sync_local_exports(downloads, database_path)
    assert updated["status"] == "new_ids"
    assert updated["new_notice_count"] == 1

    with sqlite3.connect(database_path) as connection:
        notice_rows = connection.execute(
            "SELECT notice_id, case_type FROM notices ORDER BY case_type"
        ).fetchall()
        document_count = connection.execute(
            "SELECT COUNT(*) FROM documents"
        ).fetchone()[0]
        indexed_filenames = {
            row[0]
            for row in connection.execute("SELECT filename FROM documents")
        }

    assert set(notice_rows) == {
        ("ID-2", "Determination Of Tax MFY"),
        ("ID-1", "Appeal"),
        ("ID-1", "Audit"),
        ("ID-3", "Audit"),
    }
    assert document_count == 3
    assert indexed_filenames == {"appeal.pdf", "notice.pdf", "order.pdf"}

    state = gst_dashboard.read_dashboard_state(database_path=database_path)
    assert state["totals"]["notices"] == 4
    assert state["totals"]["case_records"] == 4
    determination_case = next(
        row for row in state["notices"] if row["notice_id"] == "ID-2"
    )
    assert determination_case["pdf_count"] == 1


def test_notice_register_sorts_latest_issue_date_first_before_limit(tmp_path):
    database_path = tmp_path / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            ("AccountA", "AccountA", "downloads/AccountA", "now"),
        )
        connection.executemany(
            """INSERT INTO notices(
                   account_id, notice_id, case_type, issue_date,
                   first_seen_at, last_seen_at
               ) VALUES (?, ?, ?, ?, ?, ?)""",
            [
                ("AccountA", "ID-05", "Audit", "05/10/2026", "now", "later"),
                ("AccountA", "ID-06", "Audit", "06/10/2026", "older", "older"),
                ("AccountA", "ID-ISO", "Appeal", "2026-10-04", "latest", "latest"),
            ],
        )

    state = gst_dashboard.read_dashboard_state(
        database_path=database_path,
        sort_by_issue_date=True,
    )
    limited_state = gst_dashboard.read_dashboard_state(
        database_path=database_path,
        max_notices=1,
        sort_by_issue_date=True,
    )

    assert [notice["notice_id"] for notice in state["notices"]] == [
        "ID-06", "ID-05", "ID-ISO"
    ]
    assert [notice["notice_id"] for notice in limited_state["notices"]] == [
        "ID-06"
    ]


def test_account_case_type_summary_groups_notices_and_documents(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(gst_dashboard, "BASE_DIR", tmp_path)
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            ("SRS_Imp17", "SRS_Imp17", "downloads/SRS_Imp17", "now"),
        )
        connection.executemany(
            "INSERT INTO notices (account_id, notice_id, case_type, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            [
                ("SRS_Imp17", "ID-1", "Appeal", "now", "now"),
                ("SRS_Imp17", "ID-2", "Appeal", "now", "now"),
                ("SRS_Imp17", "ID-3", "Audit", "now", "now"),
            ],
        )
        connection.executemany(
            "INSERT INTO documents (account_id, notice_id, case_type, file_path, filename, document_type, indexed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("SRS_Imp17", "ID-1", "Appeal", "downloads/SRS_Imp17/Appeal/ID-1__Appeal/NOTICE.pdf", "NOTICE.pdf", "NOTICE", "now"),
                ("SRS_Imp17", "ID-1", "Appeal", "downloads/SRS_Imp17/Appeal/ID-1__Appeal/ORDER.pdf", "ORDER.pdf", "ORDERS", "now"),
                ("SRS_Imp17", "ID-3", "Audit", "downloads/SRS_Imp17/Audit/ID-3__Audit/REPORT.pdf", "REPORT.pdf", "REPORT", "now"),
            ],
        )

    state = gst_dashboard.read_dashboard_state(database_path=database_path)
    summary = {}
    for row in state["account_case_types"]:
        summary.setdefault(row["account_id"], {})[row["case_type"]] = {
            "notice_count": row["notice_count"],
            "pdf_count": row["pdf_count"],
        }

    assert summary["SRS_Imp17"]["Appeal"]["notice_count"] == 2
    assert summary["SRS_Imp17"]["Appeal"]["pdf_count"] == 2
    assert summary["SRS_Imp17"]["Audit"]["notice_count"] == 1
    assert summary["SRS_Imp17"]["Audit"]["pdf_count"] == 1


def test_dashboard_counts_unique_ids_first_seen_within_last_24_hours(tmp_path):
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    now = datetime.now(timezone.utc)
    recent = now.isoformat(timespec="seconds")
    older = (now - timedelta(hours=25)).isoformat(timespec="seconds")
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            ("SRS_Imp17", "SRS_Imp17", "downloads/SRS_Imp17", recent),
        )
        connection.executemany(
            "INSERT INTO notices (account_id, notice_id, case_type, first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            [
                ("SRS_Imp17", "NEW-1", "Appeal", recent, recent),
                ("SRS_Imp17", "NEW-1", "Audit", recent, recent),
                ("SRS_Imp17", "OLD-1", "Appeal", older, recent),
            ],
        )

    state = gst_dashboard.read_dashboard_state(database_path=database_path)

    assert state["totals"]["new_ids_last_24h"] == 2


def test_archive_returns_all_unique_notice_id_type_pairs(tmp_path, monkeypatch):
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            ("SRS_Imp17", "SRS_Imp17", "downloads/SRS_Imp17", "now"),
        )
    rows = [
        {"Notice_Demand_Order_Id": f"ID-{index:03}", "Type": "Audit"}
        for index in range(500)
    ]
    rows.extend([
        {"Notice_Demand_Order_Id": "ID-000", "Type": "Audit"},
        {"Notice_Demand_Order_Id": "ID-000", "Type": "Appeal"},
    ])
    with gst_dashboard.connect_database(database_path) as connection:
        gst_dashboard.upsert_summary_rows(
            connection, "SRS_Imp17", rows, baseline=False
        )
    monkeypatch.setattr(gst_dashboard, "DATABASE_PATH", database_path)

    archive = gst_dashboard.api_archive("SRS_Imp17")
    notice_types = [
        notice["case_type"]
        for notice in archive["notices"]
        if notice["notice_id"] == "ID-000"
    ]

    assert len(archive["notices"]) == 501
    assert archive["accounts"][0]["notice_count"] == 501
    assert sorted(notice_types) == ["Appeal", "Audit"]


def test_delete_case_and_category_preserves_other_archive_data(tmp_path):
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    summary_rows = [
        {"Notice_Demand_Order_Id": "ID-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "ID-2", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "ID-3", "Type": "Audit"},
    ]
    summary_path = account_root / "gst_notices_orders_SRS_Imp17.csv"
    dates_path = account_root / "gst_notices_orders_dates_SRS_Imp17.csv"
    write_summary(summary_path, summary_rows)
    write_summary(dates_path, summary_rows)

    case_paths = {}
    for notice_id, case_type in (
        ("ID-1", "Appeal"),
        ("ID-2", "Appeal"),
        ("ID-3", "Audit"),
    ):
        case_folder = account_root / case_type / f"{notice_id}__{case_type}"
        pdf_path = case_folder / "ORDERS" / f"{notice_id}.pdf"
        pdf_path.parent.mkdir(parents=True)
        pdf_path.write_bytes(b"%PDF-test")
        case_paths[(notice_id, case_type)] = pdf_path

    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            ("SRS_Imp17", "SRS_Imp17", "downloads/SRS_Imp17", "now"),
        )
        connection.executemany(
            """INSERT INTO notices(
                account_id, notice_id, case_type, first_seen_at, last_seen_at
            ) VALUES (?, ?, ?, 'now', 'now')""",
            [
                ("SRS_Imp17", notice_id, case_type)
                for notice_id, case_type in case_paths
            ],
        )
        connection.executemany(
            """INSERT INTO documents(
                account_id, notice_id, case_type, file_path, filename,
                document_type, indexed_at
            ) VALUES (?, ?, ?, ?, ?, 'ORDERS', 'now')""",
            [
                (
                    "SRS_Imp17",
                    notice_id,
                    case_type,
                    path.relative_to(tmp_path).as_posix(),
                    path.name,
                )
                for (notice_id, case_type), path in case_paths.items()
            ],
        )
        connection.executemany(
            """INSERT INTO submissions(
                account_id, notice_id, case_type, status, created_at, updated_at
            ) VALUES (?, ?, ?, 'Draft', 'now', 'now')""",
            [
                ("SRS_Imp17", notice_id, case_type)
                for notice_id, case_type in case_paths
            ],
        )

    deleted_case = gst_dashboard.delete_archive_scope(
        "SRS_Imp17",
        "Appeal",
        "ID-1",
        database_path=database_path,
        downloads_dir=downloads,
        base_dir=tmp_path,
    )

    assert deleted_case["deleted_records"] == 1
    assert not case_paths[("ID-1", "Appeal")].exists()
    assert case_paths[("ID-2", "Appeal")].exists()
    assert case_paths[("ID-3", "Audit")].exists()
    with summary_path.open(newline="", encoding="utf-8-sig") as source:
        assert [row["Notice_Demand_Order_Id"] for row in csv.DictReader(source)] == [
            "ID-2", "ID-3"
        ]

    deleted_category = gst_dashboard.delete_archive_scope(
        "SRS_Imp17",
        "Appeal",
        database_path=database_path,
        downloads_dir=downloads,
        base_dir=tmp_path,
    )

    assert deleted_category["deleted_records"] == 1
    assert not case_paths[("ID-2", "Appeal")].exists()
    assert case_paths[("ID-3", "Audit")].exists()
    state = gst_dashboard.read_dashboard_state(database_path=database_path)
    assert [(row["notice_id"], row["case_type"]) for row in state["notices"]] == [
        ("ID-3", "Audit")
    ]
    assert len(gst_dashboard.list_submissions(database_path=database_path)) == 1


def test_configured_account_is_available_before_first_database_sync(
    tmp_path, monkeypatch
):
    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"SRS_Imp17","password":"private"}]}',
        encoding="utf-8",
    )
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    state = gst_dashboard.read_dashboard_state(database_path=database_path)

    assert state["accounts"] == [
        {
            "account_id": "SRS_Imp17",
            "display_name": "SRS_Imp17",
            "notice_count": 0,
            "document_count": 0,
        }
    ]
    assert "password" not in str(state)


def test_add_account_stores_credentials_without_returning_password(tmp_path, monkeypatch):
    config_path = tmp_path / "config" / "accounts.json"
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    result = gst_dashboard.api_add_account(
        gst_dashboard.AccountCredentialsPayload(
            username="New_GST_User",
            password="private-password",
        )
    )

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    state = gst_dashboard.read_dashboard_state(database_path=tmp_path / "dashboard.sqlite3")
    assert result == {"status": "created", "account_id": "New_GST_User"}
    assert saved["accounts"] == [
        {"username": "New_GST_User", "password": "private-password"}
    ]
    assert "private-password" not in str(result)
    assert state["accounts"][0]["account_id"] == "New_GST_User"
    assert "password" not in str(state["accounts"])


def test_configured_accounts_do_not_override_notice_account_filter(
    tmp_path, monkeypatch
):
    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"AccountA","password":"private"}]}',
        encoding="utf-8",
    )
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        for account_id in ("AccountA", "AccountB"):
            connection.execute(
                "INSERT INTO accounts VALUES (?, ?, ?, ?)",
                (account_id, account_id, f"downloads/{account_id}", "now"),
            )
            connection.execute(
                """INSERT INTO notices (
                       account_id, notice_id, case_type, first_seen_at, last_seen_at
                   ) VALUES (?, ?, ?, ?, ?)""",
                (account_id, f"ID-{account_id}", "Appeal", "now", "now"),
            )
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    state = gst_dashboard.read_dashboard_state(
        account_id="AccountB", database_path=database_path
    )

    assert {notice["account_id"] for notice in state["notices"]} == {"AccountB"}


def test_submission_tracker_upserts_records_for_configured_accounts(
    tmp_path, monkeypatch
):
    database_path = tmp_path / "Data" / "dashboard.sqlite3"
    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"SRS_Imp17","password":"private"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(gst_dashboard, "DATABASE_PATH", database_path)
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    first = gst_dashboard.api_save_submission(
        gst_dashboard.SubmissionPayload(
            account_id="SRS_Imp17",
            notice_id="ID-1",
            case_type="Appeal",
            status="Draft",
        )
    )
    updated = gst_dashboard.api_save_submission(
        gst_dashboard.SubmissionPayload(
            account_id="SRS_Imp17",
            notice_id="ID-1",
            case_type="Appeal",
            status="Acknowledged",
            filed_at="2026-10-03",
            arn="ARN-123",
            notes="Filed through portal",
        )
    )

    assert first["status"] == "saved"
    assert updated["submission"]["submission_id"] == first["submission"]["submission_id"]
    assert updated["submission"]["status"] == "Acknowledged"
    assert updated["submission"]["arn"] == "ARN-123"
    assert gst_dashboard.api_list_submissions()["submissions"] == [updated["submission"]]


def test_reset_all_generated_data_removes_database_and_generated_dirs(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(gst_dashboard, "BASE_DIR", tmp_path)
    data_dir = tmp_path / "Data"
    data_dir.mkdir(parents=True, exist_ok=True)
    database_path = data_dir / "dashboard.sqlite3"
    gst_dashboard.initialize_database(database_path)
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            ("SRS_Imp17", "SRS_Imp17", "downloads/SRS_Imp17", "now"),
        )
    gst_dashboard.save_submission(
        gst_dashboard.SubmissionPayload(
            account_id="SRS_Imp17",
            notice_id="ID-1",
            case_type="Appeal",
            status="Draft",
        ),
        database_path,
    )
    archives = data_dir / "archives"
    archives.mkdir()
    (archives / "old.zip").write_bytes(b"archive")

    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    account_root.mkdir(parents=True)
    (account_root / "gst_notices_orders_SRS_Imp17.csv").write_text(
        "Notice_Demand_Order_Id,Type\nID-1,Appeal\n",
        encoding="utf-8",
    )

    legacy_root = tmp_path / "downloads_1"
    legacy_root.mkdir(parents=True)
    (legacy_root / "legacy.csv").write_text("legacy", encoding="utf-8")

    down_root = tmp_path / "down"
    down_root.mkdir(parents=True)
    (down_root / "SRS_Imp17").mkdir(parents=True)

    manual_review = tmp_path / "needs_manual_review.txt"
    manual_review.write_text("ID-1\n", encoding="utf-8")

    monkeypatch.setattr(gst_dashboard, "APP_DATA_DIR", data_dir)
    monkeypatch.setattr(gst_dashboard, "DATABASE_PATH", database_path)
    monkeypatch.setattr(gst_dashboard, "DOWNLOADS_DIR", downloads)

    result = gst_dashboard.reset_all_generated_data()

    assert result["status"] == "reset"
    assert database_path.exists()
    assert data_dir.exists()
    with sqlite3.connect(database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM notices").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM portal_jobs").fetchone()[0] == 0
    assert not archives.exists()
    assert not downloads.exists()
    assert not legacy_root.exists()
    assert not down_root.exists()
    assert not manual_review.exists()
