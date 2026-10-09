# 🧾 GST Extractor & Legal Proceedings Dashboard

An automated, local-first GST Notice & Order extraction platform with dual-engine CAPTCHA solving, legal Case ID proceedings tracking, and a modern local web dashboard.

---

## ✨ Features & Capabilities

- **🤖 Automated Dual-Engine CAPTCHA Solver:**
  - Fast, reliable auto-login powered by `ddddocr` (digit-restricted OCR) and OpenCV inpainting fallback (>85–90% benchmark pass rate).
  - Reduces manual login intervention to a minimum while maintaining visible browser compliance when required.

- **📁 Incremental & Resume-Safe Extraction:**
  - Scans and paginates through all GST portal notice and order sections:
    - *Additional Notices and Orders*
    - *View Notices and Orders* (Assessment, Audit, Appeal, Recovery, etc.)
  - Detects and extracts only newly issued notices without re-downloading existing records.
  - Downloads all case PDFs, extracts tab data into structured CSVs, and stores `banner.json` metadata.

- **🔍 Single Case On-Demand Extractor:**
  - Enter any Notice or Order ID directly on the dashboard.
  - Checks local database first; if missing, initiates targeted extraction for that specific case.

- **🗂️ Case ID Master Register (Legal Timeline View):**
  - **Account-first drilldown**: Choose an account $\rightarrow$ inspect all Case IDs $\rightarrow$ view notice details.
  - **Chronological ordering**: Orders all proceedings under a Case ID from oldest to newest by `Date_of_Issuance`.
  - **Numbered Legal Stages**: Tracks progression (`#01`, `#02`, `#03`...) from initial intimation to discrepancy notice, audit report, SCN, and final order.
  - **Status Badges**: Color-coded legal status indicators (🟢 Dropped/Closed, 🟡 Pending/Awaiting, 🔴 Demand/Adverse, 🔵 Initiated/Issued).
  - **Standalone / Direct Orders**: Segregates notices issued without a parent Case ID into a dedicated section.

- **💼 Accounts & Category Archive Browser:**
  - Visual hierarchical navigation: Account $\rightarrow$ Legal Categories (Audit, Appeal, etc.) $\rightarrow$ Notice dossiers.
  - One-click ZIP download for each notice's complete document package.

- **📋 Master Notice Register & Submission Tracker:**
  - Instant client-side search across Case IDs, Notice IDs, Descriptions, and Dates.
  - Manually track response filings, ARN numbers, submission dates, and CA notes.

- **📊 Real-Time Metric Cards:**
  - **GST accounts**
  - **Case ID proceedings**
  - **Notice / order IDs**
  - **Total PDF files**
  - **New notice / order IDs (24h)**

---

## 🧭 Architecture & Workflow

```mermaid
flowchart TD
    U["User / Tax Professional"] --> UI["Web Dashboard (FastAPI + HTML5)"]
    UI -->|"Sync local files"| SYNC["Local Sync Engine"]
    UI -->|"Check portal"| W["Portal Worker (Selenium)"]
    W -->|"Auto CAPTCHA Solve"| GST["GST Portal Session"]
    GST -->|"Pages & Tables"| W
    W -->|"Download PDFs & Tab CSVs"| FS["Local File Archive (downloads/)"]
    FS --> DB[("SQLite Database (dashboard.sqlite3)")]
    SYNC --> DB
    DB --> UI
    UI -->|"Drill-down"| CID["Case ID Chronological Timeline (#01, #02...)"]
    UI -->|"1-Click Download"| ZIP["Case Dossier (.zip)"]
```

---

## 🚀 Getting Started

### Prerequisites
- Python 3.10+ (Windows recommended)
- Google Chrome browser installed

### 1. Installation
In PowerShell from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 2. Configure GST Credentials
Ensure your GST portal credentials are configured in `config/` (or via environment variables):
- Account usernames and passwords for automated login.

### 3. Launch the Dashboard
Start the local FastAPI server:

```powershell
python gst_dashboard.py
```
Open your browser at: **`http://127.0.0.1:8765`**

---

## 📖 Using the Dashboard

1. **Sync Local Files:**
   - Click **Sync local files** to index all existing downloads, PDFs, and summary CSVs into the SQLite database.
2. **Check Portal:**
   - Select an account from the dropdown and click **Check portal**.
   - Selenium opens Chrome, fills credentials, solves the CAPTCHA automatically, and extracts newly published notices.
3. **Explore Case IDs:**
   - Open the **Case ID** tab.
   - Click **Open account** to see all legal cases grouped by Case ID with their step-by-step chronological timeline.
4. **Browse Accounts & Notices:**
   - Open **Accounts** to drill down into categories (Audit, Appeal, Recovery).
   - Open **Notice** to search across all indexed records.
5. **Download Documents:**
   - Click **Download (.zip)** on any notice or dossier to download all associated PDFs together.

---

## 🗂️ Directory Structure

```text
├── config/                                 # Account configuration files
├── downloads/                              # Extracted files root
│   └── <account_id>/                       # Account folder
│       ├── gst_notices_orders_<acc>.csv    # Master summary CSV
│       ├── gst_notices_orders_dates_*.csv  # Date-indexed CSV
│       └── <category>/                     # Legal categories (Audit, Appeal, etc.)
│           └── <case_folder>/              # Case dossier folder
│               ├── tab_data/               # Tab tables (.csv)
│               ├── banner.json             # Case header metadata
│               └── *.pdf                   # Downloaded notice/order PDFs
├── Data/                                   # Database & archives
│   └── dashboard.sqlite3                   # SQLite index & job state
├── main.py                                 # Selenium extractor & scraper engine
├── gst_dashboard.py                        # FastAPI web server & sync logic
├── gst_portal_worker.py                    # Background job runner
├── dashboard.html                          # Single-page dashboard application
├── requirements.txt                        # Python dependencies
└── test_*.py                               # Unit and regression test suites
```

---

## 🧪 Running Tests

Run the complete automated test suite with pytest:

```powershell
pytest -q
```
All 47 tests verify:
- Incremental syncing and baseline detection.
- Case ID chronological grouping and stage numbering (`#01`, `#02`...).
- API dossier ZIP generation and timeline endpoints.
- Error resilience and manual review queue.

---

## 🔐 Security & Data Privacy

- **Local-First:** All files, credentials, and databases stay 100% on your local machine.
- **Access Control:** The dashboard binds exclusively to `127.0.0.1` by default.
- **Destructive Reset:** The "Delete all data" button removes local index and generated downloads. Always back up important files before resetting.
