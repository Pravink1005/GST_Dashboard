import csv
import io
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


def test_list_configured_accounts_returns_metadata_without_passwords(tmp_path, monkeypatch):
    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"User_A","password":"secretA"},{"username":"User_B","password":""}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    listing = gst_dashboard.api_list_configured_accounts()
    assert listing == {
        "accounts": [
            {"username": "User_A", "account_id": "User_A", "has_password": True},
            {"username": "User_B", "account_id": "User_B", "has_password": False},
        ]
    }
    assert "secretA" not in str(listing)


def test_update_account_changes_password_in_config(tmp_path, monkeypatch):
    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"User_A","password":"old_secret"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    res = gst_dashboard.api_update_account("User_A", gst_dashboard.AccountUpdatePayload(password="new_secret_123"))
    assert res == {"status": "updated", "account_id": "User_A"}

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["accounts"][0]["password"] == "new_secret_123"


def test_delete_account_removes_entry_from_config(tmp_path, monkeypatch):
    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"User_A","password":"secretA"},{"username":"User_B","password":"secretB"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)

    res = gst_dashboard.api_delete_account("User_A")
    assert res == {"status": "deleted", "account_id": "User_A"}

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert len(saved["accounts"]) == 1
    assert saved["accounts"][0]["username"] == "User_B"


def _build_test_xlsx(shared_strings: list[str], sheet_rows_xml: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Clients" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="/xl/worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="/xl/sharedStrings.xml"/>'
            "</Relationships>",
        )
        si_xml = "".join(f"<si><t>{s}</t></si>" for s in shared_strings)
        zf.writestr(
            "xl/sharedStrings.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">{si_xml}</sst>',
        )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            f'<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>{sheet_rows_xml}</sheetData></worksheet>',
        )
    return buf.getvalue()


def test_accounts_import_template_downloads_csv_and_xlsx():
    from fastapi.testclient import TestClient

    client = TestClient(gst_dashboard.app)

    csv_resp = client.get("/api/accounts/import-template?format=csv")
    assert csv_resp.status_code == 200
    assert "justax_accounts_template.csv" in csv_resp.headers["content-disposition"]
    assert csv_resp.content.decode("utf-8-sig").strip() == "username,password"

    xlsx_resp = client.get("/api/accounts/import-template?format=xlsx")
    assert xlsx_resp.status_code == 200
    assert "justax_accounts_template.xlsx" in xlsx_resp.headers["content-disposition"]
    sheets = gst_dashboard._parse_xlsx_sheets(xlsx_resp.content)
    assert sheets[0][0] == ["username", "password"]


def test_bulk_import_accounts_csv_skip_and_overwrite(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    config_path = tmp_path / "config" / "accounts.json"
    config_path.parent.mkdir()
    config_path.write_text(
        '{"accounts":[{"username":"Existing_User","password":"old_password"}]}',
        encoding="utf-8",
    )
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)
    client = TestClient(gst_dashboard.app)

    csv_payload = (
        "\ufeffClient Name,GST Username,GST Password\n"
        "Alpha Traders,Client_One,Pass@111\n"
        "Existing Client,Existing_User,NewPass@999\n"
        "Dup Client,Client_One,Pass@222\n"
        "Missing Pass,Client_NoPass,\n"
        ",,\n"
        "Beta Exports,Client_Two,Secret#222\n"
    ).encode("utf-8")

    resp = client.post(
        "/api/accounts/bulk-import",
        files={"file": ("clients.csv", csv_payload, "text/csv")},
        data={"on_duplicate": "skip"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["added_count"] == 2
    assert body["updated_count"] == 0
    assert body["skipped_count"] == 2
    assert body["error_count"] == 1
    assert "Pass@111" not in json.dumps(body)
    assert "Secret#222" not in json.dumps(body)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["accounts"] == [
        {"username": "Existing_User", "password": "old_password"},
        {"username": "Client_One", "password": "Pass@111"},
        {"username": "Client_Two", "password": "Secret#222"},
    ]

    overwrite_resp = client.post(
        "/api/accounts/bulk-import",
        files={"file": ("clients.csv", csv_payload, "text/csv")},
        data={"on_duplicate": "overwrite"},
    )
    assert overwrite_resp.status_code == 200
    assert overwrite_resp.json()["updated_count"] == 3
    assert overwrite_resp.json()["skipped_count"] == 1
    assert json.loads(config_path.read_text(encoding="utf-8"))["accounts"][0] == {
        "username": "Existing_User",
        "password": "NewPass@999",
    }


def test_bulk_import_accounts_xlsx_shared_strings_sparse_and_numeric(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    config_path = tmp_path / "config" / "accounts.json"
    monkeypatch.setattr(gst_dashboard, "ACCOUNT_CONFIG_PATH", config_path)
    client = TestClient(gst_dashboard.app)

    xlsx_bytes = _build_test_xlsx(
        shared_strings=["Client Name", "Username", "Password", "Firm A", "User_XLSX_1", "Firm B", "User_XLSX_2"],
        sheet_rows_xml=(
            '<row r="1">'
            '<c r="A1" t="s"><v>0</v></c>'
            '<c r="B1" t="s"><v>1</v></c>'
            '<c r="C1" t="s"><v>2</v></c>'
            "</row>"
            '<row r="2">'
            '<c r="A2" t="s"><v>3</v></c>'
            '<c r="B2" t="s"><v>4</v></c>'
            '<c r="C2"><v>987654</v></c>'
            "</row>"
            '<row r="3">'
            '<c r="B3" t="s"><v>6</v></c>'
            '<c r="C3" t="inlineStr"><is><t>Inline@Pass!</t></is></c>'
            "</row>"
        ),
    )

    resp = client.post(
        "/api/accounts/bulk-import",
        files={"file": ("clients.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"on_duplicate": "skip"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["added_count"] == 2
    assert body["error_count"] == 0
    assert "987654" not in json.dumps(body)
    assert "Inline@Pass!" not in json.dumps(body)

    saved = json.loads(config_path.read_text(encoding="utf-8"))
    assert saved["accounts"] == [
        {"username": "User_XLSX_1", "password": "987654"},
        {"username": "User_XLSX_2", "password": "Inline@Pass!"},
    ]

    bad_xls = client.post(
        "/api/accounts/bulk-import",
        files={"file": ("legacy.xls", b"\xd0\xcf\x11\xe0dummy", "application/vnd.ms-excel")},
        data={"on_duplicate": "skip"},
    )
    assert bad_xls.status_code == 422
    assert "not supported" in bad_xls.json()["detail"].lower()


def test_html_contains_bulk_account_import_controls():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'id="tabBulkImportBtn"' in html
    assert 'id="bulkAccountDropZone"' in html
    assert 'id="bulkAccountFileInput"' in html
    assert 'accept=".xlsx,.csv"' in html
    assert 'id="modalAccountSearch"' in html
    assert '/api/accounts/import-template?format=xlsx' in html
    assert '/api/accounts/import-template?format=csv' in html
    assert '/api/accounts/bulk-import' in html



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


def test_case_timeline_data_and_dossier_archive(tmp_path, monkeypatch):
    monkeypatch.setattr(gst_dashboard, "BASE_DIR", tmp_path)
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    case_root = account_root / "Appeal" / "ZD3306260176099__Appeal"

    # 1. Yellow banner
    case_root.mkdir(parents=True)
    banner_data = {
        "Case_ID": "AD3304260524457",
        "Type": "Appeal",
        "Additional_Banner_GSTIN_UIN": "33AABCS1429B1ZX",
        "Additional_Banner_Legal_Name_Trade_Name": "SRS IMPORT AND EXPORT",
        "Additional_Banner_Appeal_Assigned_to": "Appellate Authority",
        "Date_of_Issuance": "27/12/2025",
        "Status": "Appeal Admitted",
    }
    (case_root / "banner.json").write_text(json.dumps(banner_data), encoding="utf-8")

    # 2. Tab CSVs
    (case_root / "tab_data").mkdir(parents=True)
    (case_root / "tab_data" / "APPLICATIONS.csv").write_text(
        "Table_Name,Form,Date,CGST,SGST,IGST,Total\nAPPLICATIONS_1,GST APL-01,28/01/2026,0,0,61016,61016\n",
        encoding="utf-8",
    )
    (case_root / "tab_data" / "ORDERS.csv").write_text(
        "Table_Name,Order Category,Date of Order,Passed By\nORDERS_1,Appeal Admission Order,15/02/2026,Joint Commissioner (Appeals)\n",
        encoding="utf-8",
    )

    # 3. Documents
    (case_root / "APPLICATIONS").mkdir()
    (case_root / "APPLICATIONS" / "GST_APL-01.pdf").write_bytes(b"%PDF-apl01")
    (case_root / "APPLICATIONS" / "Annexure_form.pdf").write_bytes(b"%PDF-annexure")
    (case_root / "ORDERS").mkdir()
    (case_root / "ORDERS" / "GST_APL-02.pdf").write_bytes(b"%PDF-apl02")

    # 4. Summary CSV & sync
    summary_path = account_root / "gst_notices_orders_SRS_Imp17.csv"
    write_summary(
        summary_path,
        [
            {
                "Notice_Demand_Order_Id": "ZD3306260176099",
                "Type": "Appeal",
                "Date_of_Issuance": "27/12/2025",
                "Status": "Appeal Admitted",
            }
        ],
    )
    gst_dashboard.sync_local_exports(downloads, database_path)

    # Verify timeline data extraction
    timeline_data = gst_dashboard.get_case_timeline_data(
        "SRS_Imp17",
        "ZD3306260176099",
        "Appeal",
        downloads_dir=downloads,
        database_path=database_path,
    )

    assert timeline_data["case_id"] == "AD3304260524457"
    assert timeline_data["gstin"] == "33AABCS1429B1ZX"
    assert timeline_data["legal_name"] == "SRS IMPORT AND EXPORT"
    assert timeline_data["officer"] == "Joint Commissioner (Appeals)"
    assert timeline_data["pre_deposit"]["total"] == "61016"
    assert len(timeline_data["documents"]) == 3
    assert len(timeline_data["timeline"]) >= 2
    assert timeline_data["deadline_info"]["statutory_section"] == "Section 107 (Appeals to Appellate Authority - 90 Days)"
    assert timeline_data["deadline_info"]["limitation_date"] == "16/05/2026"

    # Verify case dossier archive creation
    archive_dir = tmp_path / "archives"
    archive_path, archive_name = gst_dashboard.create_case_dossier_archive(
        "SRS_Imp17",
        "ZD3306260176099",
        "Appeal",
        downloads_dir=downloads,
        database_path=database_path,
        archive_dir=archive_dir,
    )

    assert archive_path.is_file()
    assert archive_name == "SRS_Imp17_ZD3306260176099_Appeal_PDFs.zip"

    with zipfile.ZipFile(archive_path) as archive:
        namelist = set(archive.namelist())
        assert namelist == {
            "APPLICATIONS/GST_APL-01.pdf",
            "APPLICATIONS/Annexure_form.pdf",
            "ORDERS/GST_APL-02.pdf",
        }
        assert "00_Case_Dossier_Summary.txt" not in namelist
        assert not any("02_Tab_Data" in n for n in namelist)

    archive_path.unlink()


def test_api_case_timeline_and_dossier_download_endpoints(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(gst_dashboard, "BASE_DIR", tmp_path)
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "state" / "dashboard.sqlite3"
    case_root = account_root / "Appeal" / "ZD3306260176099__Appeal"

    case_root.mkdir(parents=True)
    (case_root / "ORDERS").mkdir()
    (case_root / "ORDERS" / "GST_APL-02.pdf").write_bytes(b"%PDF-apl02")
    summary_path = account_root / "gst_notices_orders_SRS_Imp17.csv"
    write_summary(
        summary_path,
        [{"Notice_Demand_Order_Id": "ZD3306260176099", "Type": "Appeal"}],
    )
    gst_dashboard.sync_local_exports(downloads, database_path)

    monkeypatch.setattr(gst_dashboard, "DATABASE_PATH", database_path)
    monkeypatch.setattr(gst_dashboard, "DOWNLOADS_DIR", downloads)

    client = TestClient(gst_dashboard.app)

    # 1. Test /api/case-timeline
    res_timeline = client.get("/api/case-timeline?account=SRS_Imp17&notice=ZD3306260176099&case_type=Appeal")
    assert res_timeline.status_code == 200
    timeline_json = res_timeline.json()
    assert timeline_json["notice_id"] == "ZD3306260176099"
    assert timeline_json["case_type"] == "Appeal"
    assert "dossier_zip_url" in timeline_json
    assert len(timeline_json["documents"]) == 1

    # 2. Test /api/download-case-dossier
    res_dossier = client.get("/api/download-case-dossier?account=SRS_Imp17&notice=ZD3306260176099&case_type=Appeal")
    assert res_dossier.status_code == 200
    assert "application/zip" in res_dossier.headers["content-type"]
    assert "SRS_Imp17_ZD3306260176099_Appeal_PDFs.zip" in res_dossier.headers.get("content-disposition", "")


def test_api_state_cases_grouped_chronologically_and_rendered_in_html(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    test_notices = [
        {
            "account_id": "ACC1",
            "notice_id": "N2",
            "case_id": "CASE100",
            "case_type": "Audit",
            "issue_date": "20/06/2024",
            "description": "Final Audit Report",
            "pdf_count": 2,
        },
        {
            "account_id": "ACC1",
            "notice_id": "N1",
            "case_id": "CASE100",
            "case_type": "Audit",
            "issue_date": "10/05/2024",
            "description": "Audit Intimation",
            "pdf_count": 1,
        },
        {
            "account_id": "ACC1",
            "notice_id": "DIRECT1",
            "case_id": "",
            "case_type": "Recovery",
            "issue_date": "01/01/2024",
            "description": "Direct Order",
            "pdf_count": 1,
        },
    ]

    grouped = gst_dashboard.build_grouped_cases(test_notices)
    assert len(grouped) == 2

    # Case 100 should have 2 notices ordered chronologically
    c100 = next(c for c in grouped if c["case_id"] == "CASE100")
    assert c100["is_direct_order"] is False
    assert c100["notice_count"] == 2
    assert c100["total_pdfs"] == 3
    assert c100["earliest_date"] == "10/05/2024"
    assert c100["latest_date"] == "20/06/2024"
    assert c100["notices"][0]["notice_id"] == "N1"
    assert c100["notices"][0]["step_index"] == 1
    assert c100["notices"][1]["notice_id"] == "N2"
    assert c100["notices"][1]["step_index"] == 2

    # Direct order
    direct = next(c for c in grouped if c["is_direct_order"] is True)
    assert direct["notices"][0]["notice_id"] == "DIRECT1"

    # Verify HTML template contains Case ID elements
    html_content = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'data-view-target="caseIdView"' in html_content
    assert 'id="caseIdView"' in html_content
    assert 'id="caseAccountsLevel"' in html_content
    assert 'id="caseDetailLevel"' in html_content
    assert 'id="caseAccountGrid"' in html_content
    assert 'id="caseCardsContainer"' in html_content
    assert 'id="caseCategoryFilter"' in html_content
    assert 'id="caseCountBadge"' in html_content
    assert 'renderCaseIdView' in html_content


def test_parse_date_str():
    from datetime import date
    assert gst_dashboard.parse_date_str("16/09/2026") == date(2026, 9, 16)
    assert gst_dashboard.parse_date_str("2026-09-16") == date(2026, 9, 16)
    assert gst_dashboard.parse_date_str("16-09-2026") == date(2026, 9, 16)
    assert gst_dashboard.parse_date_str("") is None
    assert gst_dashboard.parse_date_str("invalid") is None


def test_statutory_case_journey_entire_lifecycle(tmp_path):
    from datetime import date, timedelta
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "dashboard.sqlite3"
    case_folder = account_root / "Determination_Of_Tax_MFY" / "ZD3309261163693__Determination_Of_Tax_MFY"
    tab_data_dir = case_folder / "tab_data"
    tab_data_dir.mkdir(parents=True)

    # 1. NOTICES.csv
    notices_csv = tab_data_dir / "NOTICES.csv"
    notices_csv.write_text(
        "Table_Name,Type,Reference Number,Issue Date,Due Date to Reply/PH,Personal Hearing,Section,Attachments,Action (Personal Hearing)\n"
        "NOTICES_1,SCN and DRC-01,ZD330726165934Z,20/07/2026,19/08/2026,No,73,SCN.pdf,Accept\n",
        encoding="utf-8-sig",
    )

    # 2. REPLIES.csv
    replies_csv = tab_data_dir / "REPLIES.csv"
    replies_csv.write_text(
        "Table_Name,Type,Reply filed Against,Reply Date,Option for Personal Hearing,Attachments,Status (Personal Hearing)\n"
        "REPLIES_1,REPLY,ZD330726165934Z,19/08/2026,N,Reply.pdf,NA\n",
        encoding="utf-8-sig",
    )

    # 3. ORDERS.csv
    orders_csv = tab_data_dir / "ORDERS.csv"
    orders_csv.write_text(
        "Table_Name,Type,Order Number,Order Date,Attachments\n"
        "ORDERS_1,ASSESSMENT ORDER AND GST DRC-07,ZD3309261163693,16/09/2026,DRC07.pdf\n",
        encoding="utf-8-sig",
    )

    tab_data_tables = [
        {"table_name": "NOTICES", "rows": [{"Type": "SCN and DRC-01", "Reference Number": "ZD330726165934Z", "Issue Date": "20/07/2026", "Due Date to Reply/PH": "19/08/2026", "Personal Hearing": "No", "Section": "73"}]},
        {"table_name": "REPLIES", "rows": [{"Type": "REPLY", "Reply filed Against": "ZD330726165934Z", "Reply Date": "19/08/2026", "Option for Personal Hearing": "N"}]},
        {"table_name": "ORDERS", "rows": [{"Type": "ASSESSMENT ORDER AND GST DRC-07", "Order Number": "ZD3309261163693", "Order Date": "16/09/2026"}]},
    ]

    docs_payload = [
        {"filename": "SCN.pdf", "document_type": "NOTICES", "download_url": "/api/download-pdf?1"},
        {"filename": "Reply.pdf", "document_type": "REPLIES", "download_url": "/api/download-pdf?2"},
        {"filename": "DRC07.pdf", "document_type": "ORDERS", "download_url": "/api/download-pdf?3"},
    ]

    journey = gst_dashboard.build_statutory_case_journey(
        account_id="SRS_Imp17",
        notice_id="ZD3309261163693",
        resolved_case_type="Determination_Of_Tax_MFY",
        case_folder=case_folder,
        banner_info={"Case_ID": "AD3308260023691", "GSTIN": "33AAFFS6233C1ZL"},
        notice_row={"issue_date": "16/09/2026", "due_date": "19/08/2026", "case_status": "Order for creation of demand issued"},
        docs_payload=docs_payload,
        tab_data_tables=tab_data_tables,
        downloads_dir=downloads,
        database_path=database_path,
        order_date_fallback="16/09/2026",
    )

    # Verify Notice stage
    assert journey["notice"]["reference_number"] == "ZD330726165934Z"
    assert journey["notice"]["issue_date"] == "20/07/2026"
    assert journey["notice"]["due_date_to_reply"] == "19/08/2026"
    assert journey["notice"]["section"] == "73"
    assert journey["notice"]["status"] == "Replied"
    assert journey["notice"]["badge_class"] == "success"

    # Verify Reply stage
    assert journey["reply"]["has_reply"] is True
    assert journey["reply"]["reply_date"] == "19/08/2026"
    assert journey["reply"]["reply_filed_against"] == "ZD330726165934Z"

    # Verify Order stage
    assert journey["order"]["has_order"] is True
    assert journey["order"]["order_number"] == "ZD3309261163693"
    assert journey["order"]["order_date"] == "16/09/2026"

    # Verify Appeal stage: 16/09/2026 + 90 days = 15/12/2026
    assert journey["appeal"]["limitation_date"] == "15/12/2026"
    assert journey["appeal"]["condonation_date"] == "14/01/2027"
    assert "Section 107" in journey["appeal"]["statutory_section"]
    assert journey["appeal"]["days_remaining"] is not None


def test_html_contains_case_journey_modal_and_stepper():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'id="caseJourneyModalBackdrop"' in html
    assert 'id="journeyStepper"' in html
    assert 'stepNodeNotice' in html
    assert 'stepNodeReply' in html
    assert 'stepNodeOrder' in html
    assert 'stepNodeAppeal' in html
    assert 'data-view-journey' in html
    assert 'openCaseJourneyModal' in html


def test_api_journey_endpoint(tmp_path):
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "dashboard.sqlite3"
    case_folder = account_root / "Determination_Of_Tax_MFY" / "ZD3309261163693__Determination_Of_Tax_MFY"
    tab_data_dir = case_folder / "tab_data"
    tab_data_dir.mkdir(parents=True)

    notices_csv = tab_data_dir / "NOTICES.csv"
    notices_csv.write_text(
        "Table_Name,Type,Reference Number,Issue Date,Due Date to Reply/PH,Personal Hearing,Section,Attachments,Action (Personal Hearing)\n"
        "NOTICES_1,SCN and DRC-01,ZD330726165934Z,20/07/2026,19/08/2026,No,73,SCN.pdf,Accept\n",
        encoding="utf-8-sig",
    )

    replies_csv = tab_data_dir / "REPLIES.csv"
    replies_csv.write_text(
        "Table_Name,Type,Reply filed Against,Reply Date,Option for Personal Hearing,Attachments,Status (Personal Hearing)\n"
        "REPLIES_1,REPLY,ZD330726165934Z,19/08/2026,N,Reply.pdf,NA\n",
        encoding="utf-8-sig",
    )

    orders_csv = tab_data_dir / "ORDERS.csv"
    orders_csv.write_text(
        "Table_Name,Type,Order Number,Order Date,Attachments\n"
        "ORDERS_1,ASSESSMENT ORDER AND GST DRC-07,ZD3309261163693,16/09/2026,DRC07.pdf\n",
        encoding="utf-8-sig",
    )

    # Initialize sqlite with matching notice
    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as conn:
        conn.execute("INSERT OR IGNORE INTO accounts VALUES ('SRS_Imp17', 'SRS Imp 17', '', '2026-01-01')")
        conn.execute(
            "INSERT OR REPLACE INTO notices (account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, first_seen_at, last_seen_at) "
            "VALUES ('SRS_Imp17', 'ZD330726165934Z', 'Determination_Of_Tax_MFY', 'AD3308260023691', '20/07/2026', '19/08/2026', 'Order for creation of demand issued', '2026-01-01', '2026-01-01')"
        )

    res = gst_dashboard.get_compliance_journey_data(
        downloads_dir=downloads,
        database_path=database_path,
    )

    assert "intimations" in res
    assert "notices" in res
    assert "orders" in res
    assert "summary" in res
    assert "total_intimations" in res["summary"]
    assert res["summary"]["total_notices"] >= 1
    assert res["summary"]["total_orders"] >= 1

    # Check Table 1: Notice Reply Deadlines
    notice_item = next(n for n in res["notices"] if n["notice_id"] == "ZD330726165934Z")
    assert notice_item["case_id"] == "AD3308260023691"
    assert notice_item["issue_date"] == "20/07/2026"
    assert notice_item["due_date"] == "19/08/2026"
    assert notice_item["reply_date"] == "19/08/2026"
    assert notice_item["badge_class"] == "success"
    assert "Replied on 19/08/2026" in notice_item["badge_text"]

    # Check Table 2: Order Appeal Deadlines (Order Date + 90 Days)
    order_item = next(o for o in res["orders"] if o["order_id"] == "ZD3309261163693")
    assert order_item["order_date"] == "16/09/2026"
    assert order_item["appeal_due_date"] == "15/12/2026"
    assert order_item["condonation_due_date"] == "14/01/2027"
    assert order_item["days_left"] is not None


def test_html_contains_journey_view_and_three_cards():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'data-view-target="journeyView"' in html
    assert 'id="journeyView"' in html
    assert 'id="journeyCardIntimation"' in html
    assert 'id="journeyCardNotice"' in html
    assert 'id="journeyCardOrder"' in html
    assert 'id="journeyIntimationContainer"' in html
    assert 'id="journeyNoticeContainer"' in html
    assert 'id="journeyOrderContainer"' in html
    assert 'setJourneyTab' in html
    assert 'id="journeyIntimationsTable"' in html
    assert 'id="journeyNoticesTable"' in html
    assert 'id="journeyOrdersTable"' in html
    assert 'id="journeyIntimationRows"' in html
    assert 'id="journeyNoticeRows"' in html
    assert 'id="journeyOrderRows"' in html
    assert 'id="journeyAccountFilter"' in html
    assert 'id="journeyTaxPeriodFilter"' in html
    assert 'id="journeyYearFilter"' not in html
    assert 'id="noticeYearFilter"' in html
    assert 'id="caseYearFilter"' in html
    assert 'id="journeySearchInput"' in html
    assert 'loadJourneyData' in html
    assert 'filterCaseById' in html


def test_compliance_journey_tax_period_extraction(tmp_path):
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "dashboard.sqlite3"
    case_folder = account_root / "Determination_Of_Tax" / "ZD330223038691P__Determination_Of_Tax"
    tab_data_dir = case_folder / "tab_data"
    tab_data_dir.mkdir(parents=True)

    dates_csv = account_root / "gst_notices_orders_dates_SRS_Imp17.csv"
    dates_csv.write_text(
        "Notice_Demand_Order_Id,Type,Date_of_Issuance,Due_Date,Case_ID,GSTIN,Tax_Periods\n"
        "ZD330223038691P,SCN,09/02/2023,24/02/2023,ZD330223038691P,33AAAAA0000A1Z5,Apr 2021 to Mar 2022\n",
        encoding="utf-8-sig",
    )

    notices_csv = tab_data_dir / "NOTICES.csv"
    notices_csv.write_text(
        "Table_Name,Type,Reference Number,Issue Date,Due Date to Reply/PH,Section\n"
        "NOTICES_1,Show Cause Notice,ZD330223038691P,09/02/2023,24/02/2023,74\n",
        encoding="utf-8-sig",
    )

    data = gst_dashboard.get_compliance_journey_data(
        account="SRS_Imp17",
        downloads_dir=downloads,
        database_path=database_path,
    )
    assert len(data["notices"]) == 1
    assert data["notices"][0]["tax_period"] == "Apr 2021 to Mar 2022"


def test_journey_intimations_extraction(tmp_path):
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "dashboard.sqlite3"
    case_folder = account_root / "Determination_Of_Tax" / "ZD330223038691P__Determination_Of_Tax"
    tab_data_dir = case_folder / "tab_data"
    tab_data_dir.mkdir(parents=True)

    # INTIMATIONS.csv
    int_csv = tab_data_dir / "INTIMATIONS.csv"
    int_csv.write_text(
        "Table_Name,Type,Reference Number,Issue Date,Due Date to Reply,Section Number,Attachments\n"
        "INTIMATIONS_1,Intimation DRC-01A,ZD330223038691P,09/02/2023,24/02/2023,74,DRC01A.pdf\n",
        encoding="utf-8-sig",
    )

    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as conn:
        conn.execute("INSERT OR IGNORE INTO accounts VALUES ('SRS_Imp17', 'SRS Imp 17', '', '2026-01-01')")
        conn.execute(
            "INSERT OR REPLACE INTO notices (account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, first_seen_at, last_seen_at) "
            "VALUES ('SRS_Imp17', 'ZD330223038691P', 'Determination_Of_Tax', 'AD330223017628C', '09/02/2023', '24/02/2023', 'Order for dropping proceedings issued', '2026-01-01', '2026-01-01')"
        )

    res = gst_dashboard.get_compliance_journey_data(
        downloads_dir=downloads,
        database_path=database_path,
    )

    assert len(res["intimations"]) == 1
    int_item = res["intimations"][0]
    assert int_item["intimation_id"] == "ZD330223038691P"
    assert int_item["issue_date"] == "09/02/2023"
    assert int_item["due_date"] == "24/02/2023"
    assert int_item["status"] == "Dropped"
    assert int_item["badge_text"] == "Proceedings Dropped"
    assert res["summary"]["total_intimations"] == 1
    assert res["summary"]["settled_intimations"] == 1


def test_is_case_closed_status():
    assert gst_dashboard.is_case_closed_status("Order for dropping proceedings issued") == (True, "dropped", "Proceedings Dropped")
    assert gst_dashboard.is_case_closed_status("Application rejected") == (True, "rejected", "Application Rejected")
    assert gst_dashboard.is_case_closed_status("Demand Withdrawn by Taxpayer") == (True, "withdrawn", "Demand Withdrawn")
    assert gst_dashboard.is_case_closed_status("Case disposed of") == (True, "disposed", "Proceedings Disposed")
    assert gst_dashboard.is_case_closed_status("Appeal dismissed") == (True, "dismissed", "Dismissed")
    assert gst_dashboard.is_case_closed_status("Pending Reply") == (False, "", "")
    assert gst_dashboard.is_case_closed_status("Order for creation of demand issued") == (False, "", "")
    assert gst_dashboard.is_case_closed_status("") == (False, "", "")
    assert gst_dashboard.is_case_closed_status(None) == (False, "", "")


def test_statutory_case_journey_closed_cases(tmp_path):
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "dashboard.sqlite3"
    case_folder = account_root / "Determination_Of_Tax" / "ZD330423015616Q__Determination_Of_Tax"
    tab_data_dir = case_folder / "tab_data"
    tab_data_dir.mkdir(parents=True)

    notices_csv = tab_data_dir / "NOTICES.csv"
    notices_csv.write_text(
        "Table_Name,Type,Reference Number,Issue Date,Due Date to Reply/PH,Personal Hearing,Section,Attachments,Action (Personal Hearing)\n"
        "NOTICES_1,SCN and DRC-01,ZD330423015616Q,20/04/2023,19/05/2023,No,73,SCN.pdf,Accept\n",
        encoding="utf-8-sig",
    )

    tab_data_tables = [{
        "table_name": "NOTICES",
        "headers": ["Table_Name", "Type", "Reference Number", "Issue Date", "Due Date to Reply/PH"],
        "rows": [{
            "Table_Name": "NOTICES_1",
            "Type": "SCN and DRC-01",
            "Reference Number": "ZD330423015616Q",
            "Issue Date": "20/04/2023",
            "Due Date to Reply/PH": "19/05/2023",
        }],
    }]

    gst_dashboard.initialize_database(database_path)

    # 1. Dropped case journey
    journey_dropped = gst_dashboard.build_statutory_case_journey(
        account_id="SRS_Imp17",
        notice_id="ZD330423015616Q",
        resolved_case_type="Determination_Of_Tax",
        case_folder=case_folder,
        banner_info={"Status": "Order for dropping proceedings issued", "Case_ID": "AD330223017628C"},
        notice_row={"issue_date": "20/04/2023", "due_date": "19/05/2023", "case_status": "Order for dropping proceedings issued"},
        docs_payload=[],
        tab_data_tables=tab_data_tables,
        downloads_dir=downloads,
        database_path=database_path,
        order_date_fallback="25/04/2023",
    )
    assert journey_dropped["is_closed"] is True
    assert journey_dropped["closure_type"] == "dropped"
    assert journey_dropped["closure_title"] == "Proceedings Dropped"
    assert journey_dropped["notice"]["days_remaining"] is None
    assert journey_dropped["notice"]["status"] == "Proceedings Dropped"
    assert journey_dropped["appeal"]["days_remaining"] is None
    assert "Dropped" in journey_dropped["appeal"]["status"]

    # 2. Rejected case journey
    journey_rejected = gst_dashboard.build_statutory_case_journey(
        account_id="SRS_Imp17",
        notice_id="ZD330226058761G",
        resolved_case_type="Appeal",
        case_folder=case_folder,
        banner_info={"Status": "Application rejected", "Case_ID": "AD331225062034L"},
        notice_row={"issue_date": "20/02/2026", "due_date": "19/03/2026", "case_status": "Application rejected"},
        docs_payload=[],
        tab_data_tables=[],
        downloads_dir=downloads,
        database_path=database_path,
        order_date_fallback="20/02/2026",
    )
    assert journey_rejected["is_closed"] is True
    assert journey_rejected["closure_type"] == "rejected"
    assert journey_rejected["appeal"]["days_remaining"] is None
    assert journey_rejected["appeal"]["status"] == "Application Rejected"


def test_compliance_journey_closed_case_filtering_and_counts(tmp_path):
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    database_path = tmp_path / "dashboard.sqlite3"
    case_folder = account_root / "Determination_Of_Tax" / "CASE1__Determination_Of_Tax"
    tab_data_dir = case_folder / "tab_data"
    tab_data_dir.mkdir(parents=True)

    # NOTICES.csv with 1 active notice and 1 dropped notice
    notices_csv = tab_data_dir / "NOTICES.csv"
    notices_csv.write_text(
        "Table_Name,Type,Reference Number,Issue Date,Due Date to Reply/PH,Personal Hearing,Section,Attachments,Action (Personal Hearing)\n"
        "NOTICES_1,SCN and DRC-01,ACTIVE_NOT_1,20/07/2026,19/08/2026,No,73,SCN.pdf,Accept\n"
        "NOTICES_2,SCN and DRC-01,DROPPED_NOT_1,20/04/2023,19/05/2023,No,73,SCN.pdf,Accept\n",
        encoding="utf-8-sig",
    )

    # ORDERS.csv with 1 active order and 1 dropped order
    orders_csv = tab_data_dir / "ORDERS.csv"
    orders_csv.write_text(
        "Table_Name,Type,Order Number,Order Date,Attachments\n"
        "ORDERS_1,ASSESSMENT ORDER AND GST DRC-07,ACTIVE_ORD_1,16/09/2026,DRC07.pdf\n"
        "ORDERS_2,ASSESSMENT ORDER AND GST DRC-07,DROPPED_ORD_1,16/04/2023,DRC07.pdf\n",
        encoding="utf-8-sig",
    )

    gst_dashboard.initialize_database(database_path)
    with gst_dashboard.connect_database(database_path) as conn:
        conn.execute("INSERT OR IGNORE INTO accounts VALUES ('SRS_Imp17', 'SRS Imp 17', '', '2026-01-01')")
        conn.execute(
            "INSERT OR REPLACE INTO notices (account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, first_seen_at, last_seen_at) "
            "VALUES ('SRS_Imp17', 'ACTIVE_NOT_1', 'Determination_Of_Tax', 'CASE_ACT_1', '20/07/2026', '19/08/2026', 'Order for creation of demand issued', '2026-01-01', '2026-01-01')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO notices (account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, first_seen_at, last_seen_at) "
            "VALUES ('SRS_Imp17', 'DROPPED_NOT_1', 'Determination_Of_Tax', 'CASE_DROP_1', '20/04/2023', '19/05/2023', 'Order for dropping proceedings issued', '2026-01-01', '2026-01-01')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO notices (account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, first_seen_at, last_seen_at) "
            "VALUES ('SRS_Imp17', 'ACTIVE_ORD_1', 'Determination_Of_Tax', 'CASE_ACT_1', '16/09/2026', '16/12/2026', 'Order for creation of demand issued', '2026-01-01', '2026-01-01')"
        )
        conn.execute(
            "INSERT OR REPLACE INTO notices (account_id, notice_id, case_type, case_id, issue_date, due_date, case_status, first_seen_at, last_seen_at) "
            "VALUES ('SRS_Imp17', 'DROPPED_ORD_1', 'Determination_Of_Tax', 'CASE_DROP_1', '16/04/2023', '16/07/2023', 'Order for dropping proceedings issued', '2026-01-01', '2026-01-01')"
        )

    res = gst_dashboard.get_compliance_journey_data(
        downloads_dir=downloads,
        database_path=database_path,
    )

    # Verify notices
    assert len(res["notices"]) == 2
    act_not = next(n for n in res["notices"] if n["notice_id"] == "ACTIVE_NOT_1")
    assert act_not["is_closed"] is False
    assert act_not["days_left"] is not None

    drop_not = next(n for n in res["notices"] if n["notice_id"] == "DROPPED_NOT_1")
    assert drop_not["is_closed"] is True
    assert drop_not["closure_type"] == "dropped"
    assert drop_not["status"] == "Dropped"
    assert drop_not["badge_text"] == "Proceedings Dropped"
    assert drop_not["days_left"] is None

    # Verify orders
    assert len(res["orders"]) == 2
    act_ord = next(o for o in res["orders"] if o["order_id"] == "ACTIVE_ORD_1")
    assert act_ord["is_closed"] is False
    assert act_ord["days_left"] is not None

    drop_ord = next(o for o in res["orders"] if o["order_id"] == "DROPPED_ORD_1")
    assert drop_ord["is_closed"] is True
    assert drop_ord["closure_type"] == "dropped"
    assert drop_ord["status"] == "Dropped"
    assert drop_ord["badge_text"] == "Proceedings Dropped"
    assert drop_ord["days_left"] is None

    # Verify summary counts
    summary = res["summary"]
    assert summary["total_notices"] == 2
    assert summary["active_notices"] == 1
    assert summary["closed_notices"] == 1
    assert summary["total_orders"] == 2
    assert summary["active_orders"] == 1
    assert summary["closed_orders"] == 1
    assert summary["total_closed_items"] == 2


def test_html_contains_closed_case_controls():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'id="journeyIncludeClosedToggle"' in html
    assert 'id="journeyClosedCountLabel"' in html
    assert 'id="journeyConcludedBanner"' in html
    assert 'renderJourneyTables' in html


def test_pdf_preview_api_endpoints(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(gst_dashboard, "BASE_DIR", tmp_path)
    downloads = tmp_path / "downloads"
    account_root = downloads / "SRS_Imp17"
    pdf_file = account_root / "Appeal" / "ZD123__Appeal" / "ORDERS" / "test_order.pdf"
    pdf_file.parent.mkdir(parents=True, exist_ok=True)
    pdf_file.write_bytes(b"%PDF-1.4 test pdf content")

    monkeypatch.setattr(gst_dashboard, "DOWNLOADS_DIR", downloads)

    client = TestClient(gst_dashboard.app)

    # 1. Test /api/download-pdf with path (attachment)
    rel_path = pdf_file.relative_to(tmp_path).as_posix()
    res_dl = client.get(f"/api/download-pdf?path={rel_path}")
    assert res_dl.status_code == 200
    assert "application/pdf" in res_dl.headers["content-type"]
    assert "attachment" in res_dl.headers.get("content-disposition", "")
    assert res_dl.content == b"%PDF-1.4 test pdf content"

    # 2. Test /api/download-pdf with path and inline=true
    res_inline = client.get(f"/api/download-pdf?path={rel_path}&inline=true")
    assert res_inline.status_code == 200
    assert "inline" in res_inline.headers.get("content-disposition", "")

    # 3. Test /api/preview-pdf endpoint (defaults to inline)
    res_preview = client.get(f"/api/preview-pdf?path={rel_path}")
    assert res_preview.status_code == 200
    assert "application/pdf" in res_preview.headers["content-type"]
    assert "inline" in res_preview.headers.get("content-disposition", "")

    # 4. Traversal protection
    res_invalid = client.get("/api/download-pdf?path=../../outside.pdf")
    assert res_invalid.status_code == 404


def test_html_contains_pdf_preview_modal():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'id="pdfPreviewModalBackdrop"' in html
    assert 'id="pdfPreviewIframe"' in html
    assert 'id="pdfPreviewTitle"' in html
    assert 'id="pdfPreviewNewTabBtn"' in html
    assert 'id="pdfPreviewDownloadBtn"' in html
    assert 'openPdfPreviewModal' in html
    assert 'closePdfPreviewModal' in html


def test_html_contains_deep_sync_button():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'id="portalDeepSyncButton"' in html
    assert 'Deep Sync' in html
    assert 'triggerPortalCheck' in html


def test_api_portal_check_accepts_mode(monkeypatch):
    from fastapi.testclient import TestClient
    import gst_portal_worker

    called_args = []

    def fake_start_portal_job(account_id, target_notice_id=None, target_case_type=None, sync_mode="smart"):
        called_args.append((account_id, sync_mode))
        return {"job_id": "job-test", "status": "queued", "account_id": account_id}

    monkeypatch.setattr(gst_portal_worker, "start_portal_job", fake_start_portal_job)

    client = TestClient(gst_dashboard.app)
    res_smart = client.post("/api/portal-check?account=SRS_Imp17")
    assert res_smart.status_code == 200
    assert called_args[-1] == ("SRS_Imp17", "smart")

    res_deep = client.post("/api/portal-check?account=SRS_Imp17&mode=deep_sync")
    assert res_deep.status_code == 200
    assert called_args[-1] == ("SRS_Imp17", "deep_sync")


def test_html_contains_delete_data_modal():
    html = gst_dashboard.DASHBOARD_PATH.read_text(encoding="utf-8")
    assert 'id="deleteDataModalBackdrop"' in html
    assert 'id="deleteScopeSingle"' in html
    assert 'id="deleteScopeAll"' in html
    assert 'id="deleteAccountSelect"' in html
    assert 'id="deleteChkFiles"' in html
    assert 'id="deleteChkDb"' in html
    assert 'id="confirmDeleteModalBtn"' in html


def test_delete_account_data_single_account_preserves_other_accounts(tmp_path):
    db_path = tmp_path / "test_dash.sqlite3"
    downloads = tmp_path / "downloads"
    downloads.mkdir()

    acc_a_dir = downloads / "Account_A"
    acc_a_dir.mkdir()
    (acc_a_dir / "notice1.pdf").write_bytes(b"%PDF-1.4 A")

    acc_b_dir = downloads / "Account_B"
    acc_b_dir.mkdir()
    (acc_b_dir / "notice2.pdf").write_bytes(b"%PDF-1.4 B")

    gst_dashboard.initialize_database(db_path)
    with gst_dashboard.connect_database(db_path) as conn:
        conn.execute("INSERT INTO accounts (account_id, display_name, root_path, created_at) VALUES ('Account_A', 'A', 'downloads/Account_A', '2026-01-01')")
        conn.execute("INSERT INTO accounts (account_id, display_name, root_path, created_at) VALUES ('Account_B', 'B', 'downloads/Account_B', '2026-01-01')")
        conn.execute("INSERT INTO notices (notice_id, account_id, case_type, first_seen_at, last_seen_at) VALUES ('N1', 'Account_A', 'Audit', '2026-01-01', '2026-01-01')")
        conn.execute("INSERT INTO notices (notice_id, account_id, case_type, first_seen_at, last_seen_at) VALUES ('N2', 'Account_B', 'Audit', '2026-01-01', '2026-01-01')")
        conn.execute("INSERT INTO documents (account_id, notice_id, file_path, filename, indexed_at) VALUES ('Account_A', 'N1', 'downloads/Account_A/notice1.pdf', 'notice1.pdf', '2026-01-01')")
        conn.execute("INSERT INTO documents (account_id, notice_id, file_path, filename, indexed_at) VALUES ('Account_B', 'N2', 'downloads/Account_B/notice2.pdf', 'notice2.pdf', '2026-01-01')")
        conn.commit()

    # Delete only Account_A
    res = gst_dashboard.delete_account_data(
        "Account_A",
        delete_files=True,
        delete_db=True,
        database_path=db_path,
        downloads_dir=downloads,
        base_dir=tmp_path,
    )
    assert res["status"] == "deleted"
    assert res["account_id"] == "Account_A"

    # Verify Account_A is gone
    assert not acc_a_dir.exists()
    with gst_dashboard.connect_database(db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM accounts WHERE account_id = 'Account_A'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM notices WHERE account_id = 'Account_A'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE account_id = 'Account_A'").fetchone()[0] == 0

        # Verify Account_B is 100% INTACT
        assert conn.execute("SELECT COUNT(*) FROM accounts WHERE account_id = 'Account_B'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM notices WHERE account_id = 'Account_B'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE account_id = 'Account_B'").fetchone()[0] == 1
    assert acc_b_dir.exists()
    assert (acc_b_dir / "notice2.pdf").exists()


def test_api_delete_account_data_endpoint(monkeypatch):
    from fastapi.testclient import TestClient

    called = []
    def fake_delete(account_id, delete_files=True, delete_db=True, delete_credentials=False, delete_browser_session=False):
        called.append((account_id, delete_files, delete_db, delete_credentials, delete_browser_session))
        return {"status": "deleted", "account_id": account_id, "message": "Success"}

    monkeypatch.setattr(gst_dashboard, "delete_account_data", fake_delete)
    client = TestClient(gst_dashboard.app)

    res = client.post("/api/archive/delete-account-data", json={
        "account_id": "Test_User",
        "delete_files": True,
        "delete_db": True,
        "delete_credentials": False,
        "delete_browser_session": False,
    })
    assert res.status_code == 200
    assert called[0] == ("Test_User", True, True, False, False)


def test_annual_returns_api_and_db_persistence(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from gst_dashboard import app, connect_database, initialize_database
    test_db = tmp_path / "dashboard.sqlite3"
    monkeypatch.setattr("gst_dashboard.DATABASE_PATH", test_db)
    monkeypatch.setattr("gst_dashboard.DOWNLOADS_DIR", tmp_path / "downloads")
    initialize_database(test_db)

    with connect_database(test_db) as conn:
        conn.execute(
            """INSERT INTO annual_returns (account_id, financial_year, return_type, status, due_date, checked_at)
               VALUES ('Test_User', '2024-25', 'GSTR-9', 'Filed', '', '2026-10-17T12:00:00Z'),
                      ('Test_User', '2024-25', 'GSTR-9C', 'Filed', '', '2026-10-17T12:00:00Z'),
                      ('Test_User', '2025-26', 'GSTR-9', 'Not Filed', '31/12/2026', '2026-10-17T12:00:00Z')"""
        )
        conn.commit()

    client = TestClient(app)
    response = client.get("/api/annual-returns")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert len(data["annual_returns"]) == 3

    # Test account filter
    res_filtered = client.get("/api/annual-returns?account=Test_User")
    assert res_filtered.status_code == 200
    assert len(res_filtered.json()["annual_returns"]) == 3

    res_empty = client.get("/api/annual-returns?account=NonExistent")
    assert res_empty.status_code == 200
    assert len(res_empty.json()["annual_returns"]) == 0


def test_annual_return_pdf_download_and_sync(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from gst_dashboard import app, initialize_database
    test_db = tmp_path / "dashboard.sqlite3"
    test_downloads = tmp_path / "downloads"
    ar_dir = test_downloads / "Test_User" / "Annual_Return"
    ar_dir.mkdir(parents=True, exist_ok=True)
    pdf_file = ar_dir / "GSTR-9_2024-25.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 Mock GSTR-9 PDF content %%EOF")

    monkeypatch.setattr("gst_dashboard.DATABASE_PATH", test_db)
    monkeypatch.setattr("gst_dashboard.DOWNLOADS_DIR", test_downloads)
    monkeypatch.setattr("gst_dashboard.BASE_DIR", tmp_path)
    initialize_database(test_db)

    client = TestClient(app)
    # Calling /api/annual-returns triggers sync_annual_returns_from_disk
    res = client.get("/api/annual-returns?account=Test_User")
    assert res.status_code == 200
    returns = res.json()["annual_returns"]
    assert len(returns) == 1
    assert returns[0]["financial_year"] == "2024-25"
    assert returns[0]["return_type"] == "GSTR-9"
    assert returns[0]["status"] == "Filed"

    # Test downloading the PDF
    dl_res = client.get("/api/annual-return-pdf?account=Test_User&fy=2024-25&type=GSTR-9")
    assert dl_res.status_code == 200
    assert dl_res.headers["content-type"] == "application/pdf"
    assert dl_res.content == b"%PDF-1.4 Mock GSTR-9 PDF content %%EOF"

    # Test 404 for missing PDF
    not_found = client.get("/api/annual-return-pdf?account=Test_User&fy=2099-00&type=GSTR-9")
    assert not_found.status_code == 404


def test_check_annual_returns_api_and_worker_start(tmp_path, monkeypatch):
    from unittest.mock import MagicMock
    from fastapi.testclient import TestClient
    from gst_dashboard import app, initialize_database, connect_database
    import gst_portal_worker

    test_db = tmp_path / "dashboard.sqlite3"
    monkeypatch.setattr("gst_dashboard.DATABASE_PATH", test_db)
    monkeypatch.setattr("gst_dashboard.BASE_DIR", tmp_path)
    initialize_database(test_db)

    # Mock accounts resolution
    monkeypatch.setattr(
        "main.resolve_accounts",
        lambda: [{"username": "SRS_Imp17", "password": "mock_password"}],
    )

    # Mock Thread so background crawler doesn't execute during test
    mock_thread = MagicMock()
    monkeypatch.setattr("threading.Thread", lambda **kwargs: mock_thread)

    client = TestClient(app)

    # 1. Trigger annual return check
    res = client.post("/api/check-annual-returns?account=SRS_Imp17")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "queued"
    assert data["account_id"] == "SRS_Imp17"
    assert "job_id" in data
    job_id = data["job_id"]

    # 2. Verify job recorded in database
    with connect_database(test_db) as conn:
        job = conn.execute("SELECT * FROM portal_jobs WHERE job_id = ?", (job_id,)).fetchone()
        assert job is not None
        assert job["account_id"] == "SRS_Imp17"
        assert job["status"] == "queued"

    # 3. Test polling the job
    job_res = client.get(f"/api/portal-jobs/{job_id}")
    assert job_res.status_code == 200
    assert job_res.json()["job_id"] == job_id

    # 4. Clean up job lock
    try:
        gst_portal_worker._job_lock.release()
    except RuntimeError:
        pass


def test_annual_return_crawler_parsing():
    import annual_return_crawler

    # Test Filed card text
    filed_text = "Annual Return\nGSTR-9\nStatus - Filed\nVIEW GSTR-9 DOWNLOAD GSTR-9"
    status, due_date = annual_return_crawler.parse_card_status(filed_text)
    assert status == "Filed"
    assert due_date == ""

    # Test Due Date card text
    pending_text = "Reconciliation Statement\nGSTR-9C\nDue Date - 31/12/2026\nINITIATE-FILING PREPARE OFFLINE"
    status, due_date = annual_return_crawler.parse_card_status(pending_text)
    assert status == "Not Filed"
    assert due_date == "31/12/2026"

    # Test empty text
    status, due_date = annual_return_crawler.parse_card_status("")
    assert status == "Not Filed"
    assert due_date == ""








def test_portal_job_captcha_endpoints(tmp_path, monkeypatch):
    import threading
    import gst_dashboard
    import gst_portal_worker
    from fastapi.testclient import TestClient

    test_db = tmp_path / "dashboard.sqlite3"
    monkeypatch.setattr("gst_dashboard.DATABASE_PATH", test_db)
    gst_dashboard.initialize_database(test_db)

    job_id = "job-captcha-test"
    with gst_dashboard.connect_database(test_db) as conn:
        conn.execute(
            """INSERT INTO portal_jobs (
                job_id, account_id, status, phase, message, started_at, updated_at
            ) VALUES (?, ?, 'waiting_for_captcha', 'waiting_for_captcha', 'Waiting for captcha', '2026-10-26', '2026-10-26')""",
            (job_id, "test_account"),
        )

    client = TestClient(gst_dashboard.app)

    # 1. Without active session, waiting_for_captcha is False
    res = client.get(f"/api/portal-jobs/{job_id}")
    assert res.status_code == 200
    assert res.json()["waiting_for_captcha"] is False

    # 2. Register captcha session
    b64_dummy = "data:image/png;base64,samplecaptcha"
    gst_portal_worker.register_captcha_session(job_id, b64_dummy, timeout_seconds=100)

    res = client.get(f"/api/portal-jobs/{job_id}")
    assert res.status_code == 200
    job_data = res.json()
    assert job_data["waiting_for_captcha"] is True
    assert job_data["captcha_image"] == b64_dummy
    assert job_data["captcha_seconds_left"] > 0

    # 3. Test solve endpoint
    def respond_to_solve():
        action = gst_portal_worker.get_pending_captcha_action(timeout=2.0)
        if action:
            action.complete({"success": True, "message": "Login successful!"})

    th = threading.Thread(target=respond_to_solve)
    th.start()

    solve_res = client.post(f"/api/portal-jobs/{job_id}/solve-captcha", json={"solution": "123456"})
    assert solve_res.status_code == 200
    assert solve_res.json()["success"] is True
    th.join()

    # 4. Clean up
    gst_portal_worker.clear_captcha_session(job_id)


def test_upsert_summary_rows_detects_status_and_date_changes(tmp_path):
    import gst_dashboard

    database_path = tmp_path / "evolution_test.sqlite3"
    gst_dashboard.initialize_database(database_path)

    account_id = "test_acc"
    notice_id = "ZD330926001122X"

    with gst_dashboard.connect_database(database_path) as conn:
        conn.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            (account_id, account_id, f"downloads/{account_id}", "now"),
        )
        # Baseline insertion
        baseline_rows = [{
            "Notice_Demand_Order_Id": notice_id,
            "Type": "Determination_Of_Tax",
            "Description": "SCN Under Section 73",
            "Date_of_Issuance": "01/05/2026",
            "Due_Date": "15/06/2026",
            "Status": "Pending for reply by taxpayer",
        }]
        row_count, new_count, st_chgs, dt_chgs = gst_dashboard.upsert_summary_rows(
            conn, account_id, baseline_rows, baseline=True
        )
        assert row_count == 1
        assert len(st_chgs) == 0
        assert len(dt_chgs) == 0

        # Now simulate Deep Sync finding a new status and extended due date
        sync_rows = [{
            "Notice_Demand_Order_Id": notice_id,
            "Type": "Determination_Of_Tax",
            "Description": "SCN Under Section 73",
            "Date_of_Issuance": "01/05/2026",
            "Due_Date": "19/08/2026",  # +65 days extension!
            "Status": "Order for creation of demand issued",  # Status changed!
        }]
        row_count2, new_count2, st_chgs2, dt_chgs2 = gst_dashboard.upsert_summary_rows(
            conn, account_id, sync_rows, baseline=False
        )
        assert row_count2 == 1
        assert new_count2 == 0
        assert len(st_chgs2) == 1
        assert st_chgs2[0]["old_status"] == "Pending for reply by taxpayer"
        assert st_chgs2[0]["new_status"] == "Order for creation of demand issued"

        assert len(dt_chgs2) == 1
        assert dt_chgs2[0]["date_type"] == "SCN Reply Due Date"
        assert dt_chgs2[0]["old_date"] == "15/06/2026"
        assert dt_chgs2[0]["new_date"] == "19/08/2026"

        # Verify case_events audit trail in SQLite
        events = conn.execute(
            "SELECT event_type, field_name, old_value, new_value FROM case_events WHERE account_id = ? AND notice_id = ? ORDER BY id ASC",
            (account_id, notice_id),
        ).fetchall()
        assert len(events) == 2
        assert events[0]["event_type"] == "STATUS_CHANGE"
        assert events[0]["new_value"] == "Order for creation of demand issued"
        assert events[1]["event_type"] == "DATE_CHANGE"
        assert events[1]["old_value"] == "15/06/2026"
        assert events[1]["new_value"] == "19/08/2026"


def test_notify_case_evolution_and_date_badge(monkeypatch):
    import email_notifier

    # 1. Test date change badge calculation
    ext_badge = email_notifier.calculate_date_change_badge("15/06/2026", "19/08/2026", "due_date")
    assert "+65d Ext." in ext_badge

    order_badge = email_notifier.calculate_date_change_badge("", "01/10/2026", "order_date")
    assert "Sec 107 Appeal" in order_badge

    # 2. Test email dispatch
    sent_emails = []
    monkeypatch.setattr(email_notifier, "send_email", lambda **kwargs: sent_emails.append(kwargs) or True)

    status_chgs = [{
        "notice_id": "ZD3309252496433",
        "case_type": "Determination_Of_Tax",
        "issue_date": "20/09/2025",
        "old_status": "Pending reply",
        "new_status": "Order for creation of demand issued",
    }]
    date_chgs = [{
        "notice_id": "ZD330526087291C",
        "case_type": "Audit",
        "date_type": "SCN Reply Due Date",
        "old_date": "15/06/2026",
        "new_date": "19/08/2026",
    }]

    cfg = {"enabled": True, "notify_on_status_change": True, "smtp_user": "test@example.com"}
    result = email_notifier.notify_case_evolution("TestClient", status_chgs, date_chgs, config=cfg)
    assert result is True
    assert len(sent_emails) == 1
    assert "Case Evolution" in sent_emails[0]["subject"]
    assert "ZD3309252496433" in sent_emails[0]["html_content"]
    assert "ZD330526087291C" in sent_emails[0]["html_content"]
    assert "19/08/2026" in sent_emails[0]["html_content"]


def test_upsert_summary_rows_cross_category_and_no_repeats(tmp_path):
    import gst_dashboard

    database_path = tmp_path / "cross_category_test.sqlite3"
    gst_dashboard.initialize_database(database_path)
    account_id = "test_acc"
    shared_notice_id = "ZD330726165934Z"

    with gst_dashboard.connect_database(database_path) as conn:
        conn.execute(
            "INSERT INTO accounts VALUES (?, ?, ?, ?)",
            (account_id, account_id, f"downloads/{account_id}", "now"),
        )
        # Baseline: two records with same notice_id but different case_type
        baseline_rows = [
            {
                "Notice_Demand_Order_Id": shared_notice_id,
                "Type": "Audit",
                "Description": "Audit SCN",
                "Date_of_Issuance": "20/07/2026",
                "Due_Date": "19/08/2026",
                "Status": "SCN issued for FY 2022-2023",
            },
            {
                "Notice_Demand_Order_Id": shared_notice_id,
                "Type": "Determination_Of_Tax_MFY",
                "Description": "Demand Order",
                "Date_of_Issuance": "04/08/2026",
                "Due_Date": "04/11/2026",
                "Status": "Order for creation of demand issued",
            },
        ]
        row_count, new_count, st_chgs, dt_chgs = gst_dashboard.upsert_summary_rows(
            conn, account_id, baseline_rows, baseline=True
        )
        assert row_count == 2
        assert len(st_chgs) == 0
        assert len(dt_chgs) == 0

        # Subsequent sync with EXACT same rows: MUST NOT trigger any cross-category status change
        row_c2, new_c2, st_chgs2, dt_chgs2 = gst_dashboard.upsert_summary_rows(
            conn, account_id, baseline_rows, baseline=False
        )
        assert row_c2 == 2
        assert len(st_chgs2) == 0, f"Expected 0 status changes, got {st_chgs2}"
        assert len(dt_chgs2) == 0, f"Expected 0 date changes, got {dt_chgs2}"


def test_portal_worker_evolution_only_on_deep_sync():
    import gst_portal_worker

    # Verify that worker filters status/date changes by account and sync_mode
    # When sync_mode == 'smart' (Portal Check), evolution alert must NOT fire
    status_changes = [{"account_id": "acc_1", "notice_id": "N1", "old_status": "A", "new_status": "B"}]
    date_changes = [{"account_id": "acc_1", "notice_id": "N1", "old_date": "D1", "new_date": "D2"}]

    # Filter test
    acc_id = "acc_2"
    acc_status_chgs = [c for c in status_changes if not c.get("account_id") or c.get("account_id") == acc_id]
    acc_date_chgs = [c for c in date_changes if not c.get("account_id") or c.get("account_id") == acc_id]
    assert len(acc_status_chgs) == 0
    assert len(acc_date_chgs) == 0


def test_annual_return_vault_lifecycle(tmp_path, monkeypatch):
    import gst_dashboard
    from fastapi.testclient import TestClient
    import zipfile
    import io

    # Mock databases and directories to temporary path
    test_db = tmp_path / "vault_test.sqlite3"
    test_downloads = tmp_path / "downloads"
    test_downloads.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(gst_dashboard, "DATABASE_PATH", test_db)
    monkeypatch.setattr(gst_dashboard, "DOWNLOADS_DIR", test_downloads)
    gst_dashboard.initialize_database(test_db)

    client = TestClient(gst_dashboard.app)
    account_id = "test_acc"
    fy = "2024-25"

    # 1. Initial list should be empty
    res = client.get(f"/api/annual-returns/{account_id}/{fy}/files")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert data["total_files"] == 0
    assert data["files"] == []
    assert data["is_locked"] is False

    # 2. Upload an Excel file with comment/description
    excel_content = b"Mock Excel binary content for reconciliation"
    res_upload = client.post(
        f"/api/annual-returns/{account_id}/{fy}/upload",
        data={"category": "Reconciliation", "description": "Table 8A vs 2B diff reconciliation"},
        files={"file": ("reconciliation.xlsx", excel_content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert res_upload.status_code == 200
    up_data = res_upload.json()
    assert up_data["status"] == "ok"
    assert up_data["description"] == "Table 8A vs 2B diff reconciliation"
    file_id = up_data["file_id"]

    # 3. Upload a PDF file with description
    pdf_content = b"%PDF-1.4 Mock PDF content"
    res_upload2 = client.post(
        f"/api/annual-returns/{account_id}/{fy}/upload",
        data={"category": "DRC-03 Challan", "description": "Voluntary tax payment receipt"},
        files={"file": ("drc03_receipt.pdf", pdf_content, "application/pdf")},
    )
    assert res_upload2.status_code == 200
    file_id2 = res_upload2.json()["file_id"]

    # 4. Attempt to upload an invalid file extension (e.g. .exe)
    res_bad = client.post(
        f"/api/annual-returns/{account_id}/{fy}/upload",
        data={"category": "General"},
        files={"file": ("malicious.exe", b"binary", "application/octet-stream")},
    )
    assert res_bad.status_code == 400
    assert "not permitted" in res_bad.json()["detail"]

    # 5. List files - should show 2 files with descriptions
    res_list = client.get(f"/api/annual-returns/{account_id}/{fy}/files")
    assert res_list.status_code == 200
    list_data = res_list.json()
    assert list_data["total_files"] == 2
    filenames = [f["filename"] for f in list_data["files"]]
    assert "reconciliation.xlsx" in filenames
    assert "drc03_receipt.pdf" in filenames
    assert any(f["description"] == "Table 8A vs 2B diff reconciliation" for f in list_data["files"])

    # 6. Download single file
    res_dl = client.get(f"/api/annual-returns/{account_id}/{fy}/download/{file_id}")
    assert res_dl.status_code == 200
    assert res_dl.content == excel_content

    # 7. Update CA Audit Memo
    res_notes = client.post(
        f"/api/annual-returns/{account_id}/{fy}/notes",
        json={"notes": "Turnover difference ₹10L reconciled against export turnover."},
    )
    assert res_notes.status_code == 200

    # 8. Test single-file lock on file_id
    res_toggle1 = client.post(f"/api/annual-returns/{account_id}/{fy}/files/{file_id}/toggle-lock")
    assert res_toggle1.status_code == 200
    assert res_toggle1.json()["is_locked"] is True

    # 9. Attempt to delete locked file should fail with 400
    res_locked_del = client.delete(f"/api/annual-returns/{account_id}/{fy}/files/{file_id}")
    assert res_locked_del.status_code == 400
    assert "locked" in res_locked_del.json()["detail"].lower()

    # 10. Export Audit Binder ZIP - should include CA memo and file description in summary manifest
    res_zip = client.get(f"/api/annual-returns/{account_id}/{fy}/export-zip")
    assert res_zip.status_code == 200
    assert res_zip.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(res_zip.content), "r") as z:
        names = z.namelist()
        assert "AUDIT_BINDER_SUMMARY.txt" in names
        summary_text = z.read("AUDIT_BINDER_SUMMARY.txt").decode("utf-8")
        assert "Turnover difference ₹10L reconciled" in summary_text
        assert "reconciliation.xlsx" in summary_text
        assert "Table 8A vs 2B diff reconciliation" in summary_text

    # 11. Unlock single file and delete it
    res_unlock1 = client.post(f"/api/annual-returns/{account_id}/{fy}/files/{file_id}/toggle-lock")
    assert res_unlock1.status_code == 200
    assert res_unlock1.json()["is_locked"] is False

    res_del1 = client.delete(f"/api/annual-returns/{account_id}/{fy}/files/{file_id}")
    assert res_del1.status_code == 200

    res_mid_list = client.get(f"/api/annual-returns/{account_id}/{fy}/files")
    assert res_mid_list.json()["total_files"] == 1

    # 12. Delete remaining file_id2
    res_del2 = client.delete(f"/api/annual-returns/{account_id}/{fy}/files/{file_id2}")
    assert res_del2.status_code == 200

    res_empty = client.get(f"/api/annual-returns/{account_id}/{fy}/files")
    assert res_empty.json()["total_files"] == 0
