# 🧾 GST Extractor

A local-first GST notice and order extraction tool for Windows. It combines a Python/Playwright portal scraper with a FastAPI dashboard, a SQLite index, and account-organized CSV/PDF files.

![Calculator and financial paperwork on a desk](https://images.unsplash.com/photo-1554224155-6726b3ff858f?auto=format&fit=crop&w=1600&q=85)

Photo: [Unsplash](https://unsplash.com).

![GST Extractor dashboard preview](dashboard-preview.png)

## ✨ What It Does

- **Check portal:** Opens a visible browser for the selected GST account, reads the portal notice/order pages, then extracts new case details and available documents. Complete CAPTCHA and login manually when prompted.
- **Sync local files:** Indexes existing account CSV exports and PDFs. The first sync establishes a baseline; it does not contact the GST portal.
- **Browse accounts:** Drill into an account, choose a case type, review its notice cards, and download that case's PDFs together as a ZIP.
- **Notice register:** Search and filter indexed cases by account and case type.
- **Progress and review:** See scanned pages, new IDs, processed cases, retries, and cases requiring manual review.
- **Reset generated data:** Clear the local index and generated downloads while retaining application code and configuration.

Notice identity is **account + `Notice_Demand_Order_Id` + `Type`**. An ID under Audit and the same ID under Determination Of Tax MFY are separate records; an identical ID/type pair is stored once.

## 🧭 How It Works

```mermaid
flowchart LR
    U[You] --> UI[Local dashboard]
    UI -->|Sync local files| CSV[Existing summary CSVs]
    UI -->|Check portal| W[Playwright worker]
    U <-->|Complete CAPTCHA and login| GST[GST portal]
    W -->|Open portal session| GST
    GST -->|Notice pages| W
    W -->|Extract unseen cases| OUT[Account folders: CSVs and PDFs]
    CSV --> DB[(SQLite index)]
    OUT --> DB
    DB --> UI
    UI -->|Accounts → category → notice| ZIP[Download case PDFs as ZIP]
```

## 🚀 Run Locally

From the project directory in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m pip install fastapi uvicorn
python gst_dashboard.py
```

Open <http://127.0.0.1:8765>. The standalone scraper can also be started with `python main.py`.

## 📖 Use the Dashboard

1. Select **Sync local files** to index existing exports. A first sync is marked as a baseline, not as newly extracted portal notices.
2. Choose an account and select **Check portal** for a live extraction. Finish CAPTCHA and login in the visible browser.
3. Open **Accounts**, choose an account, then choose a case type to see its notice/order cards and PDF counts. Use **Download all PDFs (.zip)** to get the case files together.
4. Use **Notice** to search the indexed register. **All Users** summarizes configured accounts and their indexed categories.

Portal list totals are trusted only after all pages have been read successfully. A failed or incomplete scan is not reported as “no new IDs.” Existing summary rows are preserved, and missing case folders can be retried.

## 🗂 Files and Data

```text
Data/dashboard.sqlite3                 Local index and job state
downloads/<account>/                   Account summary CSVs and case folders
downloads/<account>/<type>/<case>/     Tab CSVs and downloaded PDFs
config/accounts.json                   Local account configuration
```

Set `GST_DOWNLOADS_DIR` to use a different downloads root. The database stores searchable metadata and file paths; PDF contents remain in ordinary files. Back up `Data/` and the downloads directory together.

## 🧪 Tests

```powershell
python -m pytest -q
```

## 🔐 Security

- Keep GST credentials and downloaded tax records private. Local account configuration and `.env` files should not be committed.
- The dashboard binds to `127.0.0.1` by default. Do not expose it to a network without adding appropriate authentication and access controls.
- CAPTCHA is completed by the user; the scraper does not bypass it.
- **Delete all data** is destructive: it removes indexed data and generated archive folders/files. Back up anything you need first.
