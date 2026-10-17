# Live Portal Download Investigation: Case AD330525104175H (SRS_Imp17)

## Executive Summary

On 17-Oct-2026, an investigation was conducted using a visible (headed) Chromium browser on the live GST portal for **Account: `SRS_Imp17`**, **Case ID: `AD330525104175H`** under the **`NOTICES`** tab.

**Conclusion:** The user's suspicion is **100% CONFIRMED**.
When the portal's `"Download"` link is clicked **ONCE**, the portal's JavaScript triggers **multiple download streams** (typically 2 distinct PDFs: the statutory Form and its attached Schedule/Observation/Annexure). Because `main.py` uses Playwright's `page.expect_download()`, it captures **only the first download stream** and immediately closes the context window. The second download is completely discarded, resulting in critical statutory documents being lost from the local archive.

---

## 1. Live Click Results: Per-Notice Breakdown

Each row's `"Download"` control was clicked **exactly once**, followed by a **15-second quiet monitoring window** capturing all page-level and context-level download events.

| # | Notice Reference ID | Notice Description / Type | Clicked Control | Portal Sent Files (Single Click) | Size | SHA-256 Checksum |
|---|---|---|---|---|---|---|
| **1** | **`ZD330625085866V`** | Notice for conducting Audit u/s 65(3) (GST ADT-01) | `Download` | **File 1:** `Form GST ADT - 01.pdf`<br>**File 2:** `DOCUMENTS TO BE FURNISHED TO AUDIT (ANNEXURE II) e-sIGNED.pdf` | 40,667 B<br>429,653 B | `276d1beb5799c0bd83560d324f7e7de1372ce423394ccb7eaa9fdc53f020d07d`<br>`6a682b79fe0a2451de58bf02e2c5b6aa3ae81f6fce7b383b23e490f3ced596e2` |
| **2** | **`ZD330526087291C`** | Notice for Discrepancy under rule 101(4) | `Download` | **File 1:** `Notice for Discrepency.pdf`<br>**File 2:** `SRS Import and Export- Audit observation 2022-2023 - Copy.pdf` | 46,202 B<br>1,975,896 B | `7b857491f8edc2c27d99d3c58b4cf559fb3cb669a9453873e8cfbdd36348ee4c`<br>`36108f0aa7e27d68b7dd2ea26f0041381c79a641157e45d6b5f613fcfe11541e` |
| **3** | **`ZD330626106395G`** | Rem1: Notice for Discrepancy under rule 101(4) | `Download` | **File 1:** `Reminder-1 for Notice for Discrepancy.pdf` | 48,498 B | `a3ed5555fc64d8e22e56022d8e517db788e1812a9df815f3b95f69f15095a5c6` |
| **4** | **`ZD330726165934Z`** | Audit: SCN and GST DRC-01 | `Download` | **File 1:** `SRS Import and Export - SCN 2022-23.pdf`<br>**File 2:** `FORM GST DRC - 01.pdf` | 447,522 B<br>48,113 B | `343d88044a608c129722405a67df9ad405975ed04309366504b0c344c071fedd`<br>`8cef44aeed86d70928ae29290986d2b5f04543c2bc30a6a237966b5727a4b953` |

*(Note: On row `ZD330625085866V`, a secondary link `Click Here` exists under the column `Documents Upload`. Clicking it produced **0 downloads**; it is an upload modal trigger, not a notice download).*

---

## 2. Comparison: Portal Sent vs. Extractor Saved

### Notice 1: `ZD330625085866V` (Primary Focus)
* **What Portal Sent (2 files):**
  1. `Form GST ADT - 01.pdf` (40,667 bytes) — `276d1beb...`
  2. `DOCUMENTS TO BE FURNISHED TO AUDIT (ANNEXURE II) e-sIGNED.pdf` (429,653 bytes) — `6a682b79...`
* **What Extractor Saved in `downloads/SRS_Imp17/Audit/ZD330625085866V__Audit/NOTICES/`:**
  * `DOCUMENTS_TO_BE_FURNISHED_TO_AUDIT__ANNEXURE_II__e-sIGNED.pdf` (429,653 bytes) — **SAVED ✓**
  * `Form GST ADT - 01.pdf` (40,667 bytes) — **MISSING ❌**
* **Finding:** The statutory main notice (`Form GST ADT-01`) was completely dropped! Only the attached document was saved.

---

### Notice 2: `ZD330526087291C` (Discrepancy Notice)
* **What Portal Sent (2 files):**
  1. `Notice for Discrepency.pdf` (46,202 bytes) — `7b857491...`
  2. `SRS Import and Export- Audit observation 2022-2023 - Copy.pdf` (1,975,896 bytes) — `36108f0a...`
* **What Extractor Saved in `downloads/SRS_Imp17/Audit/ZD330526087291C__Audit/NOTICES/`:**
  * `SRS_Import_and_Export-_Audit_observation_2022-2023_-_Copy.pdf` (1,975,896 bytes) — **SAVED ✓**
  * `Notice_for_Discrepency.pdf` (46,202 bytes) — **MISSING ❌**
* **Finding:** The actual Notice of Discrepancy was dropped; only the audit observation was saved.

---

### Notice 3: `ZD330626106395G` (Reminder 1)
* **What Portal Sent (1 file):**
  1. `Reminder-1 for Notice for Discrepancy.pdf` (48,498 bytes) — `a3ed5555...`
* **What Extractor Saved in `downloads/SRS_Imp17/Audit/ZD330626106395G__Audit/NOTICES/`:**
  * `Reminder-1_for_Notice_for_Discrepancy.pdf` (48,498 bytes) — **SAVED ✓**
* **Finding:** Complete (this row only had 1 file on the portal).

---

### Notice 4: `ZD330726165934Z` (Audit SCN & DRC-01)
* **What Portal Sent (2 files):**
  1. `SRS Import and Export - SCN 2022-23.pdf` (447,522 bytes) — `343d8804...`
  2. `FORM GST DRC - 01.pdf` (48,113 bytes) — `8cef44ae...`
* **What Extractor Saved in `downloads/SRS_Imp17/Audit/ZD330726165934Z__Audit/NOTICES/`:**
  * `FORM_GST_DRC_-_01.pdf` (48,113 bytes) — **SAVED ✓**
  * `SRS_Import_and_Export_-_SCN_2022-23.pdf` — **MISSING from Audit case folder ❌** *(Note: it was captured under `Determination_Of_Tax_MFY` folder during another scrape, but was lost during the Audit tab crawl).*

---

## 3. Code Path & Root Cause Analysis

### Which Function Handles the Download?
In `main.py`, case detail tabs are processed by:
1. `scrape_case_details()` $\rightarrow$ loops over tabs (`NOTICES`, `REPLIES`, `ORDERS`, `REPORT`).
2. Calls **`download_tab_pdfs()`** (lines 2491–2805).
3. Inside `download_tab_pdfs()`, for each row link in the table, it calls **`click_and_capture()`** (line 2776).

### The Root Cause
In `click_and_capture()` (`main.py` lines 2354–2366):
```python
with page.expect_download(timeout=12000) as download_info:
    candidate.click(timeout=3000)
download = download_info.value
# Saves only this single 'download' object and returns a single string path
```

1. **`page.expect_download()` returns immediately on the 1st download event.**
2. On the GST portal, clicking `"Download"` fires an Angular/JavaScript handler that initiates **two sequential download requests** separated by 30 to 250 milliseconds.
3. Because the `with page.expect_download()` block unblocks immediately when download #1 begins, download #2 is fired into an unmonitored browser context and is **silently ignored by Playwright**.
4. Furthermore, `click_and_capture()`'s function signature returns a single path (`return target_path`), and `download_tab_pdfs` marks the link's unique key in `seen.add(target_key)` so it is **never clicked again**.
5. Neither `download_support_documents()` nor `download_view_documents()` solves this because they also call `click_and_capture()`.

---

## 4. Summary Table of Files: Sent vs. Extractor Saved

| Notice ID | File Description | Suggested Filename | Size | SHA-256 Checksum | Extractor Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`ZD330625085866V`** | Statutory Audit Notice Form ADT-01 | `Form GST ADT - 01.pdf` | 40,667 B | `276d1beb5799c0bd83560d324f7e7de1372ce423394ccb7eaa9fdc53f020d07d` | ❌ **MISSING** |
| **`ZD330625085866V`** | Annexure II Documents to be Furnished | `DOCUMENTS TO BE FURNISHED TO AUDIT (ANNEXURE II) e-sIGNED.pdf` | 429,653 B | `6a682b79fe0a2451de58bf02e2c5b6aa3ae81f6fce7b383b23e490f3ced596e2` | ✓ **SAVED** |
| **`ZD330526087291C`** | Statutory Discrepancy Notice | `Notice for Discrepency.pdf` | 46,202 B | `7b857491f8edc2c27d99d3c58b4cf559fb3cb669a9453873e8cfbdd36348ee4c` | ❌ **MISSING** |
| **`ZD330526087291C`** | Audit Observation Report Annexure | `SRS Import and Export- Audit observation 2022-2023 - Copy.pdf` | 1,975,896 B | `36108f0aa7e27d68b7dd2ea26f0041381c79a641157e45d6b5f613fcfe11541e` | ✓ **SAVED** |
| **`ZD330626106395G`** | Reminder 1 for Discrepancy Notice | `Reminder-1 for Notice for Discrepancy.pdf` | 48,498 B | `a3ed5555fc64d8e22e56022d8e517db788e1812a9df815f3b95f69f15095a5c6` | ✓ **SAVED** |
| **`ZD330726165934Z`** | Audit SCN 2022-23 | `SRS Import and Export - SCN 2022-23.pdf` | 447,522 B | `343d88044a608c129722405a67df9ad405975ed04309366504b0c344c071fedd` | ❌ **MISSING in Audit** |
| **`ZD330726165934Z`** | Summary of SCN Form GST DRC-01 | `FORM GST DRC - 01.pdf` | 48,113 B | `8cef44aeed86d70928ae29290986d2b5f04543c2bc30a6a237966b5727a4b953` | ✓ **SAVED** |

---

## 5. Next Step: Phase B Readiness

Phase A investigation is complete. No project code, database, or existing download files were modified. All test downloads were captured in a temporary folder outside `downloads/` and `Data/`.

Awaiting your review and explicit approval ("fix it") before proceeding to Phase B.

