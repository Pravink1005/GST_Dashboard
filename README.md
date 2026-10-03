# GST Extractor

A Windows-based tool for collecting GST notices, case details, tables, and documents for multiple accounts. This README describes the planned application architecture and development stages. It does not mean every planned feature is already implemented in the current scraper.

## Goal

Turn the current Python and Playwright scraper into a local web application that:

- Supports more than one GST account.
- Finds notices and orders that have not been processed before.
- Avoids downloading the same case documents on every run.
- Shows extraction progress, errors, and cases requiring manual review.
- Keeps CSV exports and PDF files organized by account and GST case type.

## Recommended First Version

Run the application on the Windows computer where the scraper and downloads are stored. Open its dashboard in a browser using a local address. This provides a website-like interface without initially hosting GST credentials or documents online.

## Architecture

```mermaid
flowchart TD
    U[User] -->|Open local dashboard| UI[Web dashboard]
    UI --> API[Python application server]
    API --> DB[(SQLite database)]
    API --> Q[Extraction job queue]
    Q --> W[Playwright worker]
    W -->|Open portal| GST[GST portal]
    U <-->|Complete CAPTCHA and login| GST
    W -->|Save PDFs and CSVs| FS[Local downloads folder]
    W -->|Save status and file paths| DB
    DB --> API
    FS --> API
    API --> UI
```

### Components

- **Dashboard:** Select accounts, start runs, view progress, search cases, review errors, and open exports or documents.
- **Python application server:** Receives dashboard requests and returns run and case information.
- **Job queue and worker:** Run long Playwright tasks separately from web requests so the dashboard stays responsive.
- **SQLite database:** Store account labels, notice IDs, run history, extraction status, and document paths. Do not store PDF contents in SQLite for the first version.
- **Local file storage:** Store actual PDFs and CSVs under `downloads/`.
- **Playwright:** Automate portal navigation and extraction. A person must complete portal CAPTCHA/login when required; the app must not bypass CAPTCHA.

## Incremental Extraction: Only Process New Notice IDs

Each run should read the complete notice/order list for one account and compare the IDs with those already saved for that account.

```mermaid
flowchart TD
    A[Start run for account] --> B[Read every portal list page]
    B --> C{Was the full list read successfully?}
    C -->|No| D[Mark run failed or incomplete]
    D --> E[Do not claim there are no new notices]
    C -->|Yes| F[Compare portal IDs with saved IDs]
    F --> G{Any unseen IDs?}
    G -->|No| H[Show: No new Notice/Demand Order IDs found]
    G -->|Yes| I[Queue only unseen IDs]
    I --> J[Extract case details and tables]
    J --> K[Download available PDFs]
    K --> L[Save results and statuses]
    L --> M[Show run summary]
```

### Expected behavior

1. Use a unique key made from the account and `Notice_Demand_Order_Id`. The same notice ID may exist under different accounts.
2. For a new ID, save its record and extract its case details, tables, and documents.
3. For an ID already known, skip opening and downloading its case again. The app may update its last-seen time and basic list fields.
4. If there are no new IDs, show a clear message: **No new Notice/Demand Order IDs found for this account.** Save the run result so the user can see when the check occurred.
5. Only show the no-new-items message after all list pages have loaded successfully. A partial or failed read must be reported as incomplete, not as an empty result.
6. Keep old records and files if a notice disappears from the portal. Mark it as not seen in the latest completed run instead of deleting it.

## What Goes in SQLite and What Goes in Folders

SQLite stores searchable information about cases and files. The PDF bytes stay in normal files on disk. For each downloaded document, the database can store its case ID, filename, relative path, document type, download status, and checksum.

Example folder layout:

```text
downloads/
└── SRS_Imp17/
    └── Appeal/
        └── ZD3306260176099__Appeal/
            ├── tab_data/
            │   └── APPLICATIONS.csv
            ├── APPLICATIONS/
            │   └── appeal_document.pdf
            └── ORDERS/
                └── order.pdf
```

Example SQLite tables for a later version:

- **accounts:** internal account ID and a display name. Avoid storing plain-text passwords here.
- **runs:** account, start/end time, result, and counts of new, completed, and failed cases.
- **notices:** account ID, notice ID, type, status, first-seen time, last-seen time, and extraction state. Add a uniqueness rule for account ID plus notice ID.
- **documents:** notice ID, filename, file path, document type, download result, and checksum.

Back up the SQLite database and `downloads/` together. If their backups are from different points in time, database file paths may not match the available files.

## Dashboard Pages

- **Home:** Latest run, new cases, failures, and account selection.
- **Accounts:** Add or select accounts.
- **Run extraction:** Start a check for one account.
- **Run details:** Progress, current case, errors, and retry status.
- **Cases:** Search by notice ID, type, status, or date.
- **Case details:** View extracted tables and links to saved files.
- **Exports:** Open or download summary CSV and date CSV exports.

## Suggested Build Stages

1. **Stabilize the existing scraper:** Keep current extraction behavior. Separate startup, login, list reading, case extraction, and CSV writing so they can be called independently.
2. **Add SQLite metadata:** Create tables for accounts, runs, notices, and documents. Import known notice IDs from existing CSV data before the first incremental run to reduce duplicate processing.
3. **Add safe incremental comparison:** Read the full portal list, compare IDs per account, and process only unseen IDs. Track incomplete runs and retries.
4. **Add a job worker:** Move long-running Playwright work away from the dashboard request. Store progress and checkpoints so interrupted jobs can be resumed safely.
5. **Build the local dashboard:** Add account selection, run controls, progress, search, case details, and links to exports and PDFs.
6. **Add reliability features:** Retry failed documents, avoid overwriting files, log errors, verify downloaded PDFs, and back up the database and downloads.
7. **Consider hosted multi-user support later:** First design authentication, authorization, secure credential storage, encryption, and deployment protections. Do not expose the initial local app to the public internet.

## Security Notes

- Keep credentials out of source code, committed files, and plain-text logs.
- The current local account configuration may contain sensitive credentials; protect it and plan to move secrets to Windows Credential Manager before sharing or packaging the application.
- Keep the first version bound to the local computer unless network access is intentionally secured.
- Do not automate around or bypass CAPTCHA. Ask the user to complete portal verification when needed.
- Restrict access to downloaded tax records and maintain regular backups.

## First Milestone

The first useful application milestone is a local dashboard that can start one account run, show its progress, detect unseen notice IDs, and open the resulting case folders and CSVs. Build and verify this before adding online hosting or multiple simultaneous users.
