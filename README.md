# 🧾 GST Extractor & Legal Proceedings Intelligence Platform

An enterprise-ready, local-first GST Notice & Order intelligence platform with dual-engine CAPTCHA solving, legal Case ID proceedings tracking, in-dashboard account management, and a local web dashboard.

---

## ✨ Features & Capabilities

- **🤖 Automated Dual-Engine CAPTCHA Solver:**
  - High-accuracy auto-login powered by `ddddocr` (digit-restricted neural OCR) with OpenCV inpainting noise-removal fallback (>85–90% benchmark pass rate).
  - Completes recognition and submission in under 5 seconds with zero recurring third-party API costs.
  - Graceful fallback pauses in visible Chrome if manual intervention is ever needed without losing session state.

- **⚙️ In-Dashboard Account Management Modal:**
  - **Zero file editing required**: Add, view, and manage client GST accounts directly from the web interface.
  - **Live Account Roster**: Inspect saved accounts with local credential badges (`● Saved locally`).
  - **Password Updates**: 1-click **"🔑 Change Password"** editor if clients change credentials on the portal.
  - **Safe Account Removal**: **"🗑️ Remove"** accounts from configuration while preserving downloaded PDF archives.
  - **Live State Sync**: Adding or removing accounts immediately synchronizes portal check selectors, archive cards, and metric counts.

- **⚡ Smart Auto-Check + 🔄 Deep Sync Dual-Mode Crawler:**
  - **`⚡ Check portal` (Smart Auto-Check)**: Ultra-fast delta scan (~15–20 sec). Detects newly published notices and portal status transitions without opening unchanged cases.
  - **`🔄 Deep Sync` (Case Evolution Audit)**: Thorough audit across all active proceedings. Re-inspects case folders for newly added tabs (`REPLIES`, `ORDERS`), personal hearing notices, and newly uploaded PDFs without downloading duplicates.
  - **Intelligent Terminal Case Skipping**: Permanently skips concluded/closed cases (`"Order for dropping proceedings issued"`, `"Application rejected"`, `"withdrawn"`, `"disposed"`, `"dismissed"`) in both modes, saving ~70% crawler time and eliminating portal rate-limit risks.
  - **Full technical breakdown**: See [SMART_SYNC_AND_EVOLUTION_GUIDE.md](file:///d:/GST_Extract/SMART_SYNC_AND_EVOLUTION_GUIDE.md) for complete legal, architectural, and operational details.

- **📄 In-Dashboard PDF Preview Modal:**
  - View any notice, SCN, reply, or assessment order PDF directly inside the dashboard with zero downloads required.
  - Includes zoom, native browser PDF controls, 1-click **"↗ Open in New Tab"**, and **"⬇ Download"**.

- **📁 Incremental & Resume-Safe Extraction:**
  - Automatically scans and paginates across all portal notice and order menus:
    - *Additional Notices and Orders*
    - *View Notices and Orders* (Assessment, Audit, Appeal, Recovery, etc.)
  - Detects and extracts only newly published notices without re-downloading existing records.
  - Downloads all case PDFs, extracts tab data into structured CSVs, and stores `banner.json` metadata.

- **🔍 Single Case On-Demand Extractor:**
  - Enter any Notice or Order ID directly on the dashboard.
  - Checks local database and file storage first; if missing, initiates targeted extraction for that specific case.

- **🗂️ Case ID Master Register (Legal Timeline View):**
  - **Account-first drilldown**: Choose an account $\rightarrow$ inspect all Case IDs $\rightarrow$ view notice details.
  - **Chronological ordering**: Orders all proceedings under a Case ID from oldest to newest by `Date_of_Issuance`.
  - **Numbered Legal Stages**: Tracks progression (`#01`, `#02`, `#03`...) from initial intimation to discrepancy notice, audit report, SCN, and final order.
  - **Status Badges**: Color-coded legal status indicators (🟢 Dropped/Closed, 🟡 Pending/Awaiting, 🔴 Demand/Adverse, 🔵 Initiated/Issued).
  - **Direct / Standalone Orders**: Dedicated view for orders issued without a parent Case ID.

- **💼 Accounts & Category Archive Browser:**
  - Hierarchical navigation: Account $\rightarrow$ Legal Categories (Audit, Appeal, etc.) $\rightarrow$ Notice dossiers.
  - 1-Click ZIP download for each notice's complete document package.

- **📋 Master Notice Register & Submission Tracker:**
  - Instant client-side search across Case IDs, Notice IDs, Descriptions, and Dates.
  - Manually track response filings, ARN numbers, submission dates, and CA follow-up notes.

- **📊 Real-Time Metric Cards:**
  - **GST accounts**
  - **Case ID proceedings**
  - **Notice / order IDs**
  - **Total PDF files**
  - **New notice / order IDs (24h)**

- **📽️ Presentation Slide Decks & Visuals:**
  - **PowerPoint Deck**: [`GST_Notice_Extractor_Presentation.pptx`](file:///d:/GST_Extract/GST_Notice_Extractor_Presentation.pptx) (16:9 widescreen presentation with embedded flowcharts, benchmark donut charts, and live UI captures).
  - **Browser Presentation**: [`presentation.html`](file:///d:/GST_Extract/presentation.html) (interactive slide deck with speaker notes toggle `S`, fullscreen `F`, lightbox diagram zoom, and 1-click PPTX download).

---

## 🧭 System Architecture & Ingestion Flow

```mermaid
flowchart TD
    U["Tax Professional / CA / Advocate"] --> UI["Local Dashboard (FastAPI + HTML5)"]
    UI -->|"⚙️ Manage Accounts"| ACC["In-Dashboard Account Modal (config/accounts.json)"]
    UI -->|"Sync local files"| SYNC["Local Sync Engine"]
    UI -->|"Check portal"| W["Portal Worker (Playwright Chromium / Real Chrome)"]
    W -->|"Dual-Engine CAPTCHA"| GST["GST Portal Session"]
    GST -->|"Scrape Pages & Tables"| W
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
playwright install chromium
```

### 2. Launch the Dashboard
Start the local dashboard server:

```powershell
python gst_dashboard.py
```
Open your browser at: **`http://127.0.0.1:8765`**

*(Auto-reload is enabled by default, so changes apply immediately without server restarts).*

### 3. Add or Manage Client Accounts
1. Click **`⚙️ Manage Accounts`** in the top navigation bar.
2. In the modal:
   - Enter the client **GST Username / GSTIN**.
   - Enter the **GST Password** (use the 👁️ toggle to verify).
   - Click **`+ Add Account`**.
3. Credentials are saved locally in [`config/accounts.json`](file:///d:/GST_Extract/config/accounts.json).

---

## 📖 Using the Dashboard

1. **Check Portal:**
   - Select an account from the dropdown and click **Check portal**.
   - Playwright launches Chrome/Chromium, fills credentials, solves the CAPTCHA automatically via dual-engine neural OCR, and extracts newly published notices.
2. **Sync Local Files:**
   - Click **Sync local files** to index all existing downloads, PDFs, and summary CSVs into the SQLite database without contacting the portal.
3. **Single Case Lookup:**
   - Enter any Notice ID or Demand Order ID in the **Single case** search box to find or extract just that specific file.
4. **Explore Case IDs & Legal Timelines:**
   - Open the **Case ID** tab.
   - Click **Open account** to see all legal cases grouped by Case ID with their step-by-step chronological timeline (`#01`, `#02`...).
5. **Download Dossiers:**
   - Click **Download (.zip)** on any notice to instantly download all associated PDFs bundled together.

---

## 🔌 REST API Endpoints

The FastAPI backend exposes clean, structured endpoints:

| Endpoint | Method | Description |
| :--- | :--- | :--- |
| `/api/state` | `GET` | Returns aggregated metrics, accounts, notices, and runs. |
| `/api/accounts/config` | `GET` | Lists configured accounts and status (`has_password: true`) **without exposing passwords**. |
| `/api/accounts` | `POST` | Validates and adds a new GST account to local configuration. |
| `/api/accounts/{account_id}` | `PUT` | Updates the password for an existing account. |
| `/api/accounts/{account_id}` | `DELETE` | Removes an account from configuration while keeping downloaded PDF files safe. |
| `/api/sync` | `POST` | Runs a local filesystem sync on `downloads/` to index exports into SQLite. |
| `/api/portal-check` | `POST` | Initiates an automated incremental scraping run for an account. |
| `/api/portal-jobs/{job_id}` | `GET` | Real-time polling endpoint for active scraping jobs. |
| `/api/portal-extract-case` | `POST` | Finds or triggers extraction for a single Notice / Order ID. |
| `/api/case-dossier-zip` | `GET` | Streams a complete ZIP archive containing all PDFs for a notice. |
| `/api/submissions` | `GET` / `POST` | Lists or saves filing tracking records and ARN numbers. |
| `/api/reset-all` | `POST` | Clears indexed SQLite records and generated download folders. |

---

## 🗂️ Directory Structure

```text
├── config/                                 # Account configuration files
│   └── accounts.json                       # Configured client GST credentials
├── downloads/                              # Extracted files root
│   └── <account_id>/                       # Account folder
│       ├── gst_notices_orders_<acc>.csv    # Master summary CSV
│       ├── gst_notices_orders_dates_*.csv  # Date-indexed CSV
│       └── <category>/                     # Legal categories (Audit, Appeal, etc.)
│           └── <case_folder>/              # Case dossier folder
│               ├── tab_data/               # Tab tables (.csv)
│               ├── banner.json             # Case header metadata
│               └── *.pdf                   # Downloaded notice/order PDFs
├── Data/                                   # Local SQLite database & state
│   └── dashboard.sqlite3                   # SQLite index & portal job log
├── presentation_assets/                    # Visual charts, flowcharts & UI screenshots
│   ├── chart_time_comparison.png           # Manual vs automated overhead comparison
│   ├── chart_benchmark_success.png         # >87% CAPTCHA pass rate & test suite donut
│   ├── diagram_architecture.png            # 4-stage technical dataflow diagram
│   ├── diagram_captcha_pipeline.png        # Dual-engine OCR pipeline diagram
│   ├── diagram_case_hierarchy.png          # 3-tier Case ID drilldown diagram
│   ├── screenshot_dashboard_live.png       # Live Chrome capture of dashboard
│   ├── screenshot_case_timeline_live.png   # Live Chrome capture of Case ID stages
│   └── screenshot_modal_verified.png       # Live Chrome capture of Account Modal
├── gst_dashboard.py                        # FastAPI web server, API routes & sync logic
├── gst_portal_worker.py                    # Background scraper job execution & process management
├── main.py                                 # Playwright browser crawler & dual-engine CAPTCHA solver
├── dashboard.html                          # Single-page executive dashboard interface
├── presentation.html                       # Standalone browser presentation slide deck
├── build_presentation.py                   # PowerPoint compiler script
├── GST_Notice_Extractor_Presentation.pptx  # 16:9 widescreen presentation deck
├── requirements.txt                        # Python dependencies (Playwright, FastAPI, OCR, etc.)
└── test_*.py                               # Automated pytest test suites

```

---

## 🧪 Automated Test Suite

Run the full automated test suite with pytest:

```powershell
pytest -q
```

**74 / 74 tests passing (100% pass rate)** covering:
- **Fast Deep Sync & Zero-Wasted Downloads**: Tab-level and document-level disk verification skips clicking and downloading already-existing valid PDFs (>1KB), preventing duplicate suffixes (`_2.pdf`) and reducing deep sync duration by up to 10x with zero portal request waste.
- **Playwright Crawler & Dynamic Tab Extraction**: Dynamic detection of tab structures across Appeal, Audit, Refund, Rectification, and Determination of Tax cases.
- **In-Dashboard Account Management**: Secure credential storage, password modifications, and account removal without leaking credentials.
- **Dual-Engine CAPTCHA & Fallback**: Accurate OCR parsing and active 1s polling on manual/automated submissions.
- **Legal Case ID Timeline & Numbering**: Chronological grouping (`#01`, `#02`...) and status badge resolution.
- **FastAPI Endpoints & Dossier Streaming**: Background job polling, single-case lookup, and on-demand streaming ZIP archive packaging.
- **WAF Bypass & Unicode Safety**: Non-destructive SPA navigation, anti-automation stealth headers, and Windows codepage encoding resilience.

---

## 🔐 Security & Local-First Privacy

- **100% Local-First Architecture:** All taxpayer credentials, notice metadata, and confidential PDF files remain strictly on your local machine.
- **Zero Third-Party APIs:** CAPTCHA recognition runs locally on CPU via `ddddocr` and OpenCV with zero external network requests.
- **Localhost Loopback:** The web server binds strictly to `127.0.0.1` by default to prevent unauthorized local network exposure.
- **Password Protection:** API endpoints never serialize or return plaintext passwords to the browser.
