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
