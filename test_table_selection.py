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
