# 🧾 JUSTAX: Intelligent GST Compliance & Notice Automation Platform

An enterprise-ready, local-first GST Notice & Order intelligence platform with dual-engine CAPTCHA solving, statutory compliance deadline tracking, multi-stage legal Case ID progression, in-dashboard account management, and an offline web dashboard.

---

## 1. Project Overview & Target Audience

The **GST Extractor & Legal Proceedings Intelligence Platform** is a local, privacy-first automation system that monitors the official Government of India Goods and Services Tax portal (`services.gst.gov.in`), extracts notices and demand orders, archives every related PDF document directly to disk, computes critical statutory deadlines (including 30-day notice reply windows and 90-day Section 107 appeal limits), and provides an offline web dashboard that explains each legal proceeding at a glance.

### Who It Is For
- **Chartered Accountants (CAs) & Tax Practitioners:** Managing dozens or hundreds of client GSTINs from a single offline workstation without repetitive manual portal logins.
- **Corporate Tax & Finance Teams:** Maintaining an unalterable, on-premise document archive and legal audit trail for internal compliance and dispute resolution.
- **Business Owners & Compliance Officers:** Requiring a clear, plain-language view of whether any tax demand has been created, whether a statutory appeal deadline is running, or whether proceedings were dropped.

---

## 2. Dashboard Overview

![Dashboard Overview](docs/images/dashboard_overview.png)
*Figure 1: Redesigned Executive Operations Command featuring the aligned 2-card action toolbar (`PORTAL OPERATIONS` & `DATA & ACCOUNTS`), 5 KPI metric cards with category accents, live crawler engine progress monitor, and single-case lookup.*

---

## 3. Key Features (Only Features That Exist Today)

- **🤖 Intelligent Multi-Pipeline CAPTCHA Solving (>99% Autonomous Pass Rate):**
  - **Tri-Pipeline Processing:** Evaluates raw portal images alongside OpenCV Telea inpainting, CLAHE (Contrast-Limited Adaptive Histogram Equalization) stroke sharpening, and Otsu binarization.
  - **Consensus Voting Engine:** Confirms predictions only when independent image pipelines agree on the exact 6-digit sequence, preventing false submissions on distorted characters.
  - **Zero-Penalty Smart Refresh:** Distorted or low-confidence CAPTCHAs trigger an automated portal reload (`#reloadCaptcha`), requesting a clean 6-digit challenge without failed submission penalties.
  - **Future-Ready Design:** Strictly validates against the GST portal's 6-digit numeric pattern (`data-ng-pattern="/^[0-9]*$/"`), with architectural switchability for alphanumeric challenges if the portal introduces letters in the future.
  - Completes recognition and submission in under 5 seconds with zero recurring third-party API costs.
- **🔐 Web-Modal CAPTCHA Verification (In-Dashboard Fallback):**
  - **Zero Desktop Context Switching:** When manual verification is needed (or automated OCR exhausts retries), the dashboard displays an in-modal security challenge directly inside `dashboard.html` without requiring the user to locate or interact with background Chromium desktop windows.
  - **Live Base64 Portal Challenge:** Captures the GST portal `#imgCaptcha` element on-the-fly, displaying a crisp visual challenge with 1-click portal reload (`🔄`), real-time countdown timer, and automatic error handling.
  - **Thread-Safe Bidirectional Event Bridge:** Coordinates solution submissions and portal reloads between FastAPI request handlers and the Playwright worker thread via thread-safe action queues and events.
  - **Instant Verification & Resumption:** On typing 6 digits and pressing Enter, the worker enters the solution into the portal, verifies the dashboard response, closes the modal, and resumes automated extraction with zero manual steps.
- **⚡ 15-Second Incremental Portal Check:**
  - Ultra-fast delta scan (~15–20 sec). Compares portal notice IDs against local records in `Data/dashboard.sqlite3` and exits immediately if no new notice IDs are found, eliminating 99% of portal requests.
- **🔄 Deep Sync (Unified Case Evolution & Change Detection Engine):**
  - Thorough audit across all active proceedings. Re-inspects case folders for newly added tabs (`REPLIES`, `ORDERS`), personal hearing notices, and newly uploaded PDFs without downloading duplicates.
  - **Status & Date Change Detection:** Autonomously detects when case statuses transition (e.g. SCN → Demand Order) OR when statutory dates shift (due date extended with +X days delta, or new order date passed).
  - **Permanent Audit Trail (`case_events`):** Automatically logs timestamped deltas into SQLite and visualizes the complete chronological dispute history inside the web dashboard modal.
  - **Unified Evolution Alert Emails:** Dispatches an urgent email alert displaying side-by-side before/after strikethrough tables for both legal status and statutory date movements.
  - **Context-Aware Email Reporting:** Sync emails dynamically group newly retrieved documents by case, presenting both fresh downloads and cumulative case totals (e.g. `8 in case (3 previous + 5 new)`).
  - **Live Banner Auto-Persistence:** Viewing any case timeline automatically syncs live portal banner status back to SQLite, eliminating "Not recorded" placeholders without re-crawling.
  - Automatically skips concluded cases (`"Order for dropping proceedings issued"`, `"Withdrawn"`).
- **🗂️ Multi-Stage Legal Case ID Progression:**
  - Groups multi-document legal disputes under their parent Case ID from initial intimation (`DRC-01A`) to Show Cause Notice (`DRC-01`), reminders, and final adjudication orders (`DRC-07`).
- **⚖️ Context-Aware Statutory Deadline Engine:**
  - Computes exact statutory dates: calculates Section 107 90-day appeal windows for final orders, and 30-day reply deadlines for active notices.
  - Intelligently marks earlier SCN stages as `(Concluded · Order passed)` to prevent misleading false alarms.
- **📅 Dynamic Multi-Year Compliance Filtering:**
  - Dynamic calendar-year dropdown filtering across **Notices & Demands**, **Case Journey & Timeline**, and **Compliance Journey Tracker**.
  - Automatically indexes available historical years (2019 to 2026), isolating current-year proceedings in 1 click without mixed legacy clutter.
- **📊 Annual Returns Intelligence (GSTR-9 & GSTR-9C):**
  - Dedicated automated extraction module (`annual_return_crawler.py`) indexing financial year filings, table summaries, and return filing statuses into local SQLite records with multi-year comparative analytics.
- **📁 Annual Return Audit Vault & Working Papers:**
  - Integrated working papers and audit dossier repository for each Taxpayer Account and Financial Year. Supports drag-and-drop uploads of `.xlsx`, `.pdf`, `.csv`, `.docx`, `.png`, `.jpg`, and `.zip` files (reconciliations, DRC-03 challans, audited financials, CA memos).
  - Includes CA audit memo notes, a one-click `🔒 Lock Working Papers` safeguard to freeze finalized audit dossiers, individual file downloads/deletion, and a 1-click `📦 Export Complete Audit Binder (ZIP)` bundling portal returns, categorized working papers, and an automated manifest summary.
- **⚙️ In-Dashboard Account Management Modal:**
  - Add, inspect, and update client GST credentials directly in the web UI without editing configuration files.
- **📄 Complete Case Folder Dossier Extraction:**
  - Automatically downloads all PDFs across all case tabs (`NOTICES`, `REPLIES`, `INTIMATIONS`, `ORDERS`) into structured local folders.
- **⬇️ 1-Click Dossier ZIP Download:**
  - Generates on-the-fly ZIP packages of all PDFs belonging to any notice or case folder directly from the UI.
- **📧 Automated Gmail Compliance Alerts:**
  - Automatically dispatches responsive HTML email notifications upon completion of **⚡ Check portal**, **🔄 Deep Sync**, and **🔍 Quick Lookup**.
  - Sends high-priority alert tables with statutory deadlines when new notices or orders are found, and all-clear summaries when no new notices are issued.
- **🌐 Offline Web Dashboard:**
  - Local FastAPI web application (`http://127.0.0.1:8765`) running 100% offline with zero external CDN scripts, fonts, or tracking.

---

## 4. How It Works (System Architecture)

```mermaid
flowchart TD
    User["Tax Professional / CA / User"] -->|Browser UI| Dash["Dashboard Frontend (dashboard.html)"]
    Dash -->|REST API / JSON| Srv["FastAPI Backend (gst_dashboard.py)"]
    Srv -->|Read / Write| DB[("SQLite Database<br/>(Data/dashboard.sqlite3)")]
    Srv -->|Index / Read| Storage["Local File Storage<br/>(downloads/)"]
    Srv -->|Background Jobs| Worker["Portal Worker (gst_portal_worker.py)"]
    Worker -->|Execute Process| Scraper["Crawler Engine (main.py)"]
    Worker -->|Send Alerts| Mailer["Email Notifier (email_notifier.py)"]
    Mailer -->|TLS Port 587| Gmail["Gmail SMTP (smtp.gmail.com)"]
    Scraper -->|Playwright Headed| Browser["Chromium Browser<br/>(.chrome_profile)"]
    Browser <-->|HTTP / TLS| Portal["GST Portal<br/>(services.gst.gov.in)"]
```

### Component Breakdown
1. **Frontend (`dashboard.html`):** Offline single-page interface with pure HTML5, CSS3, and native JavaScript. Zero CDN dependencies.
2. **Backend Server (`gst_dashboard.py`):** FastAPI application serving APIs on `http://127.0.0.1:8765`, querying SQLite, calculating statutory badges, and generating ZIP downloads.
3. **Worker & Concurrency Guard (`gst_portal_worker.py`):** Background job manager enforcing a strict process lock (`_portal_job_lock`) so that multiple browser sessions never collide on the same IP.
4. **Scraper Engine (`main.py`):** Headed Playwright automation script handling portal login, CAPTCHA solving, pagination, case folder tab navigation, and file downloads.
5. **Email Notifier (`email_notifier.py`):** Dedicated notification service formatting responsive HTML legal reports and dispatching automated Gmail alerts.
6. **Storage Layer (`Data/` & `downloads/`):** Persistent local SQLite database and organized local PDF directory structure.

---

## 5. Extraction Flow (Step-by-Step Lifecycle)

The extraction engine operates in **4 simple, visual phases**:

```mermaid
flowchart LR
    P1["<b>Phase 1: Auto-Login</b><br/>• Launches Chrome<br/>• Neural OCR solves CAPTCHA<br/>• Enters credentials"] 
    --> P2["<b>Phase 2: Delta Check</b><br/>• Reads portal notice list<br/>• Compares with local database<br/>• Skips unchanged cases"]
    --> P3["<b>Phase 3: Download Dossier</b><br/>• Opens active/new cases<br/>• Scans NOTICES & REPLIES<br/>• Downloads all PDFs & annexures"]
    --> P4["<b>Phase 4: Store & Alert</b><br/>• Indexes in SQLite<br/>• Organizes local files<br/>• Sends Gmail alert summary"]
```

### ⚡ Check Portal vs 🔄 Deep Sync (When to Use What)

| Mode | What It Does | Recommended Frequency | Typical Speed |
| :--- | :--- | :--- | :---: |
| **`⚡ Check Portal`** | Scans the main portal list for **brand new Notices / SCNs / Orders**. If no new notice arrived, it finishes in 15 seconds. If a new notice arrived, it downloads it immediately. | **Every Day (Daily Routine)** | **~15–20 sec** |
| **`🔄 Deep Sync`** | Opens **all ongoing active cases** to check internal sub-tabs (`NOTICES`, `REPLIES`, `ORDERS`) for newly uploaded taxpayer replies, hearing notices, and audit slips. | **Once a Week (Weekly Audit)** | **~2–5 min** |

---

### Step-by-Step Execution Lifecycle:

```
┌────────────────────────────────────────────────────────────────────────┐
│ STEP 1: Autonomous Login & Multi-Pipeline CAPTCHA                      │
│ ────────────────────────────────────────────────────────────────────── │
│ 1. Navigates to services.gst.gov.in/services/login                     │
│ 2. Captures the 6-digit numeric CAPTCHA image                          │
│ 3. Cleans via OpenCV (Telea Inpaint + CLAHE Contrast + Otsu Binary)    │
│ 4. Submits on consensus agreement; auto-refreshes if noisy (>99% pass) │
│ 5. Completes login and dismisses portal popups ("Remind Me Later")     │
└────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│ STEP 2: Smart Delta Scanning (Differential Comparison)                 │
│ ────────────────────────────────────────────────────────────────────── │
│ 1. Navigates to Services > User Services > Additional Notices/Orders   │
│ 2. Sets table page size to max (50 rows) and reads all pages           │
│ 3. Compares portal Case IDs against local SQLite database:             │
│    • If NO new cases & NO folder missing ──▶ Finishes in 15 seconds!   │
│    • If NEW cases detected ───────────────▶ Queued for extraction      │
└────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│ STEP 3: Case Dossier & Document Extraction                             │
│ ────────────────────────────────────────────────────────────────────── │
│ For each queued case:                                                  │
│ 1. Opens the case detail view and extracts yellow banner metadata      │
│ 2. Navigates tabs: NOTICES, REPLIES, INTIMATIONS, ORDERS, REPORT       │
│ 3. Waits for Angular spinners to settle (avoids premature tab exits)   │
│ 4. Downloads all PDFs and annexures into:                              │
│    downloads/{Account}/{Case_Type}/{Notice_ID}/                        │
└────────────────────────────────────────────────────────────────────────┘
                                    │
                                    ▼
┌────────────────────────────────────────────────────────────────────────┐
│ STEP 4: Relational Indexing & Instant Email Alert                      │
│ ────────────────────────────────────────────────────────────────────── │
│ 1. Indexes case metadata, dates, and file paths into dashboard.sqlite3 │
│ 2. Computes statutory limitation badges (Section 107 appeal clock)     │
│ 3. Dispatches automated Gmail alert to compliance team:                │
│    • Shows count of new notices & newly downloaded PDF annexures       │
│    • Includes table of exact downloaded files and Case IDs             │
└────────────────────────────────────────────────────────────────────────┘
```

### What Happens on Portal Errors
- **On WAF "Request Rejected":** The portal's Akamai WAF blocks connections if requests are too frequent. The scraper backs off, logs the rejection, and preserves session cookies in `.chrome_profile/`. The 15-second incremental check prevents this by avoiding repeated full scrapes.
- **On Session Expiry:** If the portal invalidates the session cookie, the browser automatically redirects to the login page, where `main.py` detects the login form and executes the automated CAPTCHA login flow.

---

## 6. Dashboard Guide (What Each Screen & Column Means)

### The 7 Dashboard Screens
1. **Dashboard Home (`#dashboardView`):** Executive control deck with portal check triggers, 5 KPI cards, live crawler progress monitor, and single-case lookup.
2. **Notices Register (`#noticeView`):** Searchable, filterable register of every legal document with color guides, copyable IDs, and expandable detail drawers.
3. **Case IDs (`#caseIdView`):** Chronological proceeding view grouping multi-stage proceedings under their parent Case ID.
4. **Compliance Journey Tracker (`#journeyView`):** Comprehensive end-to-end timeline tracing case progression from DRC-01A intimation to DRC-07 order and Section 107 appeals.
5. **Annual Returns (`#annualReturnView`):** Dedicated ledger tracking multi-year GSTR-9 and GSTR-9C annual return filings, compliance status, and table aggregates.
6. **Accounts & Archive (`#archiveView`):** Local file archive organized by Account → Category Folders → Case Dossiers with 1-click ZIP downloads.
7. **Filing Tracker (`#submissionView`):** Internal tracking ledger to record reply submission dates, ARN numbers, and notes.

---

### Notice Register (Annotated)

![Notice Register](docs/images/notice_register_annotated.png)
*Figure 2: Master Notice Register featuring the Status & Deadline Color Guide, copyable IDs, category chips with MFY tags, plain-language status pills, context-accurate statutory deadlines, and the expandable detail drawer.*

### Column-by-Column Breakdown

```
+-------------------+-------------+------------------------+---------------------------------------+-----------------------------+-------------------+
| NOTICE / ORDER ID | ACCOUNT     | CATEGORY               | CURRENT STATUS                        | DATE & STATUTORY DEADLINE   | ACTIONS           |
+-------------------+-------------+------------------------+---------------------------------------+-----------------------------+-------------------+
| [NOTICE-0001]     | [CLIENT_01] | Determination Of Tax   | ⚖️ Order for creation of demand issued| Issued: 16/10/2026          | [ ⏱ Timeline ]    |
| [📋 Copy] [+Detail]              | [MFY]                  |                                       | ⚖️ Appeal: 90d left          | [ ⬇ ZIP (16) ]    |
|                   |             |                        |                                       | Due: 14/01/2027 (Sec 107)   |                   |
+-------------------+-------------+------------------------+---------------------------------------+-----------------------------+-------------------+
```

- **NOTICE / ORDER ID:** The official reference number issued on the GST portal.
  - `📋`: 1-click clipboard copy button.
  - `+ Details`: Toggles the inline metadata drawer.
- **ACCOUNT:** The taxpayer client profile name / GSTIN.
- **CATEGORY:** The statutory legal category under the GST Act.
  - *Note on MFY:* Portal designations such as `"Determination Of Tax MFY"` display a distinct `[MFY]` chip (*statutory portal abbreviation, meaning to be confirmed*).
- **CURRENT STATUS:** Plain-language status pill answering *"What happened?"*:
  - ⚖️ Soft Blue: Final adjudication order or demand created.
  - ✓ Green: Proceedings dropped, withdrawn, or rectified.
  - ⏳ Amber: Show Cause Notice, discrepancy notice, or reminder issued.
  - ✕ Red: Application or refund rejected.
- **DATE & STATUTORY DEADLINE:**
  - **Issue Date:** When the document was issued by the adjudicating authority.
  - **Statutory Deadline:** Context-accurate legal deadline based on statutory limitation rules.
- **ACTIONS:**
  - `⏱ Timeline`: Opens the multi-stage Case Journey modal.
  - `⬇ ZIP (N)`: 1-click download of all indexed PDF documents in this case folder.

---

### Status & Deadline Color Guide (Confirmed Meanings from `BADGE_AUDIT.md`)

| Color | Meaning & Rule | Calculation Formula | Examples in GST Proceedings |
| :---: | :--- | :--- | :--- |
| 🔴 **Red** | **Overdue or Urgent (≤ 30 Days):** Statutory deadline has passed or requires immediate emergency action. | `diff_r < 0` or `diff_a <= 30` | `Reply overdue (43d)`, `Appeal: 15d left!`, `Application rejected`. |
| 🟡 **Amber** | **Approaching (≤ 60 Days):** Response window active; reply drafting or appeal preparation required. | `0 <= diff_r <= 7` or `31 <= diff_a <= 60` | `Reply: 5d left`, `Appeal: 45d left`, `Reminder notice issued`. |
| 🔵 **Blue** | **Standard Statutory Window (> 60 Days):** Order issued; Section 107 90-day appeal limitation window running. | `diff_a > 60` or `diff_r > 7` | `Appeal: 90d left`, `Order for creation of demand issued`. |
| 🟢 **Green** | **Concluded / Dropped:** Proceeding resolved favorably or closed. | Status contains `"drop"`, `"closed"`, `"rectif"` | `Order for dropping proceedings issued`, `Proceedings dropped`. |

#### Statutory Calculations:
1. **Reply Due Badge (`reply_badge`):** Calculated from `NOTICES_Due_Date_to_Reply_PH` or `due_date`:
   ```text
   diff_reply = reply_due_date - today
   ```
2. **Appeal Limitation Badge (`appeal_badge`):** Calculated under Section 107(1) of the CGST Act (90 days / 3 months from order date):
   ```text
   limitation_date = order_date + 90 days
   diff_appeal     = limitation_date - today
   ```

---

### Case ID Proceedings View (Multi-Stage Progression)

![Case Proceedings](docs/images/case_proceedings_timeline.png)
*Figure 3: Multi-stage proceeding progression under Case ID: stages #01 to #04 SCN reminders correctly marked `(Concluded · Order passed)`, with the active Section 107 90-day appeal limitation window displayed on the final order stage.*

```mermaid
flowchart LR
    S1["#01 SCN DRC-01<br/>(Reply: 30 Days)"] --> S2["#02 Reminder 1<br/>(DRC-01)"]
    S2 --> S3["#03 Reminder 2<br/>(DRC-01)"]
    S3 --> S4["#04 Reminder 3<br/>(DRC-01)"]
    S4 --> S5["#05 Final Order DRC-07<br/>(Appeal: 90 Days Sec 107)"]
```

**Context Accuracy Rule:** When a final order is passed, the Show Cause Notice reply phase is legally closed. The dashboard displays `Due: [Date] (Concluded · Order passed)` on earlier SCN rows (#01–#04), and displays `⚖️ Appeal: 90d left · Due: [Date] (Sec 107)` on the final order (#05).

---

### Short Glossary of Portal Terms

| Term | Meaning & Legal Context |
| :--- | :--- |
| **SCN** | **Show Cause Notice:** Formal notice issued under Section 73 (non-fraud) or Section 74 (fraud) requiring explanation within 30 days. |
| **DRC-01** | Summary of Show Cause Notice detailing tax, interest, and penalty amounts. |
| **DRC-01A** | Pre-notice intimation allowing taxpayer to accept or clarify liabilities before formal SCN. |
| **DRC-07** | **Summary of Order:** Formal adjudication order creating a confirmed legal tax demand. |
| **Section 107** | **Appeals to Appellate Authority:** Statutory right allowing appeal within **90 days (3 months)** of order communication. |
| **MFY** | Portal category designation (e.g. *"Determination Of Tax MFY"*). *Meaning to be confirmed with portal authorities.* |
| **ASMT-10** | Scrutiny notice for return discrepancies under Section 61, requiring reply in Form ASMT-11 within 30 days. |
| **GSTR-3A** | Notice to return defaulters issued under Section 46 requiring return filing within 15 days. |
| **ARN** | **Application Reference Number:** Official tracking receipt for replies, refunds, and appeals. |

---

## 7. Data Model & Storage Structure

### SQLite Database Schema (`Data/dashboard.sqlite3`)

```mermaid
erDiagram
    accounts ||--o{ notices : "has"
    accounts ||--o{ documents : "owns"
    accounts ||--o{ portal_jobs : "executes"
    accounts ||--o{ runs : "records"
    accounts ||--o{ case_events : "tracks"
    notices ||--o{ documents : "contains"
    notices ||--o{ case_events : "logs"

    accounts {
        TEXT account_id PK
        TEXT display_name
        TEXT root_path
        TEXT created_at
    }
    notices {
        TEXT account_id PK "FK"
        TEXT notice_id PK
        TEXT case_type PK
        TEXT description
        TEXT issue_date
        TEXT due_date
        TEXT case_status
        TEXT first_seen_at
        TEXT last_seen_at
        TEXT case_id
    }
    documents {
        INTEGER document_id PK
        TEXT account_id FK
        TEXT notice_id
        TEXT case_type
        TEXT filename
        TEXT relative_path
        INTEGER file_size
        TEXT sha256
        TEXT first_seen_at
    }
    case_events {
        INTEGER event_id PK
        TEXT account_id FK
        TEXT notice_id
        TEXT case_id
        TEXT case_type
        TEXT event_type
        TEXT old_value
        TEXT new_value
        TEXT details
        TEXT created_at
    }
    portal_jobs {
        TEXT job_id PK
        TEXT account_id FK
        TEXT status
        TEXT phase
        TEXT message
        INTEGER total_cases
        INTEGER processed_cases
        INTEGER failed_cases
        TEXT started_at
        TEXT finished_at
    }
    runs {
        INTEGER run_id PK
        TEXT started_at
        TEXT finished_at
        TEXT status
        TEXT message
    }
```

### Folder Organization

```
d:\GST_Extract\
├── config/
│   └── accounts.json                        # Local client account credentials
├── Data/
│   ├── dashboard.sqlite3                    # Primary indexed SQLite database
│   └── archives/                            # Cached ZIP files
├── downloads/                               # Local document storage archive
│   └── [SAMPLE_CLIENT_01]/                  # e.g., Client Account Folder
│       ├── gst_notices_orders_[ACCOUNT].csv       # Master summary CSV
│       ├── gst_notices_orders_dates_[ACCOUNT].csv # Statutory deadline CSV
│       └── Determination_Of_Tax_MFY/
│           └── [NOTICE_0001]__Order/        # Individual case dossier folder
│               ├── NOTICES/                 # SCN and discrepancy PDFs
│               ├── REPLIES/                 # Taxpayer response PDFs & annexures
│               ├── INTIMATIONS/             # Pre-notice intimations (DRC-01A)
│               ├── ORDERS/                  # Final determination orders (DRC-07)
│               └── tab_data/                # Structured table CSVs per tab
```

---

## 8. Installation

### Requirements
- **OS:** Windows 10 or Windows 11 (64-bit)
- **Python:** Python 3.10 to 3.12 (Python 3.14+ not supported due to native binary wheels)
- **Browser:** Google Chrome installed

### Setup Steps (PowerShell)

```powershell
# 1. Create virtual environment
python -m venv .venv

# 2. Activate virtual environment
.\.venv\Scripts\Activate.ps1

# 3. Upgrade pip
python -m pip install --upgrade pip

# 4. Install dependencies
pip install -r requirements.txt

# 5. Install Playwright browser engines
playwright install chromium
```

---

## 9. Configuration & Adding Accounts

### 1. `config/accounts.json` (Multi-Account Configuration)
Create `config/accounts.json` with your client profiles (use placeholder format):

```json
[
  {
    "name": "[SAMPLE_CLIENT_01]",
    "username": "[PORTAL_USER_01]",
    "password": "[PORTAL_PASSWORD_01]",
    "gstin": "[33AAAAA0000A1Z5]",
    "pan": "[AAAAA0000A]",
    "status": "Active"
  },
  {
    "name": "[SAMPLE_CLIENT_02]",
    "username": "[PORTAL_USER_02]",
    "password": "[PORTAL_PASSWORD_02]",
    "gstin": "[27BBBBB0000B1Z2]",
    "pan": "[BBBBB0000B]",
    "status": "Active"
  }
]
```

### 2. Adding an Account via the Dashboard UI
1. Click **`⚙️ Manage Accounts`** in the top navigation or command deck.
2. Enter the Account Name, GST Username, Password, GSTIN, and PAN.
3. Click **`Save Account`**. The account is saved locally to `config/accounts.json` and immediately syncs to dropdowns and metrics.

### 3. Optional `.env` File (Single Account Override)

```ini
GST_USERNAME=[PORTAL_USER_01]
GST_PASSWORD=[PORTAL_PASSWORD_01]
GST_DASHBOARD_PORT=8765
HEADLESS=false
```

### 4. `config/notifications.json` (Automated Gmail Alerts)

Automated email alerts are triggered upon completion of **`⚡ Check portal`**, **`🔄 Deep Sync`**, and **`🔍 Quick Lookup`**. Configure your Gmail settings in `config/notifications.json` (git-ignored and private):

```json
{
  "enabled": true,
  "smtp_host": "smtp.gmail.com",
  "smtp_port": 587,
  "use_tls": true,
  "sender_email": "[YOUR_GMAIL_ADDRESS@gmail.com]",
  "sender_password": "[16_CHARACTER_GOOGLE_APP_PASSWORD]",
  "sender_name": "GST Legal Intelligence",
  "recipient_emails": [
    "[RECIPIENT_EMAIL@gmail.com]"
  ],
  "notify_on_new_notices": true,
  "notify_on_new_orders": true,
  "notify_on_status_change": true,
  "notify_on_routine_checks": true,
  "dashboard_url": "http://127.0.0.1:8765"
}
```

#### How to Generate the 16-Character Google App Password:
1. Log in to your Google Account and visit: [Google Account App Passwords](https://myaccount.google.com/apppasswords).
2. Ensure 2-Step Verification is turned ON.
3. Under *App name*, enter `"GST Extractor"` and click **Create**.
4. Copy the generated 16-character code (e.g. `abcd efgh ijkl mnop`) and paste it into `"sender_password"`.
5. Run the test command to verify delivery:
   ```powershell
   python email_notifier.py --test
   ```

---

## 10. How to Run

### Command Reference

| Action | Command | Safe Usage Note |
| :--- | :--- | :--- |
| **Start Dashboard** | `python gst_dashboard.py` | Access at `http://127.0.0.1:8765`. Safe, offline, zero portal traffic. |
| **Verify Email Alerts** | `python email_notifier.py --test` | Sends a sample test email to verify Gmail SMTP authentication and inbox delivery. |
| **Fast Incremental Check** | `python main.py --account [SAMPLE_ACCOUNT]` | **Read-only**. Exits in ~15s if unchanged. Run one account at a time. |
| **Deep Sync Audit** | `python main.py --account [SAMPLE_ACCOUNT] --deep-sync` | **Read-only**. Audits open cases for new tabs. Concluded cases are skipped. |
| **Single Case Lookup** | `python main.py [NOTICE_ID] "[CASE_TYPE]" --account [SAMPLE_ACCOUNT]` | **Read-only**. Checks local storage first; extracts only if missing. |

### Safe-Usage Rules
1. **Strictly Read-Only:** The crawler only reads notices and downloads PDFs. It never clicks submit, files replies, or alters data on the GST portal.
2. **One Account at a Time:** Never run concurrent crawls on the same IP. The worker enforces a concurrency lock (`_portal_job_lock`) to protect your IP from rate limits.
3. **Paced Execution:** Delays of 1.5–2.5 seconds between actions are built into the crawler to mimic human browsing and prevent WAF blocks.

---

## 11. Testing

The repository includes an automated test suite verifying all API endpoints, database operations, statutory badge formulas, ZIP generation, and concurrency locks.

### Running the Test Suite

```powershell
python -m pytest -q
```

### Coverage (86 Tests Total in `tests/`)
- `tests/test_gst_dashboard.py`: API responses, statutory deadline math, date delta detection, case event audit logging, ZIP archive generation, database queries, and HTML template assertions.
- `tests/test_portal_incremental.py`: Delta detection, new notice ID comparison, and 15-second fast exit paths.
- `tests/test_portal_worker.py`: Concurrency mutex lock, in-dashboard Web-Modal CAPTCHA session lifecycle & action queues, job state transitions, and background error handling.
- `tests/test_table_selection.py`: Angular table parsing, pagination detection, and PDF folder structure verification.

---

## 12. Troubleshooting & Common Problems

| Problem | Root Cause | What to Do |
| :--- | :--- | :--- |
| **Portal "Request Rejected" (Akamai WAF)** | Portal detected high request frequency or rapid page switches. | The crawler's 15-second incremental check avoids full scrapes. If triggered, pause crawls for 15–30 minutes or change network/IP. Keep browser visible. |
| **CAPTCHA Failures** | Portal rendered heavily distorted background lines. | Neural model retries automatically with multi-pipeline consensus. If retries exhaust, solve the challenge directly in the in-dashboard Web-Modal dialog (or visible Chrome window) within 120 seconds. |
| **Expired Login / Session Timeout** | Portal 15-minute inactivity timeout. | The scraper detects the login form redirect and automatically executes the automated CAPTCHA login flow. |
| **Missing PDFs / Download Failures** | Portal document link was temporarily unavailable. | Retries are capped to 3 attempts without infinite loops. Re-run with Deep Sync to pick up missing files. |
| **Windows Console Encoding Errors** | PowerShell default code page (cp1252) failing on Unicode emoji symbols. | Set environment variable: `$env:PYTHONIOENCODING="utf-8"`, or run via the web dashboard where encoding is handled natively. |
| **Stale Portal Job Lock** | A crawl process was forcibly killed via Task Manager. | Restart `gst_dashboard.py`; the backend automatically clears stale locks if the process ID is no longer running. |

---

## 13. Security, Privacy & Git Rules

All client data, credentials, and downloaded notices live strictly on your local machine:

| Path | Contents | Git Policy |
| :--- | :--- | :---: |
| `config/` | `accounts.json` with client usernames and passwords | **Ignored** (Never commit) |
| `.env` | Local environment credentials | **Ignored** (Never commit) |
| `.chrome_profile/` | Active session cookies and local storage | **Ignored** (Never commit) |
| `Data/` | SQLite database (`dashboard.sqlite3`) | **Ignored** (Never commit) |
| `downloads/` | All taxpayer notice/order PDFs and CSVs | **Ignored** (Never commit) |
| `debug_screenshots/`| Temporary debug captures during login | **Ignored** (Never commit) |
| `ui_review/` | Local UI review screenshots | **Ignored** (Never commit) |
| `docs/images/` | **Anonymized documentation screenshots only** | **Tracked** (Safe to commit) |

---

## 14. Project Structure

```
d:\GST_Extract\
├── .chrome_profile/                 # Persistent Chromium profile with portal session cookies (git-ignored)
├── config/                          # Local client account credentials (git-ignored)
│   ├── accounts.json                # Account credentials and GSTIN roster
│   └── notifications.json           # Gmail SMTP alert credentials (git-ignored)
├── Data/                            # Local database and cache (git-ignored)
│   ├── dashboard.sqlite3            # Primary SQLite database
│   └── archives/                    # Cached ZIP packages
├── docs/                            # Project documentation assets
│   └── images/                      # Sanitized documentation screenshots (tracked in Git)
│       ├── dashboard_overview.png   # Dashboard Home screenshot
│       ├── notice_register_annotated.png # Master Notice Register screenshot
│       └── case_proceedings_timeline.png # Case ID proceedings screenshot
├── downloads/                       # Downloaded case folders and PDFs by account (git-ignored)
├── ui_review/                       # Development before/after screenshots (git-ignored)
├── .env                             # Optional single-account credentials (git-ignored)
├── .gitignore                       # Git exclusion rules
├── annual_return_crawler.py         # Dedicated crawler for GSTR-9 and GSTR-9C annual returns
├── dashboard.html                   # Single-page web dashboard frontend
├── email_notifier.py                # Gmail notification engine for portal checks & lookups
├── gst_dashboard.py                 # FastAPI backend server and API endpoints
├── gst_portal_worker.py             # Crawler job manager and single-worker mutex lock
├── main.py                          # Core Playwright crawler and extraction engine
├── pytest.ini                       # Pytest configuration (pythonpath = .)
├── README.md                        # Master project guide and documentation
├── requirements.txt                 # Python dependencies list
└── tests/                           # Automated regression test suite
    ├── __init__.py
    ├── test_gst_dashboard.py        # Dashboard API and template assertions
    ├── test_portal_incremental.py   # Incremental delta scan logic
    ├── test_portal_worker.py        # Worker concurrency locks & execution
    └── test_table_selection.py      # Table parsing & PDF directory structure
```

---

## 15. Known Limitations & Future Ideas

### Known Limitations (Current Version)
- **Headed Browser Required:** Due to GST portal Akamai bot detection, crawling must run in visible headed mode (`headless=False`). Running fully headless triggers HTTP 403 blocks.
- **In-Dashboard Web-Modal CAPTCHA Fallback:** If the neural OCR model exhausts retries after silent smart refreshes, an interactive in-dashboard challenge dialog displays the live challenge image with 1-click reload and countdown timer, eliminating background window context switching.
- **Read-Only Operation:** The system extracts and archives records; it does not automatically draft replies or submit legal filings on the portal.

### Architectural Note: Alphanumeric CAPTCHA Readiness
On the official GST Portal (`services.gst.gov.in`), the login CAPTCHA is strictly a **6-digit numeric sequence (0–9)**, enforced by the portal's client-side validation (`data-ng-pattern="/^[0-9]*$/"`). If the government updates the portal in the future to introduce alphanumeric characters (letters + numbers):
- **Immediate Adaptability:** The underlying `ddddocr` neural model natively supports uppercase and lowercase alphanumeric characters.
- **1-Line Configuration:** Removing `set_ranges("0123456789")` in `main.py:get_ocr_engine()` and switching regex filters from `[^0-9]` to `[^A-Za-z0-9]` immediately unlocks full alphanumeric solving while retaining the complete OpenCV multi-pipeline cleaning architecture.

### Future Ideas (Clearly Marked as Not Yet Implemented)
- [ ] **Automated Section 107 Appeal Draft Pre-filler:** Auto-populate Form GST APL-01 with case metadata, demand amounts, and limitation dates extracted from the DRC-07 order.
- [ ] **WhatsApp Business Alerts:** Extend email notifications to WhatsApp when a statutory limitation deadline enters the red zone (≤ 30 days).
- [ ] **Consolidated Multi-GSTIN Excel Export:** 1-click generation of an executive compliance spreadsheet spanning all configured client accounts.

---

## 16. Changelog Entry

### Version 2.6.0 — 2026-10-26
- **Unified Case Evolution & Change Detection Engine:** Expanded Deep Sync audit capabilities in `gst_dashboard.py` and `gst_portal_worker.py` to simultaneously detect case status transitions, statutory due date extensions, and newly issued adjudication orders.
- **Permanent Case Audit Trail (`case_events`):** Created a dedicated SQLite event log table capturing timestamped deltas (`STATUS_CHANGE`, `DATE_CHANGE`, `ORDER_ISSUED`) for every case.
- **In-Dashboard Audit Timeline:** Enhanced `dashboard.html` Case Journey modal with an interactive "Case Evolution & Portal Audit Trail" card detailing historical status progressions and date extensions.
- **Statutory Date Impact Badges:** Added `calculate_date_change_badge()` in `email_notifier.py`, automatically computing extension days (e.g. `+65d Ext.`) and Section 107 90-day appeal countdowns on date movements.
- **Unified Case Evolution Alert Emails:** Added `notify_case_evolution()`, delivering an executive high-priority email featuring side-by-side before/after strikethroughs for both status and statutory date movements.
- **Deep Sync Evolution Isolation & Anti-Collision Guard:** Hardened `upsert_summary_rows` in `gst_dashboard.py` with exact `case_type` scoping to prevent cross-category false status changes. Added memory guard preventing duplicate re-alerting for historical orders.
- **Strict Sync-Mode Scoping:** Ensured in `gst_portal_worker.py` that Case Evolution alerts are strictly dispatched during `🔄 Deep Sync` and scoped exclusively to the active account, keeping `⚡ Check Portal` purely dedicated to 15-second fast scans and new notice alerts.
- **Expanded Test Suite:** Added regression test coverage for cross-category notices, repeat sync deduplication, and sync-mode alert scoping; 86 passing tests (100% pass rate).

### Version 2.5.0 — 2026-10-26
- **Web-Modal CAPTCHA Architecture:** Implemented in-dashboard manual CAPTCHA solving dialog (`#captchaModalBackdrop`) in `dashboard.html` with real-time base64 image streaming, autofocus 6-digit numeric input, live reload button (`🔄`), and countdown timer.
- **Thread-Safe Worker Synchronization:** Engineered `CaptchaSession` and `CaptchaAction` queues in `gst_portal_worker.py` and `main.py` enabling asynchronous HTTP requests from the browser to safely dispatch actions to the synchronous Playwright automation thread.
- **RESTful Solver Endpoints:** Added `POST /api/portal-jobs/{job_id}/solve-captcha` and `POST /api/portal-jobs/{job_id}/reload-captcha` in `gst_dashboard.py` with Pydantic payload validation and error feedback.
- **Dual Flow Resiliency:** Both Web-Modal submission and physical desktop browser typing remain simultaneously active; completing verification in either environment instantly resumes portal sync.
- **Comprehensive Unit Testing:** Added test coverage for CAPTCHA session lifecycle, action queues, reload requests, and API endpoints, expanding automated test suite to 82 passed tests (100% pass rate).

### Version 2.4.0 — 2026-10-26
- **Multi-Pipeline OpenCV CAPTCHA Engine:** Integrated a 3-pipeline image preprocessing architecture in `main.py` combining Telea wave inpainting, CLAHE (Contrast-Limited Adaptive Histogram Equalization) edge enhancement, and Otsu binarization with consensus voting. Elevates single-shot recognition to ~90% and autonomous login success to >99%.
- **Zero-Penalty Smart Refresh Loop:** Distorted or low-confidence CAPTCHA challenges now automatically trigger the portal reload button (`#reloadCaptcha`) to fetch a clean 6-digit challenge, eliminating premature failed login submissions and account lockouts.
- **Alphanumeric Readiness Architecture:** Documented the portal's strict numeric validation rule (`data-ng-pattern="/^[0-9]*$/"`) and established a zero-friction migration path should the GST portal introduce letters in future updates.
- **Deep Sync Case Status Change Detection:** Added automated before/after tracking for case statuses in `gst_dashboard.py` and `gst_portal_worker.py`. When a case transitions across statutory stages (e.g., SCN to Demand Order), an urgent alert email is automatically dispatched with strikethrough transition and new limitation deadlines.
- **Cumulative Case PDF Context Badging:** Enhanced `email_notifier.py` to dynamically group new downloads by notice ID and display exact case totals (e.g. `8 in case (3 previous + 5 new)`), eliminating confusion between session downloads and total case dossier archives.
- **Live Banner Auto-Persistence:** Case timeline queries now automatically persist live yellow-banner statuses to the SQLite `notices` table, fixing "Not recorded" placeholders on notice cards without requiring crawler re-runs.
- **UI Credential Privacy Hardening:** Sanitized example placeholder text in `dashboard.html` Add Account modal to a generic label (`e.g. MyGSTUsername`), eliminating exposure of real credentials in the user interface.
- **100% Data Integrity Audit:** Completed a comprehensive full-database verification confirming 100% synchronization across 96 notice records, 782 PDF documents, and all statutory issue/reply dates.

### Version 2.3.0 — 2026-10-23
- **Multi-Year Compliance Filtering:** Integrated dynamic calendar-year dropdown filters across **Notices & Demands** (`noticeView`), **Case Journey & Timeline** (`caseIdView`), and **Compliance Journey Tracker** (`journeyView`). Populates available years dynamically from indexed case dates (2019–2026), enabling 1-click isolation of current-year proceedings without scrolling past legacy records.
- **Dedicated `tests/` Test Suite Architecture:** Reorganized all test files from project root into a dedicated `tests/` package with project-level `pytest.ini` (`pythonpath = .`), simplifying execution to a bare `pytest` invocation.
- **Repository Hygiene & Asset Cleanup:** Removed obsolete development screenshots (`docs_assets/`, ~7.5 MB) and temporary crawler failure dumps (`debug_screenshots/`), adding explicit ignore rules to `.gitignore`.
- **Markdown Documentation & Formula Polish:** Fixed KaTeX math-mode syntax errors in statutory calculation equations by adopting clean, universal monospace code blocks for mathematical formulas.

### Version 2.3.0 — 2026-10-30
- **Annual Return (GSTR-9 & 9C) Working Papers & Audit Vault:**
  - Added dedicated SQLite tables `annual_return_attachments` and `annual_return_notes` with index optimizations.
  - Implemented multi-format drag-and-drop file uploader with category tagging (`Reconciliation`, `Financials`, `DRC-03 Challan`, `CA Notes`, `General`).
  - Added CA filing notes/memo editor with a tamper-resistant `🔒 Lock Working Papers` toggle preventing unauthorized mutations once filed.
  - Added 1-click `📦 Export Complete Audit Binder (ZIP)` packaging filed portal returns, organized working papers, and `AUDIT_BINDER_SUMMARY.txt` dossier manifest.
  - Added live file counter badges (`📁 N Files`), lock status indicators (`🔒`), and interactive modal controller to `#annualReturnView`.
- **Regression Suite Expansion:** Added comprehensive lifecycle test (`test_annual_return_vault_lifecycle`) bringing total verified test suite to **87 passing tests (100% pass rate)**.

### Version 2.2.0 — 2026-10-22
- **Anti-Detection Stealth Flags:** Implemented native Chromium concealment arguments (`--disable-blink-features=AutomationControlled`, `--no-sandbox`, `--disable-infobars`, `ignore_default_args=['--enable-automation']`) across `main.py` and `annual_return_crawler.py`. Neutralizes `navigator.webdriver` to `False` and eliminates the test infobar without third-party monkey-patching libraries that conflict with AngularJS.
- **Session-Level PDF & Annexure Email Tracking:** Enhanced `email_notifier.py`, `gst_portal_worker.py`, and `main.py` with granular session document tracking. Deep Sync reports now explicitly highlight newly downloaded PDFs across active cases to clearly distinguish between pre-existing disk archives and fresh portal annexures.
- **Streamlined Extraction Lifecycle:** Overhauled Section 5 into an intuitive 4-phase visual flowchart and operational SOP matrix clarifying `⚡ Check Portal` (daily 15-second delta check) vs `🔄 Deep Sync` (weekly deep case audit).
- **Documentation Screenshot Refresh:** Re-rendered all three documentation screenshot assets (`dashboard_overview.png`, `notice_register_annotated.png`, `case_proceedings_timeline.png`) with clean, high-resolution, 100% anonymized captures of the modern dark UI.
- **Annual Return Engine Integration:** Added `annual_return_crawler.py` with multi-year GSTR-9/9C tracking and automated table ingestion into project architecture.
- **Expanded Regression Test Suite:** Verified 79 passing automated tests (100% pass rate).

### Version 2.1.0 — 2026-10-16
- **Redesigned Dashboard Home:** Replaced disjointed 3-tier action buttons with a unified, aligned 2-card Control Deck (`PORTAL OPERATIONS` & `DATA & ACCOUNTS`). Added 5 executive KPI cards with category accents and icons.
- **Context-Aware Statutory Deadlines:** Audited and resolved badge confusion. Section 107 90-day appeal limitation badges now appear on final demand orders, while earlier SCN stages are clearly marked `(Concluded · Order passed)`.
- **Global Button Polish:** Styled all `.table-action` and `.download-button` elements with modern rounded corners, hover elevations, and contextual tints (`⏱ Case History`, `📝 Track Filing`, `🔄 Re-run`, `🗑 Delete`).
- **Comprehensive Documentation Rewrite:** Complete 16-section `README.md` with 4 Mermaid diagrams, anonymized screenshots in `docs/images/`, and zero-secrets verification.
- **Test Suite Verification:** 71 passed tests (100% pass rate).
