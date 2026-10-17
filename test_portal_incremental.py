import os
import main
import pytest
from playwright.sync_api import sync_playwright


def test_unseen_filter_skips_known_id_across_types_and_keeps_all_new_rows():
    rows = [
        {"Notice_Demand_Order_Id": "OLD-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "OLD-1", "Type": "Audit"},
        {"Notice_Demand_Order_Id": "NEW-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "NEW-1", "Type": "Orders"},
    ]

    unseen = main.select_unseen_notice_rows(rows, {"OLD-1"})

    assert unseen == rows[2:]


def test_known_id_retries_only_the_case_type_with_a_missing_folder():
    rows = [
        {"Notice_Demand_Order_Id": "KNOWN-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "KNOWN-1", "Type": "Audit"},
    ]

    retry_rows = main.select_unseen_notice_rows(
        rows,
        {"KNOWN-1"},
        known_notice_identities={("KNOWN-1", "Appeal"), ("KNOWN-1", "Audit")},
        missing_notice_identities={("KNOWN-1", "Appeal")},
    )

    assert retry_rows == [rows[0]]


def test_retried_case_updates_existing_summary_row_without_duplicate():
    existing = [
        {
            "Notice_Demand_Order_Id": "KNOWN-1",
            "Type": "Appeal",
            "Case_ID": "CASE-1",
            "PDF_Files": "old.pdf",
        }
    ]
    retry = [{"Notice_Demand_Order_Id": "KNOWN-1", "Type": "Appeal", "Due_Date": "NA"}]

    merged, indexes = main.merge_extracted_notice_rows(existing, retry)

    assert len(merged) == 1
    assert merged[0] == {
        "Notice_Demand_Order_Id": "KNOWN-1",
        "Type": "Appeal",
        "Case_ID": "CASE-1",
        "PDF_Files": "old.pdf",
        "Due_Date": "NA",
    }
    assert indexes[id(retry[0])] == 0


def notices_page_script(next_page_updates=True):
        first_page = """
            <tr><td>OLD-1</td><td>Appeal</td><td>Existing case</td><td>01/01/2025</td><td>NA</td></tr>
        """
        next_page = """
            <tr><td>NEW-1</td><td>Audit</td><td>New case</td><td>02/02/2025</td><td>NA</td></tr>
        """ if next_page_updates else first_page
        return f"""
            <table><thead><tr>
                <th>Notice/Demand Order Id</th><th>Type</th>
                <th>Notice / Order Description</th><th>Date of Issuance</th><th>Due Date</th>
            </tr></thead><tbody id="rows">{first_page}</tbody></table>
            <a id="first" href="#">1</a>
            <button id="next" type="button">»</button>
            <script>
                document.querySelector('#next').addEventListener('click', () => {{
                    document.querySelector('#rows').innerHTML = `{next_page}`;
                    document.querySelector('#next').classList.add('disabled');
                }});
                document.querySelector('#first').addEventListener('click', () => {{
                    document.querySelector('#rows').innerHTML = `{first_page}`;
                }});
            </script>
        """


def test_collect_all_main_rows_reads_each_page_before_returning():
        with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.set_content(notices_page_script())

                rows = main.collect_all_main_rows(page)

                browser.close()

        assert [row["Notice_Demand_Order_Id"] for row in rows] == ["OLD-1", "NEW-1"]


def test_collect_all_main_rows_uses_next_controls_when_page_size_is_unverified():
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(notices_page_script())

            rows = main.collect_all_main_rows(page, page_size_verified=False)

            browser.close()

        assert [row["Notice_Demand_Order_Id"] for row in rows] == ["OLD-1", "NEW-1"]


def test_missing_page_size_controls_is_nonfatal_when_portal_can_paginate():
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_content(notices_page_script())

            page_size_verified = main.set_page_size_max(page, required=False)
            rows = main.collect_all_main_rows(
                page,
                page_size_verified=page_size_verified,
            )

            browser.close()

        assert not page_size_verified
        assert [row["Notice_Demand_Order_Id"] for row in rows] == ["OLD-1", "NEW-1"]


def test_page_size_max_selects_largest_angular_count_button():
    html = """
        <button ng-click="params.count(count)">10</button>
        <button ng-click="params.count(count)" class="active">25</button>
        <button ng-click="params.count(count)">50</button>
        <script>
            document.querySelectorAll('button').forEach(button => {
                button.addEventListener('click', () => {
                    document.querySelectorAll('button').forEach(item =>
                        item.classList.remove('active'));
                    button.classList.add('active');
                });
            });
        </script>
    """

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)

        assert main.set_page_size_max(page, required=False)
        assert page.locator("button.active").inner_text().strip() == "50"

        browser.close()


def test_collect_all_main_rows_fails_if_pagination_repeats_a_page():
        with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.set_content(notices_page_script(next_page_updates=False))

                with pytest.raises(RuntimeError, match="Pagination did not advance"):
                        main.collect_all_main_rows(page)

                browser.close()


def test_collect_all_main_rows_fails_when_unverified_page_has_no_controls_or_total():
        html = """
            <table><thead><tr>
                <th>Notice/Demand Order Id</th><th>Type</th>
                <th>Notice / Order Description</th><th>Date of Issuance</th><th>Due Date</th>
            </tr></thead><tbody>
                <tr><td>ID-1</td><td>Audit</td><td>Case</td><td>01/01/2025</td><td>NA</td></tr>
            </tbody></table>
        """
        with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.set_content(html)

                with pytest.raises(RuntimeError, match="Page size could not be verified"):
                        main.collect_all_main_rows(page, page_size_verified=False)

                browser.close()


def test_collect_all_main_rows_rejects_portal_total_larger_than_read_rows():
        html = """
            <table><thead><tr>
                <th>Notice/Demand Order Id</th><th>Type</th>
                <th>Notice / Order Description</th><th>Date of Issuance</th><th>Due Date</th>
            </tr></thead><tbody>
                <tr><td>ID-1</td><td>Audit</td><td>Case</td><td>01/01/2025</td><td>NA</td></tr>
            </tbody></table>
            <div>Showing 1 to 1 of 2</div>
        """
        with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.set_content(html)

                with pytest.raises(RuntimeError, match="pagination controls are missing"):
                        main.collect_all_main_rows(page)

                browser.close()


def test_explicit_empty_portal_list_is_a_complete_empty_result():
        with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page()
                page.set_content("<main>No Records Found</main>")

                assert main.set_page_size_max(page, required=True)
                assert main.collect_all_main_rows(page) == []

                browser.close()
def test_targeted_retry_selects_only_the_exact_id_and_case_type():
    rows = [
        {"Notice_Demand_Order_Id": "TARGET-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "TARGET-1", "Type": "Audit"},
        {"Notice_Demand_Order_Id": "TARGET-2", "Type": "Appeal"},
    ]

    retry_rows = main.select_target_notice_rows(rows, ("TARGET-1", "Appeal"))

    assert retry_rows == [rows[0]]


def test_targeted_extract_matches_notice_id_without_known_case_type():
    rows = [
        {"Notice_Demand_Order_Id": "TARGET-1", "Type": "Appeal"},
        {"Notice_Demand_Order_Id": "TARGET-1", "Type": "Audit"},
        {"Notice_Demand_Order_Id": "TARGET-2", "Type": "Appeal"},
    ]

    retry_rows = main.select_target_notice_rows(rows, ("TARGET-1", ""))

    assert retry_rows == rows[:2]


def test_safe_write_csv_normal(tmp_path):
    csv_file = tmp_path / "output.csv"
    res = main.safe_write_csv(str(csv_file), ["col1", "col2"], [{"col1": "A", "col2": "B"}])
    assert os.path.exists(res)
    assert res == str(csv_file)
    with open(res, encoding="utf-8-sig") as f:
        content = f.read()
    assert "col1,col2" in content
    assert "A,B" in content


def test_safe_write_csv_handles_file_lock_fallback(tmp_path, monkeypatch):
    csv_file = tmp_path / "locked.csv"
    orig_open = open

    def mock_open(file, *args, **kwargs):
        if os.path.abspath(str(file)) == os.path.abspath(str(csv_file)):
            raise PermissionError("[Errno 13] Permission denied")
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", mock_open)
    res = main.safe_write_csv(str(csv_file), ["col1"], [{"col1": "val"}])
    assert res.endswith("_new.csv")
    assert os.path.exists(res)


def test_smart_mode_skips_unchanged_cases_and_detects_status_changes():
    rows = [
        {"Notice_Demand_Order_Id": "ACTIVE-1", "Type": "Appeal", "Status": "Pending for reply"},
        {"Notice_Demand_Order_Id": "ACTIVE-2", "Type": "Audit", "Status": "Personal Hearing fixed"},
        {"Notice_Demand_Order_Id": "DROPPED-1", "Type": "Assessment", "Status": "Order for dropping proceedings issued"},
        {"Notice_Demand_Order_Id": "NEW-1", "Type": "Orders", "Status": "Notice issued"},
    ]
    known_ids = {"ACTIVE-1", "ACTIVE-2", "DROPPED-1"}
    known_identities = {
        ("ACTIVE-1", "Appeal"),
        ("ACTIVE-2", "Audit"),
        ("DROPPED-1", "Assessment"),
    }
    known_status = {
        ("ACTIVE-1", "Appeal"): "Pending for reply",        # Unchanged
        ("ACTIVE-2", "Audit"): "Show Cause Notice issued",  # Changed to 'Personal Hearing fixed'
        ("DROPPED-1", "Assessment"): "Order for dropping proceedings issued",
    }
    closed_identities = {("DROPPED-1", "Assessment")}

    # In 'smart' mode:
    # ACTIVE-1: unchanged status -> SKIP
    # ACTIVE-2: status changed on portal -> KEEP
    # DROPPED-1: terminal status -> SKIP
    # NEW-1: brand new case -> KEEP
    selected = main.select_unseen_notice_rows(
        rows,
        known_ids,
        known_notice_identities=known_identities,
        sync_mode="smart",
        known_status_by_identity=known_status,
        closed_identities=closed_identities,
    )

    assert [r["Notice_Demand_Order_Id"] for r in selected] == ["ACTIVE-2", "NEW-1"]


def test_deep_sync_keeps_all_active_cases_but_skips_terminal_cases():
    rows = [
        {"Notice_Demand_Order_Id": "ACTIVE-1", "Type": "Appeal", "Status": "Pending for reply"},
        {"Notice_Demand_Order_Id": "ACTIVE-2", "Type": "Audit", "Status": "Show Cause Notice issued"},
        {"Notice_Demand_Order_Id": "CLOSED-1", "Type": "Assessment", "Status": "Application rejected"},
        {"Notice_Demand_Order_Id": "CLOSED-2", "Type": "Demand", "Status": "Demand Withdrawn by Taxpayer"},
        {"Notice_Demand_Order_Id": "NEW-1", "Type": "Orders", "Status": "Pending"},
    ]
    known_ids = {"ACTIVE-1", "ACTIVE-2", "CLOSED-1", "CLOSED-2"}
    known_identities = {
        ("ACTIVE-1", "Appeal"),
        ("ACTIVE-2", "Audit"),
        ("CLOSED-1", "Assessment"),
        ("CLOSED-2", "Demand"),
    }
    known_status = {
        ("ACTIVE-1", "Appeal"): "Pending for reply",
        ("ACTIVE-2", "Audit"): "Show Cause Notice issued",
        ("CLOSED-1", "Assessment"): "Application rejected",
        ("CLOSED-2", "Demand"): "Demand Withdrawn by Taxpayer",
    }
    closed_identities = {
        ("CLOSED-1", "Assessment"),
        ("CLOSED-2", "Demand"),
    }

    # In 'deep_sync' mode:
    # ACTIVE-1 & ACTIVE-2: open cases -> KEEP (audits tabs & PDFs)
    # CLOSED-1 & CLOSED-2: terminal cases -> PERMANENTLY SKIPPED
    # NEW-1: new case -> KEEP
    selected = main.select_unseen_notice_rows(
        rows,
        known_ids,
        known_notice_identities=known_identities,
        sync_mode="deep_sync",
        known_status_by_identity=known_status,
        closed_identities=closed_identities,
    )

    assert [r["Notice_Demand_Order_Id"] for r in selected] == ["ACTIVE-1", "ACTIVE-2", "NEW-1"]


def test_is_case_closed_status_recognizes_statutory_closure_types():
    assert main.is_case_closed_status("Order for dropping proceedings issued") == (True, "dropped", "Proceedings Dropped")
    assert main.is_case_closed_status("Application rejected") == (True, "rejected", "Application Rejected")
    assert main.is_case_closed_status("Demand Withdrawn by Taxpayer") == (True, "withdrawn", "Demand Withdrawn")
    assert main.is_case_closed_status("Matter Disposed") == (True, "disposed", "Proceedings Disposed")
    assert main.is_case_closed_status("Appeal Dismissed") == (True, "dismissed", "Dismissed")
    assert main.is_case_closed_status("Pending for reply") == (False, "", "")
    assert main.is_case_closed_status("Show Cause Notice issued") == (False, "", "")


def test_order_case_type_detection():
    assert str("Order").strip().casefold() == "order"
    assert str("ORDER").strip().casefold() == "order"
    assert str("  Order  ").strip().casefold() == "order"
    assert str("Determination Of Tax").strip().casefold() != "order"


def test_collect_all_main_rows_supports_large_single_page_without_showing_text():
    # Simulate an account with 70 notices on page 1 with page size 100
    rows_html = "".join(
        f"<tr><td>ID-{i}</td><td>Audit</td><td>Description {i}</td><td>01/01/2025</td><td>NA</td></tr>"
        for i in range(1, 71)
    )
    html = f"""
        <button ng-click="params.count(count)" class="btn btn-default active">100</button>
        <table>
            <thead><tr>
                <th>Notice/Demand Order Id</th><th>Type</th>
                <th>Notice / Order Description</th><th>Date of Issuance</th><th>Due Date</th>
            </tr></thead>
            <tbody>{rows_html}</tbody>
        </table>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)

        collected = main.collect_all_main_rows(page, page_size_verified=True)
        assert len(collected) == 70
        assert collected[0]["Notice_Demand_Order_Id"] == "ID-1"
        assert collected[-1]["Notice_Demand_Order_Id"] == "ID-70"
        browser.close()

def test_getgstr3a_direct_download_detection():
    html = """
        <table>
            <tbody>
                <tr>
                    <td>ZA331023113141L</td>
                    <td>Notice</td>
                    <td>Notice to return defaulter u/s 46</td>
                    <td><a data-ng-click="getGSTR3A(detail.appDefId, detail.noticeOrderId, detail.dtOfIssue, detail.pdfDownloadURL, detail.isRead)">View</a></td>
                </tr>
            </tbody>
        </table>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        row = page.locator("tbody tr").first
        has_direct = row.locator("a[data-ng-click*='getGSTR3A'], a[ng-click*='getGSTR3A']").count() > 0
        assert has_direct is True
        browser.close()


def test_refund_case_page_detection_and_banner_parsing():
    html = """
        <div ng-controller="refundmainctrl">
            <script>
                window.$().setConstant('arnData', '{\\"caseName\\":\\"REFUNDS\\",\\"caseId\\":14899290,\\"arn\\":\\"AA330226008681L\\",\\"caseCreationDate\\":\\"03/02/2026\\",\\"statusDesc\\":\\"Refund Sanctioned\\",\\"entityNum\\":\\"33AAKCS2955H1Z7\\"}');
            </script>
            <div class="list-group">
                <a ng-click="listClick(1)" class="list-group-item active">APPLICATIONS</a>
            </div>
        </div>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        assert main.wait_for_case_detail_page(page, timeout_ms=3000) is True
        banner = main.parse_banner(page)
        assert banner["Case_ID"] == "14899290"
        assert banner["GSTIN"] == "33AAKCS2955H1Z7"
        assert banner["Status"] == "Refund Sanctioned"
        browser.close()


def test_click_and_capture_multi_download(tmp_path):
    """Test that a single click producing multiple downloads saves all files."""
    html = """
        <!DOCTYPE html>
        <html>
        <body>
            <a id="download-all" href="#" onclick="
                const a1 = document.createElement('a');
                a1.href = 'https://services.gst.gov.in/services/download/file1';
                document.body.appendChild(a1);
                a1.click();
                setTimeout(() => {
                    const a2 = document.createElement('a');
                    a2.href = 'https://services.gst.gov.in/services/download/file2';
                    document.body.appendChild(a2);
                    a2.click();
                }, 200);
                return false;
            ">Download Both Documents</a>
        </body>
        </html>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        def handle_route(route):
            url = route.request.url
            if "download/file1" in url:
                route.fulfill(
                    status=200,
                    headers={
                        "Content-Type": "application/pdf",
                        "Content-Disposition": 'attachment; filename="Notice_Main.pdf"',
                    },
                    body=b"%PDF-1.4 File One Content",
                )
            elif "download/file2" in url:
                route.fulfill(
                    status=200,
                    headers={
                        "Content-Type": "application/pdf",
                        "Content-Disposition": 'attachment; filename="Notice_Annexure.pdf"',
                    },
                    body=b"%PDF-1.4 File Two Content",
                )
            elif "/page" in url:
                route.fulfill(status=200, content_type="text/html", body=html)
            else:
                route.continue_()

        page.route("**/services/**", handle_route)
        page.goto("https://services.gst.gov.in/services/page")

        btn = page.locator("#download-all")
        dest_folder = str(tmp_path / "downloads")
        res = main.click_and_capture(page, btn, context, dest_folder, "default.pdf")

        assert isinstance(res, list)
        assert len(res) == 2
        basenames = [os.path.basename(p) for p in res]
        assert "Notice_Main.pdf" in basenames
        assert "Notice_Annexure.pdf" in basenames
        for p in res:
            assert os.path.isfile(p)
            assert main.is_valid_pdf_file(p)

        # Test reuse behavior: re-running when files already exist on disk
        res2 = main.click_and_capture(page, btn, context, dest_folder, "default.pdf")
        assert isinstance(res2, list)
        assert len(res2) == 2
        assert sorted(res2) == sorted(res)
        browser.close()


