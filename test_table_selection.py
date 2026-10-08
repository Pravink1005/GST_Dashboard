import re
from playwright.sync_api import sync_playwright
from main import combine_tab_tables, score_table_for_extraction


def test_summary_table_without_pdf_still_has_positive_score():
    score = score_table_for_extraction(
        row_count=3,
        control_count=0,
        attachment_index=None,
        header_count=3,
    )
    assert score > 0


def test_tables_from_one_tab_combine_into_one_row_set():
    headers, rows = combine_tab_tables(
        "APPLICATIONS",
        [
            (
                ["Type of Documents", "View Documents"],
                [{"Type of Documents": "Appeal", "View Documents": "APL-01"}],
            ),
            (
                ["IGST", "CGST", "Total"],
                [{"IGST": "0", "CGST": "30508", "Total": "61016"}],
            ),
        ],
    )

    assert headers == [
        "Table_Name",
        "Type of Documents",
        "View Documents",
        "IGST",
        "CGST",
        "Total",
    ]
    assert rows == [
        {
            "Table_Name": "APPLICATIONS_1",
            "Type of Documents": "Appeal",
            "View Documents": "APL-01",
        },
        {
            "Table_Name": "APPLICATIONS_2",
            "IGST": "0",
            "CGST": "30508",
            "Total": "61016",
        },
    ]


def test_download_control_selector_targets_secure_links_and_excludes_wrapper_spans():
    from main import DOWNLOAD_CONTROL_SELECTOR
    from playwright.sync_api import sync_playwright

    html = """
    <table>
      <tbody>
        <tr>
          <td>
            <span title="Attachments" ng-repeat="doc in notice.sdtls.dtscn.maindocs">
              <p>
                <a download-doc-secure url="trans.DC_URL_NEW" hashkey="doc1">SRS Import and Export - SCN 2022 23.pdf</a>
              </p>
            </span>
            <span title="Attachments" ng-repeat="doc in notice.sdtls.dtscn.maindocs">
              <p>
                <a download-doc-secure url="trans.DC_URL_NEW" hashkey="doc2">FORM GST DRC - 01.pdf</a>
              </p>
            </span>
          </td>
        </tr>
      </tbody>
    </table>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)
        controls = page.locator(DOWNLOAD_CONTROL_SELECTOR)
        control_texts = [controls.nth(i).inner_text().strip() for i in range(controls.count())]
        control_tags = [controls.nth(i).evaluate("el => el.tagName.toLowerCase()") for i in range(controls.count())]
        browser.close()

    assert "span" not in control_tags
    assert control_texts == [
        "SRS Import and Export - SCN 2022 23.pdf",
        "FORM GST DRC - 01.pdf",
    ]


def test_multi_table_tab_identifies_all_document_controls_without_duplicates():
    from main import DOWNLOAD_CONTROL_SELECTOR, find_data_tables
    from playwright.sync_api import sync_playwright

    html = """
    <gst-case-management>
      <!-- Table 1: Appeal to Appellate Authority (with nested/accordion row duplicate) -->
      <table>
        <thead>
          <tr>
            <th>Type of Documents</th>
            <th>View Documents</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Appeal to Appellate Authority</td>
            <td>
              <a download-doc-secure hashkey="apl01" ng-click="download('apl01')">GST APL-01</a>
              <a download-doc-secure hashkey="annex" ng-click="download('annex')">Annexure</a>
            </td>
          </tr>
          <!-- Duplicate nested row that shouldn't re-download -->
          <tr>
            <td>Appeal to Appellate Authority</td>
            <td>
              <a download-doc-secure hashkey="apl01" ng-click="download('apl01')">GST APL-01</a>
              <a download-doc-secure hashkey="annex" ng-click="download('annex')">Annexure</a>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- Table 2: Pre-deposit numbers (no download links) -->
      <table>
        <thead>
          <tr>
            <th>Nature of Pre-deposit</th>
            <th>Total (₹)</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>On Tax/Cess</td>
            <td>61016</td>
          </tr>
        </tbody>
      </table>

      <!-- Table 3: Order Under Appeal (assessment demand order with 2 pdfs) -->
      <table>
        <tbody>
          <tr>
            <td>Order Under Appeal - Assessment Demand Order</td>
            <td>
              <a href="/doc/drc07.pdf">DRC07_ORDER_ZD331225407283S_20251227113200.pdf</a>
              <a href="/doc/final_sign.pdf">SRS IMPORT AND EXPORT DRC 07 21-22 Final sign.pdf</a>
            </td>
          </tr>
        </tbody>
      </table>
    </gst-case-management>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)

        candidates = find_data_tables(page)
        # Verify that both Table 1 and Table 3 are detected as having download controls
        tables_with_controls = [
            c for c in candidates
            if c["table"].locator(DOWNLOAD_CONTROL_SELECTOR).count() > 0
        ]
        assert len(tables_with_controls) == 2

        # Verify Table 1 controls
        t1_controls = tables_with_controls[0]["table"].locator(DOWNLOAD_CONTROL_SELECTOR)
        t1_labels = [t1_controls.nth(i).inner_text().strip() for i in range(t1_controls.count())]
        assert "GST APL-01" in t1_labels

        # Verify Table 3 controls
        t3_controls = tables_with_controls[1]["table"].locator(DOWNLOAD_CONTROL_SELECTOR)
        t3_labels = [t3_controls.nth(i).inner_text().strip() for i in range(t3_controls.count())]
        assert "DRC07_ORDER_ZD331225407283S_20251227113200.pdf" in t3_labels
        assert "SRS IMPORT AND EXPORT DRC 07 21-22 Final sign.pdf" in t3_labels

        browser.close()


def test_appeal_application_deduplication_and_multi_table():
    html = """
    <gst-case-management>
      <!-- Table 1: Appeal to Appellate Authority (Row 1 has 3 docs, Row 2 repeats + adds 3 annexures) -->
      <table>
        <thead>
          <tr>
            <th>Type of Documents</th>
            <th>View Documents</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Appeal to Appellate Authority</td>
            <td>
              <a href="javascript:void(0)" ng-click="dl('apl01')">GST APL-01</a>
              <a href="javascript:void(0)" ng-click="dl('annex')">Annexure</a>
              <a href="javascript:void(0)" ng-click="dl('app_let')">Appeal Letter Annexure 1</a>
            </td>
          </tr>
          <tr>
            <td>Appeal to Appellate Authority</td>
            <td>
              <a href="javascript:void(0)" ng-click="dl('apl01')">GST APL-01</a>
              <a href="javascript:void(0)">Financial Year Wise Details of Form GST APL 01</a>
              <a href="javascript:void(0)" ng-click="dl('annex')">Annexure</a>
              <a href="javascript:void(0)" ng-click="dl('app_let')">Appeal Letter Annexure 1</a>
              <a href="javascript:void(0)" ng-click="dl('cond')">Condonation of delay letter</a>
              <a href="javascript:void(0)" ng-click="dl('annex2')">Annexure 2</a>
              <a href="javascript:void(0)" ng-click="dl('annex3')">Annexure 3</a>
            </td>
          </tr>
        </tbody>
      </table>

      <!-- Table 2: Assessment demand order (2 pdfs) -->
      <table>
        <tbody>
          <tr>
            <td>Order Under Appeal - Assessment Demand Order</td>
            <td>
              <a href="/doc/drc07.pdf">DRC07_ORDER_ZD331225407283S_20251227113200.pdf</a>
              <a href="/doc/final_sign.pdf">SRS IMPORT AND EXPORT DRC 07 21-22 Final sign.pdf</a>
            </td>
          </tr>
        </tbody>
      </table>
    </gst-case-management>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)

        from main import find_data_tables, DOWNLOAD_CONTROL_SELECTOR

        tables = [t for t in find_data_tables(page) if t["table"].locator(DOWNLOAD_CONTROL_SELECTOR).count() > 0]
        assert len(tables) == 2

        # Simulate candidate selection and deduplication logic
        seen = set()
        chosen_docs = []
        for tbl_idx, t_info in enumerate(tables):
            tbl = t_info["table"]
            rows = tbl.locator("tbody tr")
            for r_idx in range(rows.count()):
                row = rows.nth(r_idx)
                controls = row.locator(DOWNLOAD_CONTROL_SELECTOR)
                for c_i in range(controls.count()):
                    ctrl = controls.nth(c_i)
                    lbl = ctrl.inner_text().strip()
                    if "financial year" in lbl.lower():
                        continue
                    # Key computation mirrors compute_unique_key
                    norm = re.sub(r"\s+", " ", lbl).strip().lower()
                    key = f"label|{norm}" if norm else f"generic|{tbl_idx}|{r_idx}|{c_i}"
                    if key not in seen:
                        seen.add(key)
                        chosen_docs.append(lbl)

        assert len(chosen_docs) == 8
        assert chosen_docs == [
            "GST APL-01",
            "Annexure",
            "Appeal Letter Annexure 1",
            "Condonation of delay letter",
            "Annexure 2",
            "Annexure 3",
            "DRC07_ORDER_ZD331225407283S_20251227113200.pdf",
            "SRS IMPORT AND EXPORT DRC 07 21-22 Final sign.pdf",
        ]
        browser.close()


def test_appeal_template_hashkey_does_not_suppress_distinct_annexures():
    """Verify that multiple documents sharing the same AngularJS template hashkey are not suppressed."""
    html = """
    <gst-case-management>
      <table>
        <thead>
          <tr>
            <th>Type of Documents</th>
            <th>View Documents</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td>Appeal to Appellate Authority</td>
            <td>
              <a hashkey="aplDocs.id" ng-click="dl()">GST APL-01</a>
              <a hashkey="aplDocs.id" ng-click="dl()">Annexure</a>
              <a hashkey="aplDocs.id" ng-click="dl()">Appeal Letter Annexure 1</a>
              <a hashkey="aplDocs.id" ng-click="dl()">Condonation of delay letter</a>
              <a hashkey="aplDocs.id" ng-click="dl()">Annexure 2</a>
              <a hashkey="aplDocs.id" ng-click="dl()">Annexure 3</a>
            </td>
          </tr>
        </tbody>
      </table>
    </gst-case-management>
    """
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content(html)

        from main import DOWNLOAD_CONTROL_SELECTOR

        links = page.locator(DOWNLOAD_CONTROL_SELECTOR)
        assert links.count() == 6

        seen = set()
        chosen = []
        for i in range(links.count()):
            link = links.nth(i)
            lbl = link.inner_text().strip()
            norm = re.sub(r"\s+", " ", lbl).strip().lower()
            generic_words = {"download", "view", "click here", "document", "attachment", "file", "na", "n/a"}
            if norm and norm not in generic_words:
                key = f"label|{norm}"
            else:
                hashkey = (link.get_attribute("hashkey") or "").strip()
                key = f"key|{hashkey}"
            if key not in seen:
                seen.add(key)
                chosen.append(lbl)

        assert len(chosen) == 6
        assert chosen == [
            "GST APL-01",
            "Annexure",
            "Appeal Letter Annexure 1",
            "Condonation of delay letter",
            "Annexure 2",
            "Annexure 3",
        ]
        browser.close()


