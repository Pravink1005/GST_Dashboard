"""
GST Portal - Notices & Orders Extractor  (v3 - Dynamic tab detection)
--------------------------------------------------------------------------------
Flow:
  Launch browser -> fill username/password -> WAIT for you to manually
  solve the CAPTCHA and click Login -> detect successful login ->
  dismiss "Remind me later" popups -> Services > User Services >
  View Additional Notices/Orders -> read the main table (all pages) ->
  for each row click "View" -> scrape the yellow Case Details banner +
  dynamically detect available tabs -> for each tab read data and download
  PDFs -> merge everything -> write gst_notices_orders.csv

IMPORTANT:
  - This does NOT solve or bypass the CAPTCHA. A human must complete it
    in the visible browser window when prompted.
  - Tabs are dynamically detected (not hardcoded), so it works with any
    tab configuration

Setup:
    pip install playwright python-dotenv
    playwright install chromium

.env file (same folder):
    GST_USERNAME=your_username
    GST_PASSWORD=your_password
"""

import csv
import json
import os
import re
import sys
import time

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

load_dotenv()

USERNAME = os.getenv("GST_USERNAME")
PASSWORD = os.getenv("GST_PASSWORD")

LOGIN_URL = "https://services.gst.gov.in/services/login"
OUTPUT_CSV = "gst_notices_orders.csv"

MAIN_TABLE_HEADERS = [
    "Notice/Demand Order Id",
    "Type",
    "Notice / Order Description",
    "Date of Issuance",
    "Due Date",
    "Action",
]

BANNER_LABELS = [
    "Case ID",
    "GSTIN/UIN/Temporary ID",
    "Date Of Application/Case Creation",
    "Tax Periods(s)",
    "Status",
]

CSV_FIELDS = [
    "Notice_Demand_Order_Id",
    "Type",
    "Description",
    "Date_of_Issuance",
    "Due_Date",
    "Case_ID",
    "GSTIN",
    "Date_of_Application",
    "Tax_Periods",
    "Status",
    "PDF_Downloaded",
    "PDF_Files",
]

PDF_ROOT = "downloads"

if not USERNAME or not PASSWORD:
    sys.exit("ERROR: GST_USERNAME / GST_PASSWORD not found in .env")


# ---------------------------------------------------------------------------
# Login + popups
# ---------------------------------------------------------------------------

def wait_for_manual_login(page, timeout_seconds=180):
    """Wait for manual CAPTCHA solving and login."""
    try:
        page.fill("#username", USERNAME, timeout=5000)
        page.fill("#user_pass", PASSWORD, timeout=5000)
    except PWTimeout:
        print("(!) Could not auto-fill username/password - "
              "field selectors may need updating.")

    print("\n>>> Browser is open. Please manually enter the CAPTCHA")
    print(">>> and click LOGIN in the browser window now.")
    print(f">>> Waiting up to {timeout_seconds}s for login to complete...\n")

    try:
        page.wait_for_selector("text=Dashboard", timeout=timeout_seconds * 1000)
    except PWTimeout:
        sys.exit("Login was not detected within the timeout. Try again.")

    print(">>> Login detected. Continuing automatically...\n")


USER_SERVICES_LABEL = "User Services"
NOTICES_MENU_LABEL = "View Notices and Orders"

POPUP_CANDIDATE_TEXTS = [
    r"NO[\s,-]*REMIND ME LATER",
    r"REMIND ME LATER",
]


def dismiss_popups(page, max_attempts=6, pause_ms=500):
    """Best-effort popup dismissal."""
    for _ in range(max_attempts):
        clicked_this_round = False
        for text in POPUP_CANDIDATE_TEXTS:
            try:
                btn = page.locator("button, a").filter(
                    has_text=re.compile(text, re.IGNORECASE)
                ).last
                if btn.count() > 0 and btn.is_visible(timeout=300):
                    btn.click(timeout=1000, force=True)
                    clicked_this_round = True
                    page.wait_for_timeout(pause_ms)
            except Exception:
                continue
        if not clicked_this_round:
            return


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------

def _click_portal_link(page, label, timeout_ms=5000):
    """Click a portal anchor by its visible text."""
    link = page.locator("a").filter(
        has_text=re.compile(rf"^\s*{re.escape(label)}\s*$", re.IGNORECASE)
    ).first
    try:
        link.wait_for(state="visible", timeout=timeout_ms)
        link.click(timeout=timeout_ms)
    except Exception:
        # If wait fails but link exists, try clicking anyway
        if link.count() > 0:
            link.click(timeout=timeout_ms, force=True)
        else:
            raise


def go_to_notices_and_orders(page):
    """Navigate to Notices & Orders list."""
    dismiss_popups(page)
    for _ in range(4):
        try:
            _click_portal_link(page, "Services", timeout_ms=4000)
            break
        except Exception:
            dismiss_popups(page, max_attempts=2)
            page.wait_for_timeout(1500)
    else:
        debug_path = os.path.join(os.getcwd(), "navigation_debug.png")
        page.screenshot(path=debug_path, full_page=True)
        raise TimeoutError(
            "Services link did not become available. "
            f"Saved debug screenshot to {debug_path}."
        )
    page.wait_for_load_state("networkidle")
    _click_portal_link(page, USER_SERVICES_LABEL)
    page.wait_for_load_state("networkidle")
    _click_portal_link(page, NOTICES_MENU_LABEL)
    page.wait_for_load_state("networkidle")
    dismiss_popups(page)
    page.wait_for_selector("text=List of Notices & Orders", timeout=15000)


def set_page_size_100(page, required=False):
    """Select 100 rows per page."""
    for attempt in range(4):
        try:
            dismiss_popups(page, max_attempts=2)
            page.locator(".dimmer-holder").wait_for(state="hidden", timeout=3000)
        except Exception:
            pass

        try:
            size_button = page.get_by_text("100", exact=True).last
            size_button.wait_for(state="visible", timeout=5000)
            size_button.click(timeout=5000, force=True)
            page.wait_for_timeout(1500)
            table = find_main_table(page)
            if table.count() > 0 and table.locator("tbody tr").count() > 10:
                return True
            summary = page.locator("body").inner_text()
            if re.search(r"Showing\s+1\s+to\s+100\s+of\s+\d+", summary, re.IGNORECASE):
                return True
        except Exception:
            pass
        page.wait_for_timeout(1000)

    message = "Could not select page size 100."
    if required:
        raise TimeoutError(message)
    print(f"(!) {message} Continuing with current page size.")
    return False


# ---------------------------------------------------------------------------
# Table helpers
# ---------------------------------------------------------------------------

def get_header_index_map(table, expected_headers):
    """Map header names to column indices."""
    header_cells = table.locator("thead th")
    count = header_cells.count()
    index_map = {}
    for i in range(count):
        text = header_cells.nth(i).inner_text().strip()
        for expected in expected_headers:
            if expected.lower() in text.lower():
                index_map[expected] = i
    return index_map


def find_main_table(page):
    """Find the main notices table."""
    return page.locator("table:has-text('Notice/Demand Order Id')").first


def scrape_current_page_rows(page, page_number):
    """Scrape all rows from current page."""
    table = find_main_table(page)
    index_map = get_header_index_map(table, MAIN_TABLE_HEADERS)
    body_rows = table.locator("tbody tr")
    n = body_rows.count()

    rows = []
    for i in range(n):
        cells = body_rows.nth(i).locator("td")
        row = {
            "Notice_Demand_Order_Id": cells.nth(index_map["Notice/Demand Order Id"]).inner_text().strip()
            if "Notice/Demand Order Id" in index_map else "",
            "Type": cells.nth(index_map["Type"]).inner_text().strip()
            if "Type" in index_map else "",
            "Description": cells.nth(index_map["Notice / Order Description"]).inner_text().strip()
            if "Notice / Order Description" in index_map else "",
            "Date_of_Issuance": cells.nth(index_map["Date of Issuance"]).inner_text().strip()
            if "Date of Issuance" in index_map else "",
            "Due_Date": cells.nth(index_map["Due Date"]).inner_text().strip()
            if "Due Date" in index_map else "",
            "page_number": page_number,
            "row_index": i,
        }
        rows.append(row)
    return rows


def collect_all_main_rows(page):
    """Collect rows from all pagination pages."""
    all_rows = []
    page_number = 1
    while True:
        page.wait_for_timeout(500)
        rows = scrape_current_page_rows(page, page_number)
        print(f"  Page {page_number}: {len(rows)} rows")
        all_rows.extend(rows)

        next_btn = page.get_by_text("»", exact=True).last
        if next_btn.count() == 0 or not next_btn.is_visible():
            break

        try:
            disabled = next_btn.evaluate(
                """element => element.classList.contains('disabled') ||
                element.closest('li')?.classList.contains('disabled')"""
            )
        except Exception:
            disabled = False
        if disabled:
            break

        next_btn.click(timeout=5000)
        page.wait_for_timeout(1000)
        page_number += 1

    if page_number > 1:
        first_page = page.get_by_text("1", exact=True).last
        if first_page.count() > 0 and first_page.is_visible():
            first_page.click(timeout=5000)
            page.wait_for_timeout(1000)
    return all_rows


def return_to_notices_list(page):
    """Return to the main Notices list. Handles session expiration."""
    dismiss_popups(page)
    
    # Check for session expired message
    if page.get_by_text("Access Denied", exact=False).count() > 0 or \
       page.get_by_text("session is expired", exact=False).count() > 0 or \
       page.get_by_text("permission to access", exact=False).count() > 0:
        print("  ⚠ Session expired, logging back in...")
        page.goto(LOGIN_URL)
        page.wait_for_timeout(1000)
        wait_for_manual_login(page)
        dismiss_popups(page)
    
    try:
        page.go_back()
        page.wait_for_load_state("networkidle")
        dismiss_popups(page)
        page.wait_for_selector("text=List of Notices & Orders", timeout=6000)
        return
    except Exception:
        pass

    try:
        _click_portal_link(page, NOTICES_MENU_LABEL, timeout_ms=5000)
        page.wait_for_load_state("networkidle")
        dismiss_popups(page)
        page.wait_for_selector("text=List of Notices & Orders", timeout=6000)
        return
    except Exception:
        pass

    try:
        go_to_notices_and_orders(page)
    except Exception as e:
        print(f"  ⚠ Failed to return to list: {str(e)[:40]}")
        raise


def go_to_page_number(page, target_page_number, expected_row_index=None):
    """Navigate to a specific page number."""
    if find_main_table(page).count() == 0:
        return_to_notices_list(page)

    page.wait_for_selector("table:has-text('Notice/Demand Order Id') tbody", timeout=10000)
    if expected_row_index is not None:
        table = find_main_table(page)
        if table.locator("tbody tr").count() <= expected_row_index:
            set_page_size_100(page, required=True)
            table.locator("tbody tr").nth(expected_row_index).wait_for(
                state="attached", timeout=10000
            )

    first_page = page.get_by_text("1", exact=True).last
    if target_page_number > 1 and first_page.count() > 0 and first_page.is_visible():
        first_page.click(timeout=5000)
        page.wait_for_timeout(1000)

    current = 1
    while current < target_page_number:
        btn = page.get_by_text("»", exact=True).last
        if btn.count() == 0 or not btn.is_visible():
            break
        try:
            disabled = btn.evaluate(
                """element => element.classList.contains('disabled') ||
                element.closest('li')?.classList.contains('disabled')"""
            )
        except Exception:
            disabled = False
        if disabled:
            break
        btn.click()
        page.wait_for_timeout(1000)
        current += 1


# ---------------------------------------------------------------------------
# Case details (yellow banner + dynamic tabs)
# ---------------------------------------------------------------------------

def parse_banner(page):
    """Extract case banner information."""
    values = {
        "Case_ID": "",
        "GSTIN": "",
        "Date_of_Application": "",
        "Tax_Periods": "",
        "Status": "",
    }
    yellowbar = page.locator("yellowbar[detail]").first
    if yellowbar.count() > 0:
        raw_detail = yellowbar.get_attribute("detail", timeout=3000)
        if raw_detail:
            try:
                details = json.loads(raw_detail)
                values.update({
                    "Case_ID": details.get("Case ID", ""),
                    "GSTIN": details.get("GSTIN/UIN/Temporary ID", ""),
                    "Date_of_Application": details.get("Date Of Application/Case Creation", ""),
                    "Tax_Periods": details.get("Tax Periods(s)", ""),
                    "Status": details.get("Status", ""),
                })
                return values
            except json.JSONDecodeError:
                pass

    panel = page.locator("yellowbar, .panel-body").filter(
        has_text=re.compile(r"Case ID|GSTIN/UIN|Case Creation Date", re.IGNORECASE)
    ).last
    if panel.count() == 0:
        return values

    lines = [line.strip() for line in panel.inner_text().splitlines() if line.strip()]
    aliases = {
        "case id": "Case_ID",
        "gstin/uin": "GSTIN",
        "gstin/uin/temporary id": "GSTIN",
        "case creation date": "Date_of_Application",
        "date of application/case creation": "Date_of_Application",
        "tax periods(s)": "Tax_Periods",
        "status": "Status",
    }
    normalized = lambda text: re.sub(r"\s+", " ", text.strip().lower())
    for index, line in enumerate(lines[:-1]):
        key = aliases.get(normalized(line))
        if key:
            values[key] = lines[index + 1]
    return values


def get_available_tabs(page):
    """
    Dynamically detect ALL case detail tabs including hidden/disabled ones.
    Looks for actual tab buttons/links within tab containers.
    """
    tabs = []
    try:
        # Case-folder navigation is rendered as list-group anchors. Read the
        # label from each anchor so tab names remain dynamic.
        folder_tabs = case_folder_tabs(page)
        for i in range(folder_tabs.count()):
            tab = folder_tabs.nth(i)
            if not tab.is_visible():
                continue
            text = re.sub(r"\s+", " ", tab.inner_text()).strip()
            if text and text.upper() != "CLOSURE" and text not in tabs:
                tabs.append(text)
        if tabs:
            return tabs

        # Strategy 1: Look for tab containers
        tab_containers = [
            ".nav-tabs",
            "[class*='tabs']",
            ".tab-container",
            "ul[role='tablist']",
            ".list-group",  # GST portal uses list-group for tabs
        ]
        
        for container_selector in tab_containers:
            try:
                container = page.locator(container_selector).first
                if container.count() == 0:
                    continue
                
                # Find all tab items - even disabled ones
                tab_items = container.locator("li, a, button, [role='tab']")
                
                for i in range(tab_items.count()):
                    try:
                        element = tab_items.nth(i)
                        text = element.inner_text().strip()
                        
                        # Filter for actual tab names
                        if (text and 
                            len(text) < 50 and 
                            text not in tabs and
                            not any(x in text.lower() for x in ["dashboard", "services", "logout", "login", "profile", "help", "news", "register", "home"])):
                            tabs.append(text)
                    except Exception:
                        continue
                
                if tabs:
                    return tabs
            except Exception:
                continue
    except Exception:
        pass
    
    # Fallback: common GST portal tabs (use spaces, not underscores)
    return ["INTIMATIONS", "NOTICES", "REPLIES", "ORDERS", "PAYMENT DETAILS", "ACKNOWLEDGEMENT"]


def has_visible_no_records(page):
    """Return true only when the active visible content says it is empty."""
    messages = page.get_by_text("No Records Found", exact=False)
    for index in range(messages.count()):
        try:
            if messages.nth(index).is_visible():
                return True
        except Exception:
            continue
    return False


def case_folder_tabs(page):
    """Locate tabs in both the legacy and newer GST case pages."""
    return page.locator(
        "gst-case-folder div.list-group > a, "
        "div.list-group > a[ng-click*='listClick']"
    )


def document_identity(label, href):
    """Return a stable filename identity when the portal exposes one."""
    for value in (label, href):
        match = re.search(r"([^/?#\\]+\.pdf)(?:[?#].*)?$", value, re.IGNORECASE)
        if match:
            return match.group(1).lower()
    return ""


def download_tab_pdfs(page, reference_number, tab_name):
    """
    Download all PDFs from the current tab.
    Creates: downloads/[Reference_Number]/[TAB_NAME]/
    Prevents duplicate downloads with better deduplication.
    """
    saved = []
    seen = set()
    document_seen = set()
    total_pdf_count = 0
    
    # Check if tab has no data
    # Prefer the table that owns the attachment/document column. The case
    # page can contain other tables before the active tab's data table.
    tables = page.locator("table")
    table = None
    attachment_index = None
    for table_index in range(tables.count()):
        candidate_table = tables.nth(table_index)
        if not candidate_table.is_visible():
            continue
        headers = candidate_table.locator("thead th, thead td")
        for header_index in range(headers.count()):
            header = re.sub(r"\s+", " ", headers.nth(header_index).inner_text()).strip().lower()
            if header in ("attachment", "attachments", "document"):
                table = candidate_table
                attachment_index = header_index
                break
        if table is not None:
            break

    if table is None:
        # Keep a fallback for tabs whose portal markup has no table headers.
        visible_tables = [
            tables.nth(i) for i in range(tables.count())
            if tables.nth(i).is_visible()
        ]
        if not visible_tables:
            return saved
        table = visible_tables[0]

    body_rows = table.locator("tbody tr")
    n = body_rows.count()
    
    if n == 0:
        return saved
    
    for i in range(n):
        row = body_rows.nth(i)
        
        # Create folder
        folder = os.path.join(
            PDF_ROOT,
            re.sub(r"[^A-Za-z0-9_.-]", "_", reference_number),
            tab_name
        )
        
        if attachment_index is not None:
            cells = row.locator("td")
            if cells.count() <= attachment_index:
                continue
            candidates = cells.nth(attachment_index).locator(
                "a, button, [role='button'], [ng-click], [onclick]"
            )
        else:
            candidates = row.locator(
                "a, button, [role='button'], [ng-click], [onclick]"
            )

        candidate_count = candidates.count()
        if candidate_count == 0:
            print(f"      (!) [{tab_name}] No download control in row {i + 1}")
        
        row_pdf_count = 0
        for j in range(candidate_count):
            candidate = candidates.nth(j)
            try:
                label = candidate.inner_text().strip()
                href = candidate.get_attribute("href") or ""
                ng_click = candidate.get_attribute("ng-click") or ""
                onclick = candidate.get_attribute("onclick") or ""
                title = candidate.get_attribute("title") or ""
                aria_label = candidate.get_attribute("aria-label") or ""
                hashkey = candidate.get_attribute("hashkey") or ""
                ekey = candidate.get_attribute("ekey") or ""
                
                # Skip empty elements
                if not label and not href and not ng_click and not onclick:
                    continue
                
                # Build metadata for detection
                metadata = " ".join((label, href, ng_click, onclick, title, aria_label)).lower()
                
                # Check if this looks like a download/PDF link
                is_pdf = ".pdf" in metadata
                is_likely_doc = any(x in metadata for x in [
                    "download", "view", "attachment", "file", "document",
                    "pdf", "annexure", "schedule", "letter"
                ])
                
                # Attachment/document cells can contain icon-only links.
                if attachment_index is None and not (is_pdf or is_likely_doc):
                    continue
                
                # GST often reuses the same label (for example, "Download")
                # for documents in different rows. Include the row and the
                # directive's document identity in the deduplication key.
                unique_key = (
                    f"{i}|{href}|{label}|{ng_click}|{hashkey}|{ekey}"
                )
                if unique_key in seen:
                    continue
                file_identity = document_identity(label, href)
                if file_identity and file_identity in document_seen:
                    continue
                seen.add(unique_key)
                if file_identity:
                    document_seen.add(file_identity)
                # Display what we're downloading
                display_label = label[:40] if label else "Attachment"
                print(f"      [{tab_name}] Downloading: {display_label}")
                
                # Set up download intercept and click
                with page.expect_download(timeout=15000) as download_info:
                    candidate.click(timeout=3000, force=True)
                
                download = download_info.value
                os.makedirs(folder, exist_ok=True)
                filename = re.sub(
                    r"[^A-Za-z0-9_.-]", "_",
                    download.suggested_filename or f"attachment_{total_pdf_count + 1}.pdf"
                )
                path = os.path.join(folder, filename)
                if os.path.exists(path):
                    stem, extension = os.path.splitext(filename)
                    suffix = 2
                    while os.path.exists(path):
                        path = os.path.join(folder, f"{stem}_{suffix}{extension}")
                        suffix += 1
                download.save_as(path)
                saved.append(os.path.relpath(path))
                total_pdf_count += 1
                row_pdf_count += 1
                page.wait_for_timeout(500)
            except Exception as error:
                seen.discard(unique_key)
                if file_identity:
                    document_seen.discard(file_identity)
                print(
                    f"      (!) [{tab_name}] Download failed in row {i + 1}: "
                    f"{type(error).__name__}: {str(error)[:100]}"
                )
                continue
        
        if row_pdf_count > 0:
            print(f"      ✓ [{tab_name}] Downloaded {row_pdf_count} PDF(s) from row {i+1}")
    
    if total_pdf_count > 0:
        print(f"      ✓ [{tab_name}] Total: {total_pdf_count} PDF(s)")
    
    return saved


def scrape_case_details(page, notice_id):
    """
    Scrape case details: banner + all available tabs + PDFs.
    Gracefully handles missing tabs and "No Records Found" cases.
    """
    banner = parse_banner(page)
    tabs_data = {}
    pdf_files = []
    reference_number = banner.get("Case_ID", notice_id)

    try:
        case_folder_tabs(page).filter(
            has_text=re.compile(r"\S")
        ).first.wait_for(state="visible", timeout=15000)
    except PWTimeout:
        print("  (!) Case folder tabs did not finish loading")
    
    available_tabs = get_available_tabs(page)
    for wanted in ("NOTICES", "REPLIES"):
        if not any(tab.strip().upper() == wanted for tab in available_tabs):
            if page.get_by_text(wanted, exact=True).count() > 0:
                available_tabs.append(wanted)
    # Download the requested document tabs first, then continue scraping any
    # additional tabs that are present on this case.
    priority_tabs = [
        tab for wanted in ("NOTICES", "REPLIES")
        for tab in available_tabs
        if tab.strip().upper() == wanted
    ]
    available_tabs = priority_tabs + [
        tab for tab in available_tabs if tab not in priority_tabs
    ]
    print(f"  Detected tabs: {', '.join(available_tabs)}")
    
    for tab in available_tabs:
        try:
            print(f"  → Processing tab: '{tab}'")
            
            # Normalize tab name and try multiple variations
            # Try exact match first, then partial, then variations
            tab_variations = [
                tab,
                tab.replace("_", " "),  # PAYMENT_DETAILS → PAYMENT DETAILS
                tab.replace(" ", ""),   # PAYMENT DETAILS → PAYMENTDETAILS
            ]
            
            tab_locator = None
            for variant in tab_variations:
                tab_locator = case_folder_tabs(page).filter(
                    has_text=re.compile(
                        rf"^\s*{re.escape(variant)}\s*$", re.IGNORECASE
                    )
                )
                if tab_locator.count() > 0:
                    break
            
            if tab_locator is None or tab_locator.count() == 0:
                # Try partial match if exact match fails
                tab_locator = case_folder_tabs(page).filter(
                    has_text=re.compile(re.escape(tab), re.IGNORECASE)
                )
                if tab_locator.count() == 0:
                    print(f"    ⊘ Tab '{tab}' not found on page")
                    continue
            
            # Try clicking with longer timeout (5 seconds for slow-loading tabs)
            try:
                tab_locator.first.click(timeout=5000)
            except:
                # If first click times out, try again
                page.wait_for_timeout(1000)
                tab_locator.first.click(timeout=5000)
            
            page.wait_for_timeout(1200)  # Increased wait after tab click
            dismiss_popups(page)
            
            # Check if the active tab has data, ignoring hidden tab panels.
            if has_visible_no_records(page):
                print(f"    ⊘ No records in '{tab}' tab")
                tabs_data[tab] = []
                continue
            
            # Extract table data
            tables = page.locator("table")
            if tables.count() > 0:
                table = tables.first
                header_cells = table.locator("thead th, thead td")
                headers = []
                for i in range(header_cells.count()):
                    try:
                        headers.append(header_cells.nth(i).inner_text().strip())
                    except:
                        pass
                
                body_rows = table.locator("tbody tr")
                rows_data = []
                for i in range(body_rows.count()):
                    cells = body_rows.nth(i).locator("td")
                    row_dict = {}
                    for j in range(min(len(headers), cells.count())):
                        try:
                            row_dict[headers[j]] = cells.nth(j).inner_text().strip()
                        except:
                            pass
                    if row_dict:
                        rows_data.append(row_dict)
                tabs_data[tab] = rows_data
            else:
                tabs_data[tab] = []
            
            # Download PDFs from this tab
            tab_pdfs = download_tab_pdfs(page, reference_number, tab)
            pdf_files.extend(tab_pdfs)
            if len(tab_pdfs) == 0:
                print(f"    ✓ [{tab}] No PDFs in this tab (data exists but no files)")
            
        except Exception as e:
            error_str = str(e)[:40]
            if "Timeout" in str(e):
                print(f"    ⊘ Timeout loading tab '{tab}' (skipped)")
            else:
                print(f"    ⊘ Skipped tab '{tab}': {error_str}")
            tabs_data[tab] = []
    
    return banner, tabs_data, pdf_files


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    enriched_rows = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=100)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        page.goto(LOGIN_URL)
        wait_for_manual_login(page)
        page.wait_for_timeout(1500)
        dismiss_popups(page)

        print("Navigating to Notices & Orders list...")
        go_to_notices_and_orders(page)
        set_page_size_100(page, required=True)

        print("Collecting rows from every page...")
        main_rows = collect_all_main_rows(page)
        print(f"Total rows collected: {len(main_rows)}")

        for index, row in enumerate(main_rows, start=1):
            print(
                f"[{index}/{len(main_rows)}] Opening "
                f"{row['Notice_Demand_Order_Id']} "
                f"(page {row['page_number']}, row {row['row_index'] + 1})..."
            )

            detail = {
                "Case_ID": "",
                "GSTIN": "",
                "Date_of_Application": "",
                "Tax_Periods": "",
                "Status": "",
                "PDF_Downloaded": "No",
                "PDF_Files": "",
            }
            opened_detail = False

            try:
                go_to_page_number(
                    page,
                    row["page_number"],
                    expected_row_index=row["row_index"],
                )
                table = find_main_table(page)
                body_rows = table.locator("tbody tr")
                if body_rows.count() > row["row_index"]:
                    target_row = body_rows.nth(row["row_index"])
                else:
                    target_row = body_rows.filter(
                        has_text=row["Notice_Demand_Order_Id"]
                    ).first
                target_row.get_by_text("View", exact=True).click(timeout=5000)
                opened_detail = True
                page.wait_for_load_state("networkidle")
                dismiss_popups(page)
                page.wait_for_timeout(1000)
                detail_banner, tabs_data, pdf_files = scrape_case_details(
                    page, row["Notice_Demand_Order_Id"]
                )
                detail.update(detail_banner)
                detail["PDF_Downloaded"] = "Yes" if pdf_files else "No"
                detail["PDF_Files"] = " | ".join(pdf_files)
            except Exception as error:
                print(f"    (!) Could not extract case details: {error}")
            finally:
                # Summary for this case
                if detail.get("PDF_Downloaded") == "Yes":
                    pdf_count = len(detail.get("PDF_Files", "").split(" | ")) if detail.get("PDF_Files") else 0
                    print(f"  ✓ Case complete: {pdf_count} PDF(s) downloaded, marked in CSV as PDF_Downloaded=Yes")
                enriched_rows.append({**row, **detail})
                if opened_detail:
                    return_to_notices_list(page)

        browser.close()

    with open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(enriched_rows)

    # Summary
    pdf_downloaded_count = sum(1 for row in enriched_rows if row.get("PDF_Downloaded") == "Yes")
    print(f"\n{'='*60}")
    print(f"Done. Wrote {len(enriched_rows)} enriched rows to {OUTPUT_CSV}")
    print(f"Cases with PDF downloads: {pdf_downloaded_count}/{len(enriched_rows)}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
