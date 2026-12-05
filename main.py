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

import base64
import csv
import json
import os
import re
import sys
import time
from datetime import datetime
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

load_dotenv()

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ACCOUNT_CONFIG_PATH = os.path.join(BASE_DIR, "config", "accounts.json")


def resolve_download_root():
    """Use the configured or existing account-data folder consistently."""
    configured_root = os.getenv("GST_DOWNLOADS_DIR")
    if configured_root:
        return os.path.abspath(
            configured_root
            if os.path.isabs(configured_root)
            else os.path.join(BASE_DIR, configured_root)
        )

    candidates = [
        os.path.join(BASE_DIR, "downloads"),
        os.path.join(BASE_DIR, "downloads_1"),
    ]
    for candidate in candidates:
        if not os.path.isdir(candidate):
            continue
        for account_folder in os.scandir(candidate):
            if not account_folder.is_dir():
                continue
            summary = os.path.join(
                account_folder.path,
                f"gst_notices_orders_{account_folder.name}.csv",
            )
            if os.path.isfile(summary):
                return candidate
    return next(
        (candidate for candidate in candidates if os.path.isdir(candidate)),
        candidates[0],
    )


PDF_ROOT = resolve_download_root()
OUTPUT_DIR = PDF_ROOT


def sanitize_account_name(value):
    """Convert usernames into safe folder names."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", str(value or "")).strip("._")
    return cleaned or "default_account"


def normalize_case_type_name(value):
    """Convert GST type strings into a safe folder name."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value or "")).strip("._")
    return cleaned or "Other_Type"


def load_account_config():
    """Return configured accounts from config/accounts.json when available."""
    if not os.path.exists(ACCOUNT_CONFIG_PATH):
        return []
    try:
        with open(ACCOUNT_CONFIG_PATH, "r", encoding="utf-8") as source:
            payload = json.load(source)
        accounts = payload.get("accounts", [])
        if isinstance(accounts, list):
            return accounts
    except Exception:
        pass
    return []


def resolve_accounts():
    """Resolve the active account list, falling back to the .env values."""
    config_accounts = load_account_config()
    if config_accounts:
        return config_accounts

    username = os.getenv("GST_USERNAME")
    password = os.getenv("GST_PASSWORD")
    if username and password:
        return [{"username": username, "password": password}]
    return []


def set_active_account(account):
    """Apply the selected account details to the runtime globals."""
    global USERNAME, PASSWORD, OUTPUT_CSV, DATE_OUTPUT_CSV
    if isinstance(account, str):
        matching = [acc for acc in ACCOUNTS if acc.get("username") == account]
        account = matching[0] if matching else {"username": account}
    account = account or {}
    USERNAME = str(account.get("username") or os.getenv("GST_USERNAME") or "")
    PASSWORD = str(account.get("password") or os.getenv("GST_PASSWORD") or "")
    safe_name = sanitize_account_name(USERNAME)
    output_root = os.path.join(PDF_ROOT, safe_name)
    OUTPUT_CSV = os.path.join(output_root, f"gst_notices_orders_{safe_name}.csv")
    DATE_OUTPUT_CSV = os.path.join(
        output_root, f"gst_notices_orders_dates_{safe_name}.csv"
    )


def account_download_root(*path_parts):
    """Return the account-scoped download path; e.g. downloads/SRS_Imp17/..."""
    account_name = sanitize_account_name(USERNAME or os.getenv("GST_USERNAME") or "default_account")
    root = os.path.join(PDF_ROOT, account_name)
    if not path_parts:
        return root
    return os.path.join(root, *path_parts)


def account_type_root(case_type="", *path_parts):
    """Return the account + GST type scoped download path; e.g. downloads/SRS_Imp17/Audit/..."""
    account_name = sanitize_account_name(USERNAME or os.getenv("GST_USERNAME") or "default_account")
    type_name = normalize_case_type_name(case_type)
    root = os.path.join(PDF_ROOT, account_name, type_name)
    if not path_parts:
        return root
    return os.path.join(root, *path_parts)


ACCOUNTS = resolve_accounts()
if ACCOUNTS:
    set_active_account(ACCOUNTS[0])
else:
    USERNAME = os.getenv("GST_USERNAME")
    PASSWORD = os.getenv("GST_PASSWORD")
    output_root = os.path.join(
        BASE_DIR,
        PDF_ROOT,
        sanitize_account_name(USERNAME or "default_account"),
    )
    OUTPUT_CSV = os.path.join(output_root, "gst_notices_orders.csv")
    DATE_OUTPUT_CSV = os.path.join(output_root, "gst_notices_orders_dates.csv")

LOGIN_URL = "https://services.gst.gov.in/services/login"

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
    "Needs_Manual_Review",
    "Docs_Not_Found_On_Portal",
    "Banner_Details",
    "Additional_Banner_Data",
    "Tab_CSV_Files",
    "Notice_Extraction_Time_Seconds",
    "Tab_Extraction_Times",
]

DATE_OUTPUT_COLUMNS = [
    "Notice_Demand_Order_Id",
    "Type",
    "Date_of_Issuance",
    "Due_Date",
    "Case_ID",
    "GSTIN",
    "Date_of_Application",
    "Tax_Periods",
    "Status",
    "Attachment_Filename_Timestamps",
    "NOTICES_Issue_Date",
    "NOTICES_Due_Date_to_Reply",
    "ORDERS_Order_Date",
    "REPLIES_Reply_Date_Ph",
    "NOTICES_Notice_Issue_Date",
    "NOTICES_Due_Date_To_Respond",
    "REPLIES_Reply_Date",
    "REPLIES_Original_Due_Date_To_Respond",
    "REPORT_Report_Issue_Date",
    "REPORT_Due_Date_for_Reply",
    "ACK_INTIMATION_Date",
    "ORDERS_Date_of_Order",
    "NOTICES_Due_Date_to_Reply_PH",
    "INTIMATIONS_Issue_Date",
    "INTIMATIONS_Due_Date_to_Reply",
]


def normalize_csv_field_name(name):
    """Create a stable CSV column name from a raw banner field label."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", str(name or "").strip())
    cleaned = cleaned.strip("_")
    return cleaned or "Column"


def flatten_additional_banner_data(row):
    """Expand the extra JSON banner payload into explicit CSV columns."""
    flattened = {}
    payload = row.get("Additional_Banner_Data", "") or ""
    if not payload:
        return flattened

    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return flattened

    if not isinstance(parsed, dict):
        return flattened

    for key, value in parsed.items():
        if key == "__rendered_text__":
            continue

        column_name = f"Additional_Banner_{normalize_csv_field_name(key)}"
        if isinstance(value, (dict, list)):
            flattened[column_name] = json.dumps(value, ensure_ascii=True)
        else:
            flattened[column_name] = "" if value is None else str(value)

    return flattened


def collect_extra_banner_columns(rows):
    """Collect all flattened banner keys from the current export rows."""
    ordered = []
    seen = set()
    for row in rows:
        for key in flatten_additional_banner_data(row):
            if key not in seen:
                seen.add(key)
                ordered.append(key)
    return ordered

# Account credentials are resolved dynamically via config/accounts.json or .env
if not USERNAME or not PASSWORD:
    pass


def safe_write_csv(path, fieldnames, rows, encoding="utf-8-sig"):
    """
    Safely write CSV rows with retry and fallback handling for Windows file locks
    (e.g., when the target CSV is currently open in Microsoft Excel).
    """
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    for attempt in range(3):
        try:
            with open(path, "w", newline="", encoding=encoding) as output:
                writer = csv.DictWriter(
                    output, fieldnames=fieldnames, extrasaction="ignore"
                )
                writer.writeheader()
                for row in rows:
                    writer.writerow({field: row.get(field, "") for field in fieldnames})
            return path
        except (PermissionError, OSError) as exc:
            if attempt < 2:
                time.sleep(0.5)
            else:
                dir_name = os.path.dirname(path) or "."
                base, ext = os.path.splitext(os.path.basename(path))
                fallback_path = os.path.join(dir_name, f"{base}_new{ext}")
                try:
                    with open(fallback_path, "w", newline="", encoding=encoding) as output:
                        writer = csv.DictWriter(
                            output, fieldnames=fieldnames, extrasaction="ignore"
                        )
                        writer.writeheader()
                        for row in rows:
                            writer.writerow({field: row.get(field, "") for field in fieldnames})
                    print(
                        f"  [!] Notice: '{os.path.basename(path)}' is locked by another program (e.g. Excel). "
                        f"Saved latest data to '{os.path.basename(fallback_path)}'."
                    )
                    return fallback_path
                except Exception as fallback_exc:
                    print(
                        f"  [!] Warning: Could not write '{os.path.basename(path)}' due to lock ({exc}) "
                        f"and fallback save failed ({fallback_exc})."
                    )
                    return path


def write_summary_csv(rows, path=OUTPUT_CSV):
    """Write the current summary checkpoint to CSV."""
    flattened_columns = collect_extra_banner_columns(rows)
    fieldnames = CSV_FIELDS + flattened_columns
    prepared_rows = []
    for row in rows:
        prepared = dict(row)
        for key, value in flatten_additional_banner_data(prepared).items():
            prepared[key] = value
        prepared_rows.append(prepared)

    return safe_write_csv(path, fieldnames, prepared_rows, encoding="utf-8")


# ---------------------------------------------------------------------------
# Login + popups
# ---------------------------------------------------------------------------

_ocr_engine = None


def get_ocr_engine():
    """Lazily initialize the ddddocr offline engine with digits-only configuration (GST Portal standard)."""
    global _ocr_engine
    if _ocr_engine is None:
        try:
            import ddddocr
            _ocr_engine = ddddocr.DdddOcr(show_ad=False)
            _ocr_engine.set_ranges("0123456789")
        except Exception as e:
            print(f"(!) Could not initialize ddddocr offline engine: {e}")
            return None
    return _ocr_engine


def clean_captcha_opencv(image_bytes: bytes) -> tuple[bytes, bytes]:
    """
    Apply OpenCV pre-processing to clean GST portal CAPTCHA:
    1. Inpaint red distortion wave using Navier-Stokes / Telea method.
    2. Convert to grayscale and apply CLAHE contrast enhancement to sharpen stroke edges.
    3. Generate clean Otsu thresholded image for secondary consensus verification.
    """
    try:
        import cv2
        import numpy as np
        nparr = np.frombuffer(image_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        if img is None:
            return image_bytes, image_bytes

        # 1. Inpaint red wave
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        mask1 = cv2.inRange(hsv, np.array([0, 70, 50]), np.array([10, 255, 255]))
        mask2 = cv2.inRange(hsv, np.array([170, 70, 50]), np.array([180, 255, 255]))
        red_mask = mask1 | mask2
        inpainted = cv2.inpaint(img, red_mask, 3, cv2.INPAINT_TELEA)

        # 2. Grayscale & CLAHE contrast sharpening
        gray = cv2.cvtColor(inpainted, cv2.COLOR_BGR2GRAY)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(4, 4))
        enhanced = clahe.apply(gray)

        # 3. Otsu binarization
        _, otsu = cv2.threshold(enhanced, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

        enh_bytes = cv2.imencode(".png", enhanced)[1].tobytes()
        otsu_bytes = cv2.imencode(".png", otsu)[1].tobytes()
        return enh_bytes, otsu_bytes
    except Exception:
        return image_bytes, image_bytes


def inpaint_red_wave(image_bytes: bytes) -> bytes:
    """Backward-compatible helper returning OpenCV enhanced CAPTCHA bytes."""
    enh_bytes, _ = clean_captcha_opencv(image_bytes)
    return enh_bytes


def predict_captcha(ocr_engine, image_bytes: bytes) -> tuple[str, str]:
    """
    Predict 6-digit numeric CAPTCHA using OpenCV enhanced preprocessing
    and multi-pipeline consensus agreement (GST Portal strictly uses 6 digits 0-9).
    Returns (digits, method). If confidence is insufficient or length != 6,
    the caller triggers Strategy 1 (Smart Refresh on portal).
    """
    # Pipeline 1: Raw portal image
    raw = ocr_engine.classification(image_bytes) or ""
    clean_raw = re.sub(r"[^0-9]", "", raw)

    # Pipeline 2 & 3: OpenCV Enhanced (CLAHE) & Otsu thresholding
    enh_bytes, otsu_bytes = clean_captcha_opencv(image_bytes)
    enh = ocr_engine.classification(enh_bytes) or ""
    clean_enh = re.sub(r"[^0-9]", "", enh)

    otsu = ocr_engine.classification(otsu_bytes) or ""
    clean_otsu = re.sub(r"[^0-9]", "", otsu)

    # Consensus: 2 or more pipelines agree on the exact 6-digit number
    candidates = [c for c in (clean_raw, clean_enh, clean_otsu) if len(c) == 6 and c.isdigit()]
    for c in set(candidates):
        if candidates.count(c) >= 2:
            return c, "opencv_consensus"

    # OpenCV CLAHE enhanced 6-digit result
    if len(clean_enh) == 6 and clean_enh.isdigit():
        return clean_enh, "opencv_enhanced"

    # Otsu thresholded 6-digit result
    if len(clean_otsu) == 6 and clean_otsu.isdigit():
        return clean_otsu, "opencv_otsu"

    # Raw 6-digit result
    if len(clean_raw) == 6 and clean_raw.isdigit():
        return clean_raw, "raw"

    best = clean_enh if len(clean_enh) >= len(clean_raw) else clean_raw
    return best, "incomplete"


def ensure_login_credentials_filled(page, username, password):
    """Refill username/password if the portal cleared them on rejection."""
    try:
        user_loc = page.locator("#username")
        if user_loc.is_visible() and not user_loc.input_value():
            user_loc.click()
            user_loc.fill(username)
        pass_loc = page.locator("#user_pass")
        if pass_loc.is_visible() and not pass_loc.input_value():
            pass_loc.click()
            pass_loc.fill(password)
    except Exception:
        pass


def reload_login_captcha(page) -> bool:
    """Click captcha reload button or refresh image element."""
    for sel in [
        "#reloadCaptcha",
        "a#reloadCaptcha",
        "a:has-text('Reload')",
        "a:has-text('Refresh')",
        "img[alt='reload']",
        "img[alt='Refresh']",
        "#imgCaptcha ~ a",
    ]:
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                loc.click(timeout=2500)
                return True
        except Exception:
            continue
    try:
        page.eval_on_selector(
            "#imgCaptcha",
            "el => el.src = el.src.split('?')[0] + '?_=' + Date.now()",
        )
        return True
    except Exception:
        return False


def fill_and_submit_login_captcha(page, digits: str):
    """
    Type CAPTCHA using press_sequentially so AngularJS keydown triggers setPristine(),
    clear any Angular error states, and submit the login form.
    """
    captcha_loc = page.locator("#captcha")
    captcha_loc.click()
    page.keyboard.press("Control+A")
    page.keyboard.press("Backspace")
    captcha_loc.press_sequentially(digits, delay=35)
    page.wait_for_timeout(300)

    # Angular safety reset: ensure form is marked pristine and valid
    page.evaluate("""() => {
        const form = document.querySelector('form[name="loginform"]');
        if (form && window.angular) {
            const scope = window.angular.element(form).scope();
            if (scope && scope.loginform) {
                if (scope.loginform.captcha) {
                    scope.loginform.captcha.$setValidity('invalid_captcha', true);
                    scope.loginform.captcha.$setPristine();
                }
                scope.loginform.$setPristine();
                scope.$apply();
            }
        }
    }""")

    page.locator("button:has-text('LOGIN'), input[type='submit']").first.click(timeout=8000)


def read_login_error(page) -> str | None:
    """Check if an error banner is visible."""
    for sel in [
        ".alert-danger",
        ".error-msg",
        ".error",
        "text=Enter valid letters shown",
        "text=Invalid Captcha",
    ]:
        try:
            loc = page.locator(sel).first
            if loc.is_visible():
                text = loc.inner_text().strip()
                return text or sel
        except Exception:
            continue
    return None


def is_request_rejected(page) -> bool:
    """Check if the GST portal WAF / F5 BIG-IP has rejected the request."""
    try:
        title = (page.title() or "").lower()
        if "rejected" in title or "request rejected" in title:
            return True
        content = (page.content() or "").lower()
        if "the requested url was rejected" in content or "your support id is" in content:
            return True
    except Exception:
        pass
    return False


def open_login_page(page, max_retries: int = 3, wait_seconds: int = 5) -> bool:
    """
    Open the GST portal login page with automatic WAF 'Request Rejected' recovery.
    Tries direct login URL first. If rejected by WAF, enters via the public home
    page (https://www.gst.gov.in), clears cookies on later tries, and waits.
    """
    for attempt in range(1, max_retries + 1):
        try:
            if attempt == 1:
                # Direct navigation to login page
                page.goto(LOGIN_URL, timeout=25000, wait_until="domcontentloaded")
                page.wait_for_timeout(1000)
            else:
                # WAF recovery: wait, clear cookies, route through public home page
                print(f"  [WAF Recovery] Retrying login page (attempt {attempt}/{max_retries}). Clearing cookies and waiting {wait_seconds}s...")
                try:
                    page.context.clear_cookies()
                except Exception:
                    pass
                page.wait_for_timeout(wait_seconds * 1000)

                print(f"  Navigating via GST Portal homepage (attempt {attempt}/{max_retries})...")
                page.goto("https://www.gst.gov.in", timeout=25000, wait_until="domcontentloaded")
                page.wait_for_timeout(1000)

                # Dismiss announcement popup if present
                for popup_close_sel in ["#lbnrPopup .close", ".lbnr-popup .close", ".lbnr-popup button", "button[aria-label='Close']"]:
                    try:
                        btn = page.locator(popup_close_sel).first
                        if btn.is_visible(timeout=1000):
                            btn.click()
                            page.wait_for_timeout(500)
                            break
                    except Exception:
                        pass

                page.goto(LOGIN_URL, timeout=25000, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)

            if is_request_rejected(page):
                print(f"  [WAF Rejected] Login URL was rejected by portal firewall on attempt {attempt}.")
                continue

            page.wait_for_selector("#username", timeout=8000)
            print("  [OK] GST Portal login page loaded successfully.")
            return True

        except Exception as err:
            print(f"  [!] open_login_page attempt {attempt} error: {err}")
            page.wait_for_timeout(1500)

    try:
        page.goto(LOGIN_URL, timeout=20000)
        page.wait_for_timeout(1000)
        return not is_request_rejected(page)
    except Exception:
        return False


def capture_captcha_image_b64(page) -> str | None:
    """Capture base64-encoded PNG data URI of #imgCaptcha element."""
    try:
        page.wait_for_function(
            """() => {
                const el = document.querySelector('#imgCaptcha');
                return el && el.complete && el.naturalWidth > 20 && el.naturalHeight > 20;
            }""",
            timeout=8000,
        )
        raw_bytes = page.locator("#imgCaptcha").screenshot()
        if raw_bytes:
            return "data:image/png;base64," + base64.b64encode(raw_bytes).decode("ascii")
    except Exception as err:
        print(f"  [!] Failed to screenshot #imgCaptcha: {err}")
    return None


def handle_web_modal_login(
    page,
    target_user: str,
    target_pass: str,
    timeout_seconds: int = 180,
    progress_callback=None,
) -> bool:
    """
    Coordinate Web-Modal CAPTCHA entry: captures CAPTCHA image, notifies dashboard,
    and processes user submissions/reloads directly from the Web UI.
    """
    try:
        import gst_portal_worker
    except ImportError:
        return False

    print("\n>>> WEB-MODAL CAPTCHA: Requesting verification in Dashboard...")
    img_b64 = capture_captcha_image_b64(page)
    if not img_b64:
        reload_login_captcha(page)
        page.wait_for_timeout(600)
        img_b64 = capture_captcha_image_b64(page)

    if not img_b64:
        print("  [!] Could not capture CAPTCHA image for Web-Modal.")
        return False

    active_job_id = getattr(progress_callback, "job_id", "") or ""
    session = gst_portal_worker.register_captcha_session(
        active_job_id,
        img_b64,
        timeout_seconds=timeout_seconds,
    )

    emit_progress(
        progress_callback,
        phase="waiting_for_captcha",
        status="waiting_for_captcha",
        message="Manual CAPTCHA entry required. Please enter 6 digits in Dashboard modal.",
    )

    deadline = time.time() + timeout_seconds
    login_success = False

    try:
        while time.time() < deadline:
            # Check if login was completed in desktop browser window directly
            try:
                if "/services/login" not in (page.url or "").lower():
                    if page.locator("text=Dashboard").count() > 0 or page.locator("text=User Services").count() > 0:
                        login_success = True
                        break
            except Exception:
                pass

            action = gst_portal_worker.get_pending_captcha_action(timeout=0.8)
            if not action:
                continue

            if action.action_type == "reload":
                print("  [CAPTCHA Web-Modal] Reload requested from Dashboard...")
                reload_login_captcha(page)
                page.wait_for_timeout(600)
                new_b64 = capture_captcha_image_b64(page) or ""
                gst_portal_worker.update_captcha_session_image(new_b64)
                emit_progress(
                    progress_callback,
                    phase="waiting_for_captcha",
                    status="waiting_for_captcha",
                    message="CAPTCHA reloaded. Please enter the new code.",
                )
                action.complete({"status": "ok", "captcha_image": new_b64})

            elif action.action_type == "solve":
                digits = str(action.payload or "").strip()
                print(f"  [CAPTCHA Web-Modal] User entered digits: '{digits}'")
                ensure_login_credentials_filled(page, target_user, target_pass)
                fill_and_submit_login_captcha(page, digits)

                try:
                    page.wait_for_url(lambda u: "/services/login" not in u.lower(), timeout=10000)
                    page.wait_for_selector("text=Dashboard", timeout=8000)
                    login_success = True
                    print("  [OK] Web-Modal CAPTCHA login successful!")
                    action.complete({"success": True, "message": "Login successful!"})
                    break
                except PWTimeout:
                    err_msg = read_login_error(page) or "Invalid CAPTCHA code. Please try again."
                    print(f"  [-] Login rejected: {err_msg}")
                    ensure_login_credentials_filled(page, target_user, target_pass)
                    reload_login_captcha(page)
                    page.wait_for_timeout(600)
                    new_b64 = capture_captcha_image_b64(page) or ""
                    gst_portal_worker.update_captcha_session_image(new_b64, error=err_msg)
                    emit_progress(
                        progress_callback,
                        phase="waiting_for_captcha",
                        status="waiting_for_captcha",
                        message=f"Incorrect CAPTCHA ({err_msg}). New challenge loaded.",
                    )
                    action.complete({
                        "success": False,
                        "error": err_msg,
                        "captcha_image": new_b64,
                    })
    finally:
        gst_portal_worker.clear_captcha_session(active_job_id)

    return login_success


def wait_for_manual_login(page, timeout_seconds=180, progress_callback=None):
    """
    Automated CAPTCHA solver and login sequence using ddddocr with fallback to manual entry.
    Up to 3 submission attempts (with up to 25 OCR scans/reloads).
    """
    target_user = USERNAME or ""
    target_pass = PASSWORD or ""

    if is_request_rejected(page):
        open_login_page(page)

    try:
        page.fill("#username", target_user, timeout=5000)
        page.fill("#user_pass", target_pass, timeout=5000)
    except PWTimeout:
        print("(!) Could not auto-fill username/password - field selectors may need updating.")

    ocr = get_ocr_engine()
    login_success = False

    if ocr and target_user and target_pass:
        print("\n>>> Attempting automated CAPTCHA login with ddddocr...")
        if progress_callback:
            emit_progress(
                progress_callback,
                phase="waiting_login",
                message="Solving CAPTCHA automatically...",
            )

        submission_attempt = 0
        scan_count = 0
        max_submit_attempts = 5

        while submission_attempt < max_submit_attempts and scan_count < 30:
            scan_count += 1

            try:
                page.wait_for_function(
                    """() => {
                        const el = document.querySelector('#imgCaptcha');
                        return el && el.complete && el.naturalWidth > 20 && el.naturalHeight > 20;
                    }""",
                    timeout=8000,
                )
            except PWTimeout:
                reload_login_captcha(page)
                page.wait_for_timeout(600)
                continue

            try:
                captcha_bytes = page.locator("#imgCaptcha").screenshot()
            except Exception:
                reload_login_captcha(page)
                page.wait_for_timeout(600)
                continue

            digits, method = predict_captcha(ocr, captcha_bytes)
            is_valid_6digit = len(digits) == 6 and digits.isdigit()

            if not is_valid_6digit:
                # Strategy 1 (Smart Refresh): CAPTCHA is noisy or fewer than 6 digits;
                # click refresh button on portal to get a clean 6-digit CAPTCHA
                reload_login_captcha(page)
                page.wait_for_timeout(700)
                continue

            submission_attempt += 1
            ensure_login_credentials_filled(page, target_user, target_pass)

            print(f"[CAPTCHA] Attempt {submission_attempt}/{max_submit_attempts}: typing '{digits}' (via {method}, scan #{scan_count})...")
            fill_and_submit_login_captcha(page, digits)

            try:
                page.wait_for_url(lambda u: "/services/login" not in u.lower(), timeout=12000)
                page.wait_for_selector("text=Dashboard", timeout=10000)
                login_success = True
                print(f"[OK] Automated login successful on attempt {submission_attempt} (scan #{scan_count})!")
                break
            except PWTimeout:
                err_msg = read_login_error(page)
                if err_msg:
                    print(f"  [-] Login rejected: {err_msg}")
                ensure_login_credentials_filled(page, target_user, target_pass)

            if submission_attempt < max_submit_attempts:
                reload_login_captcha(page)
                page.wait_for_timeout(1000)
                ensure_login_credentials_filled(page, target_user, target_pass)

    if not login_success:
        ensure_login_credentials_filled(page, target_user, target_pass)
        try:
            page.locator("#captcha").click()
            page.keyboard.press("Control+A")
            page.keyboard.press("Backspace")
        except Exception:
            pass

        # Strategy: Web-Modal CAPTCHA for Dashboard background jobs
        if progress_callback:
            try:
                login_success = handle_web_modal_login(
                    page,
                    target_user=target_user,
                    target_pass=target_pass,
                    timeout_seconds=timeout_seconds,
                    progress_callback=progress_callback,
                )
            except Exception as err:
                print(f"  [!] Web-Modal CAPTCHA error: {err}")

        # Desktop browser window manual typing fallback
        if not login_success:
            print("\n>>> MANUAL FALLBACK: Password is entered. Please type ONLY the CAPTCHA")
            print(">>> and click LOGIN in the browser window now.")
            print(f">>> Waiting up to {timeout_seconds}s for login to complete...\n")
            if progress_callback:
                emit_progress(
                    progress_callback,
                    phase="waiting_login",
                    message="Please complete CAPTCHA in browser window.",
                )

            try:
                page.wait_for_selector("text=Dashboard", timeout=timeout_seconds * 1000)
                login_success = True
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

        # The GST Aadhaar prompt uses a custom dialog and may keep the label
        # in an attribute instead of the button text.
        try:
            aadhaar_modal = page.locator(
                "#adhrtableV, adhr-table [role='dialog']"
            ).filter(has_text=re.compile(r"Aadhaar|E-KYC|Authenticate", re.IGNORECASE)).last
            if aadhaar_modal.count() > 0 and aadhaar_modal.is_visible(timeout=300):
                controls = aadhaar_modal.locator(
                    "[ng-click*='rmdLtr'], [data-ng-click*='rmdLtr'], "
                    "button, a, input[type='button'], input[type='submit']"
                )
                for index in range(controls.count()):
                    control = controls.nth(index)
                    try:
                        label = " ".join(filter(None, (
                            control.inner_text().strip(),
                            control.get_attribute("title"),
                            control.get_attribute("value"),
                            control.get_attribute("aria-label"),
                        )))
                        handler = control.get_attribute("ng-click") or ""
                        if re.search(
                            r"REMIND\s*ME\s*LATER|rmdLtr",
                            f"{label} {handler}",
                            re.IGNORECASE,
                        ):
                            control.click(timeout=1500, force=True)
                            clicked_this_round = True
                            page.wait_for_timeout(pause_ms)
                            break
                    except Exception:
                        continue
        except Exception:
            pass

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
    """Reveal and click a visible portal anchor by its text."""
    dismiss_popups(page, max_attempts=2)
    links = page.locator("a").filter(
        has_text=re.compile(rf"^\s*{re.escape(label)}\s*$", re.IGNORECASE)
    )

    def visible_link():
        for index in range(links.count()):
            candidate = links.nth(index)
            try:
                if candidate.is_visible():
                    return candidate
            except Exception:
                continue
        return None

    link = visible_link()
    if link is None:
        # User Services is commonly rendered inside a collapsed Services
        # dropdown. Hover the visible parent menu before retrying the child.
        if label.casefold() != "services":
            services_links = page.locator("a").filter(
                has_text=re.compile(r"^\s*Services\s*$", re.IGNORECASE)
            )
            for index in range(services_links.count()):
                try:
                    services_link = services_links.nth(index)
                    if services_link.is_visible():
                        services_link.locator("xpath=ancestor::li[1]").hover(
                            timeout=timeout_ms
                        )
                        page.wait_for_timeout(500)
                        link = visible_link()
                        if link is not None:
                            break
                except Exception:
                    continue

        # Some portal versions need the matching item's parent hovered too.
        for index in range(links.count()):
            if link is not None:
                break
            try:
                links.nth(index).locator("xpath=ancestor::li[1]").hover(
                    timeout=timeout_ms
                )
                page.wait_for_timeout(300)
                link = visible_link()
                if link is not None:
                    break
            except Exception:
                continue

    if link is None:
        raise TimeoutError(f"Visible portal link not found: {label}")
    link.scroll_into_view_if_needed(timeout=timeout_ms)
    # GST uses Angular scheduled navigation; waiting inside click can time out
    # after the click already succeeded. The caller performs the page wait.
    link.click(timeout=timeout_ms, no_wait_after=True)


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
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    _click_portal_link(page, USER_SERVICES_LABEL)
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    try:
        _click_portal_link(page, NOTICES_MENU_LABEL)
    except Exception:
        try:
            _click_portal_link(page, "View Additional Notices and Orders")
        except Exception:
            _click_portal_link(page, "View Additional Notices/Orders")
    try:
        page.wait_for_load_state("networkidle", timeout=5000)
    except Exception:
        pass
    dismiss_popups(page)
    page.wait_for_selector("text=List of Notices & Orders", timeout=15000)


def set_page_size_max(page, required=False):
    """Select and verify the largest page-size option exposed by the portal."""
    for attempt in range(2):
        if has_visible_no_records(page):
            return True
        try:
            dismiss_popups(page, max_attempts=2)
            page.locator(".dimmer-holder").wait_for(state="hidden", timeout=1500)
        except Exception:
            pass

        try:
            size_buttons = page.locator('button[ng-click="params.count(count)"]')
            available_sizes = []
            for index in range(size_buttons.count()):
                button = size_buttons.nth(index)
                text = button.inner_text().strip()
                if text.isdigit() and button.is_visible():
                    available_sizes.append((int(text), button))
            if not available_sizes:
                raise RuntimeError("Portal page-size buttons were not found")

            page_size, size_button = max(available_sizes, key=lambda item: item[0])
            if not size_button.evaluate(
                "element => element.classList.contains('active')"
            ):
                size_button.click(timeout=3000)
                page.wait_for_timeout(500)
            if size_button.evaluate(
                "element => element.classList.contains('active')"
            ):
                return True

            table = find_main_table(page)
            summary = page.locator("body").inner_text()
            range_match = re.search(
                r"Showing\s+(\d+)\s+to\s+(\d+)\s+of\s+(\d+)",
                summary,
                re.IGNORECASE,
            )
            if has_visible_no_records(page):
                return True
            if range_match:
                start, end, total = map(int, range_match.groups())
                if start == 1 and (end == page_size or end == total):
                    return True
            if table.count() > 0 and table.locator("tbody tr").count() == page_size:
                return True
            return False
        except Exception:
            if attempt == 0:
                page.wait_for_timeout(300)

    message = "Could not verify the portal's largest page size."
    if required:
        raise TimeoutError(message)
    print(f"(!) {message} Continuing with current page size.")
    return False


def get_active_page_size(page, default=100):
    """Return the active page size limit (e.g. 10, 25, 50, 100)."""
    try:
        active_btn = page.locator(
            "button[ng-click*='count'].active, .ng-table-counts button.active"
        ).first
        if active_btn.count() > 0:
            txt = active_btn.inner_text().strip()
            if txt.isdigit():
                return int(txt)
    except Exception:
        pass
    return default


# ---------------------------------------------------------------------------
# Table helpers
# ---------------------------------------------------------------------------

def get_column_header_cells(table):
    """Return cells from the real header row, not a merged caption row."""
    header_rows = table.locator("thead tr")
    if header_rows.count() == 0:
        return table.locator("thead th")

    best_row = header_rows.nth(0)
    best_count = 0
    for row_index in range(header_rows.count()):
        row = header_rows.nth(row_index)
        cell_count = row.locator("th, td").count()
        if cell_count > best_count:
            best_row = row
            best_count = cell_count
    return best_row.locator("th, td")


def get_header_index_map(table, expected_headers):
    """Map header names to column indices in the real header row."""
    header_cells = get_column_header_cells(table)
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


def notice_identity(row):
    """Return the portal record identity; IDs can repeat across types."""
    return (
        row.get("Notice_Demand_Order_Id", "").strip(),
        row.get("Type", "").strip(),
    )


def notice_identity_text(row):
    """Format the ID/type identity for logs and manual-review output."""
    notice_id, notice_type = notice_identity(row)
    return f"{notice_id} | {notice_type}" if notice_type else notice_id


def is_case_closed_status(status_str: str) -> tuple[bool, str, str]:
    """
    Determines if a GST case status indicates a terminal/closed matter where further
    statutory action (reply, appeal, pre-deposit) is concluded or not required.
    Returns: (is_closed: bool, closure_type: str, closure_title: str)
      closure_type: 'dropped' | 'rejected' | 'withdrawn' | 'disposed' | 'dismissed' | ''
      closure_title: Human-readable display title (e.g. 'Proceedings Dropped')
    """
    s = (status_str or "").strip().lower()
    if not s:
        return False, "", ""
    if "drop" in s:
        return True, "dropped", "Proceedings Dropped"
    if "reject" in s:
        return True, "rejected", "Application Rejected"
    if "withdrawn" in s or "withdraw" in s:
        return True, "withdrawn", "Demand Withdrawn"
    if "dispos" in s:
        return True, "disposed", "Proceedings Disposed"
    if "dismiss" in s:
        return True, "dismissed", "Dismissed"
    return False, "", ""


def select_unseen_notice_rows(
    rows,
    known_notice_ids,
    known_notice_identities=None,
    missing_notice_identities=(),
    sync_mode="smart",
    known_status_by_identity=None,
    closed_identities=(),
):
    """
    Filter portal rows based on sync mode and case lifecycle:
    - New cases (unknown ID/type) are always kept.
    - Cases with missing local folders/files are always kept for re-extraction.
    - Terminal / closed cases (e.g. proceedings dropped, rejected, withdrawn)
      are PERMANENTLY SKIPPED in both smart and deep_sync modes.
    - In 'smart' mode: active cases with matching local status are skipped to save time;
      active cases whose status changed on the portal list are kept for update.
    - In 'deep_sync' mode: all active (non-terminal) cases are kept so new tabs
      (REPLIES, ORDERS) and PDFs are audited and downloaded.
    """
    known_ids = {str(notice_id).strip() for notice_id in known_notice_ids}
    known_identities = (
        {
            (str(notice_id).strip(), str(notice_type).strip())
            for notice_id, notice_type in known_notice_identities
        }
        if known_notice_identities is not None
        else None
    )
    missing_identities = {
        (str(notice_id).strip(), str(notice_type).strip())
        for notice_id, notice_type in missing_notice_identities
    }
    closed_set = {
        (str(notice_id).strip(), str(notice_type).strip())
        for notice_id, notice_type in (closed_identities or ())
    }
    status_map = {
        (str(k[0]).strip(), str(k[1]).strip()): str(v or "").strip()
        for k, v in (known_status_by_identity or {}).items()
    }

    selected = []
    for row in rows:
        notice_id = row.get("Notice_Demand_Order_Id", "").strip()
        if not notice_id:
            continue
        identity = notice_identity(row)

        is_new_id = notice_id not in known_ids
        is_new_identity = (
            known_identities is not None and identity not in known_identities
        )
        is_missing_folder = identity in missing_identities

        # Always re-extract cases whose local artifact directory is missing on disk
        if is_missing_folder:
            selected.append(row)
            continue

        # Check if case is terminal/closed
        local_status = status_map.get(identity, "")
        portal_status = str(row.get("Status", "")).strip()
        is_closed = (
            identity in closed_set
            or is_case_closed_status(local_status)[0]
            or is_case_closed_status(portal_status)[0]
        )

        # Terminal cases are permanently skipped in both smart and deep sync
        if is_closed:
            continue

        # New cases are always extracted
        if is_new_id or is_new_identity:
            selected.append(row)
            continue

        # At this stage, the case is an existing, active (open) case:
        if sync_mode == "deep_sync":
            # Deep sync checks all active non-terminal cases for new tabs & PDFs
            selected.append(row)
        else:
            # Smart mode: keep only if portal list displays a status that changed
            if (
                portal_status
                and local_status
                and portal_status.casefold() != local_status.casefold()
            ):
                selected.append(row)

    return selected


def select_target_notice_rows(rows, target_identity):
    """Select a notice ID, optionally narrowed to one case type."""
    target = tuple(str(value or "").strip() for value in target_identity)
    return [
        row for row in rows
        if notice_identity(row)[0] == target[0]
        and (not target[1] or notice_identity(row)[1] == target[1])
    ]


def merge_extracted_notice_rows(existing_rows, new_rows):
    """Merge new source rows into existing summary rows without duplicates."""
    merged_rows = [dict(row) for row in existing_rows]
    row_indexes = {}
    identity_indexes = {}
    for index, row in enumerate(merged_rows):
        identity_indexes.setdefault(notice_identity(row), index)

    for row in new_rows:
        identity = notice_identity(row)
        output_index = identity_indexes.get(identity)
        if output_index is None:
            output_index = len(merged_rows)
            identity_indexes[identity] = output_index
            merged_rows.append(dict(row))
        else:
            merged_rows[output_index].update(row)
        row_indexes[id(row)] = output_index

    return merged_rows, row_indexes


def find_main_row(page, row):
    """Resolve a collected record by its ID/type and visible row signature."""
    table = find_main_table(page)
    body_rows = table.locator("tbody tr")
    notice_id = row.get("Notice_Demand_Order_Id", "").strip()
    notice_type = row.get("Type", "").strip()
    id_candidates = body_rows.filter(
        has_text=re.compile(re.escape(notice_id), re.IGNORECASE)
    )
    candidates = id_candidates.filter(
        has_text=re.compile(re.escape(notice_type), re.IGNORECASE)
    ) if notice_type else id_candidates
    if candidates.count() == 0:
        fallback = body_rows.nth(row["row_index"])
        fallback_text = fallback.inner_text().lower()
        if notice_id.lower() in fallback_text and (
            not notice_type or notice_type.lower() in fallback_text
        ):
            return fallback
        raise RuntimeError(
            f"Could not resolve row for {notice_id} | {notice_type}"
        )

    signature = [
        row.get("Type", ""),
        row.get("Description", ""),
        row.get("Date_of_Issuance", ""),
    ]
    for candidate_index in range(candidates.count()):
        candidate = candidates.nth(candidate_index)
        try:
            text = candidate.inner_text().lower()
            if all(value and value.lower() in text for value in signature):
                return candidate
        except Exception:
            continue
    return candidates.first


def scrape_current_page_rows(page, page_number):
    """Scrape all rows from current page."""
    table = find_main_table(page)
    if table.count() == 0:
        if has_visible_no_records(page):
            return []
        raise RuntimeError("Notices list table was not found")
    index_map = get_header_index_map(table, MAIN_TABLE_HEADERS)
    if "Notice/Demand Order Id" not in index_map:
        if has_visible_no_records(page):
            return []
        raise RuntimeError("Notices list is missing the notice ID column")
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
            "Status": cells.nth(index_map["Status"]).inner_text().strip()
            if "Status" in index_map else "",
            "page_number": page_number,
            "row_index": i,
        }
        if not row["Notice_Demand_Order_Id"]:
            if re.search(r"No Records Found", cells.all_inner_texts()[0] if cells.count() else "", re.IGNORECASE):
                continue
            raise RuntimeError(
                f"Notice ID missing from row {i + 1} on page {page_number}"
            )
        rows.append(row)
    return rows


def collect_all_main_rows(
    page,
    progress_callback=None,
    *,
    page_size_verified=True,
):
    """Collect and validate rows from every pagination page."""
    all_rows = []
    page_number = 1
    seen_page_signatures = set()
    while True:
        page.wait_for_timeout(500)
        rows = scrape_current_page_rows(page, page_number)
        if not rows and not has_visible_no_records(page):
            raise RuntimeError(
                f"Portal list page {page_number} has no readable rows or empty-state message"
            )
        signature = tuple(
            (
                row.get("Notice_Demand_Order_Id", ""),
                row.get("Type", ""),
                row.get("Description", ""),
            )
            for row in rows
        )
        if signature in seen_page_signatures:
            raise RuntimeError(
                f"Pagination did not advance at page {page_number}; "
                "the portal list may be incomplete"
            )
        seen_page_signatures.add(signature)
        print(f"  Page {page_number}: {len(rows)} rows")
        all_rows.extend(rows)
        emit_progress(
            progress_callback,
            phase="scanning",
            pages_read=page_number,
            notices_seen=len(all_rows),
            message=f"Read portal list page {page_number}",
        )

        next_btn = page.get_by_text("»", exact=True).last
        active_page_size = get_active_page_size(page, default=100)
        if next_btn.count() == 0 or not next_btn.is_visible():
            body_text = page.locator("body").inner_text()
            total_match = re.search(
                r"Showing\s+\d+\s+to\s+\d+\s+of\s+(\d+)",
                body_text,
                re.IGNORECASE,
            )
            if total_match and int(total_match.group(1)) > len(all_rows):
                raise RuntimeError(
                    "Portal pagination controls are missing before all listed "
                    "notices were collected"
                )
            if not page_size_verified and not total_match:
                raise RuntimeError(
                    "Page size could not be verified and portal pagination "
                    "controls or a total count are missing"
                )
            if len(rows) >= active_page_size and not total_match:
                page_buttons = page.locator(".pagination li, ul.ng-table-pagination li")
                has_next_page_number = any(
                    btn.inner_text().strip().isdigit() and int(btn.inner_text().strip()) > page_number
                    for btn in [page_buttons.nth(k) for k in range(page_buttons.count())]
                ) if page_buttons.count() > 0 else False
                if has_next_page_number:
                    raise RuntimeError(
                        "A full page was read but pagination controls could not be advanced; "
                        "the portal list may be incomplete"
                    )
            break

        try:
            disabled = next_btn.evaluate(
                """element => element.classList.contains('disabled') ||
                element.closest('li')?.classList.contains('disabled')"""
            )
        except Exception:
            disabled = False
        if disabled:
            body_text = page.locator("body").inner_text()
            total_match = re.search(
                r"Showing\s+\d+\s+to\s+\d+\s+of\s+(\d+)",
                body_text,
                re.IGNORECASE,
            )
            if total_match and int(total_match.group(1)) > len(all_rows):
                raise RuntimeError(
                    "Portal pagination ended before all listed notices were collected"
                )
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


def emit_progress(progress_callback, **values):
    """Send optional worker progress without letting UI failures stop scraping."""
    if progress_callback is None:
        return
    try:
        progress_callback(values)
    except Exception as error:
        print(f"(!) Could not update dashboard progress: {str(error)[:100]}")


def return_to_notices_list(page, list_url=None):
    """Return to the main Notices list. Handles session expiration."""
    try:
        context = getattr(page, "context", None)
        if context:
            open_pages = [p for p in context.pages if not p.is_closed()]
            main_candidates = [
                p for p in open_pages
                if "services.gst.gov.in" in p.url and "download" not in p.url.lower()
            ]
            target_page = main_candidates[0] if main_candidates else (open_pages[0] if open_pages else page)
            for p in open_pages:
                if p != target_page:
                    try:
                        p.close()
                    except Exception:
                        pass
            page = target_page
            if not page.is_closed():
                page.bring_to_front()
    except Exception:
        pass

    dismiss_popups(page)
    
    # Check for session expired message
    if page.get_by_text("Access Denied", exact=False).count() > 0 or \
       page.get_by_text("session is expired", exact=False).count() > 0 or \
       page.get_by_text("permission to access", exact=False).count() > 0:
        print("  ⚠ Session expired, logging back in...")
        open_login_page(page)
        page.wait_for_timeout(1000)
        wait_for_manual_login(page)
        dismiss_popups(page)
    
    try:
        page.go_back(wait_until="commit", timeout=10000)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
        except PWTimeout:
            # Angular can keep background requests open after the list is
            # already usable. The table selector below is the real signal.
            pass
        dismiss_popups(page)
        page.wait_for_selector(
            "table:has-text('Notice/Demand Order Id') tbody", timeout=8000
        )
        return page
    except Exception:
        pass

    if list_url:
        try:
            page.goto(list_url, wait_until="domcontentloaded", timeout=30000)
            dismiss_popups(page)
            page.wait_for_selector(
                "table:has-text('Notice/Demand Order Id') tbody",
                timeout=15000,
            )
            return page
        except Exception:
            pass

    try:
        notice_links = page.locator("a").filter(
            has_text=re.compile(
                r"^\s*View\s+(?:Additional\s+)?Notices\s*(?:and|/)\s*Orders\s*$",
                re.IGNORECASE,
            )
        )
        notice_href = ""
        for link_index in range(notice_links.count()):
            notice_href = notice_links.nth(link_index).get_attribute("href") or ""
            if notice_href and notice_href not in ("#", "javascript:void(0)"):
                break
        if notice_href:
            from urllib.parse import urljoin
            page.goto(urljoin(page.url, notice_href), wait_until="domcontentloaded", timeout=30000)
        else:
            try:
                _click_portal_link(page, NOTICES_MENU_LABEL, timeout_ms=5000)
            except Exception:
                try:
                    _click_portal_link(page, "View Additional Notices and Orders", timeout_ms=5000)
                except Exception:
                    _click_portal_link(page, "View Additional Notices/Orders", timeout_ms=5000)
        dismiss_popups(page)
        page.wait_for_selector(
            "table:has-text('Notice/Demand Order Id') tbody", timeout=10000
        )
        return page
    except Exception:
        pass

    try:
        go_to_notices_and_orders(page)
        page.wait_for_selector(
            "table:has-text('Notice/Demand Order Id') tbody", timeout=15000
        )
        return page
    except Exception as error:
        print(f"  ⚠ Failed to return to list: {str(error)[:80]}")
        raise RuntimeError(
            "Could not recover the Notices and Orders list"
        ) from error


def go_to_page_number(
    page, target_page_number, expected_row_index=None, list_url=None
):
    """Navigate to a specific page number."""
    if find_main_table(page).count() == 0:
        page = return_to_notices_list(page, list_url)

    page.wait_for_selector("table:has-text('Notice/Demand Order Id') tbody", timeout=10000)
    if expected_row_index is not None:
        table = find_main_table(page)
        if table.locator("tbody tr").count() <= expected_row_index:
            set_page_size_max(page, required=False)
            if table.locator("tbody tr").count() <= expected_row_index:
                raise RuntimeError(
                    "Could not resolve the collected row after pagination changed"
                )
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
    """Extract every key/value pair rendered in the case banner."""
    values = {
        "Case_ID": "",
        "GSTIN": "",
        "Date_of_Application": "",
        "Tax_Periods": "",
        "Status": "",
        "Banner_Details": "{}",
        "Additional_Banner_Data": "{}",
    }
    details = {}
    yellowbar = page.locator("yellowbar[detail]").first
    case_info = page.locator("gst-case-info").filter(
        has_text=re.compile(r".+")
    ).first
    banner_root = yellowbar if yellowbar.count() > 0 else case_info
    try:
        banner_root.wait_for(state="visible", timeout=5000)
    except PWTimeout:
        pass
    if yellowbar.count() > 0:
        raw_detail = yellowbar.get_attribute("detail", timeout=3000)
        if raw_detail:
            try:
                parsed = json.loads(raw_detail)
                if isinstance(parsed, dict):
                    details = parsed
            except json.JSONDecodeError:
                pass

    panel = (
        yellowbar
        if yellowbar.count() > 0
        else case_info.locator(".panel-body.ribbon").first
    )
    if panel.count() == 0:
        panel = page.locator("yellowbar, .panel-body").filter(
            has_text=re.compile(r".+")
        ).last
    if panel.count() == 0 and not details:
        try:
            raw_content = page.content()
            match = re.search(r"setConstant\('arnData',\s*'([^']+)'", raw_content)
            if match:
                raw_json = match.group(1).replace(r'\"', '"')
                arn_data = json.loads(raw_json)
                if isinstance(arn_data, dict):
                    details = {
                        "Case_ID": str(arn_data.get("caseId") or ""),
                        "ARN": str(arn_data.get("arn") or ""),
                        "GSTIN": str(arn_data.get("entityNum") or ""),
                        "Date_of_Application": str(arn_data.get("caseCreationDate") or ""),
                        "Status": str(arn_data.get("statusDesc") or arn_data.get("status") or ""),
                    }
                    values["Case_ID"] = details["Case_ID"]
                    values["GSTIN"] = details["GSTIN"]
                    values["Date_of_Application"] = details["Date_of_Application"]
                    values["Status"] = details["Status"]
                    values["Banner_Details"] = json.dumps(details, ensure_ascii=False)
                    values["Additional_Banner_Data"] = json.dumps(arn_data, ensure_ascii=False)
                    return values
        except Exception:
            pass
        return values

    if not details and panel.count() > 0:
        blocks = panel.evaluate(
            """element => Array.from(element.children).map(child =>
            child.innerText.split(/\\n+/).map(value => value.trim())
            .filter(Boolean))"""
        )
        block_pairs = {
            lines[0]: lines[1]
            for lines in blocks
            if len(lines) == 2
        }
        if len(block_pairs) >= 2:
            details = block_pairs

    if not details and panel.count() > 0:
        structured_rows = panel.evaluate(
            """element => Array.from(element.querySelectorAll('*'))
            .filter(node => node.children.length === 0 && node.innerText.trim())
            .map(node => ({
                text: node.innerText.trim(),
                bold: getComputedStyle(node).fontWeight === 'bold'
                    || Number.parseInt(getComputedStyle(node).fontWeight, 10) >= 600
            }))"""
        )
        bold_values = list(dict.fromkeys(
            row["text"] for row in structured_rows if row["bold"]
        ))
        label_values = list(dict.fromkeys(
            row["text"] for row in structured_rows if not row["bold"]
        ))
        if bold_values and len(bold_values) == len(label_values):
            details = dict(zip(label_values, bold_values))
        else:
            lines = [
                line.strip()
                for line in panel.inner_text().splitlines()
                if line.strip()
            ]
            # Some portal versions render all labels before all values.
            # Pair the two halves only when that structure is unambiguous.
            midpoint = len(lines) // 2
            if midpoint and len(lines) % 2 == 0:
                details = dict(zip(lines[:midpoint], lines[midpoint:]))
            else:
                details = {
                    lines[index]: lines[index + 1]
                    for index in range(0, len(lines) - 1, 2)
                }

    if panel.count() > 0:
        raw_lines = [
            line.strip()
            for line in panel.inner_text().splitlines()
            if line.strip()
        ]
        if raw_lines:
            details["__rendered_text__"] = raw_lines

            # Older audit pages render all banner labels separately from their
            # values. Recover the stable fields directly from the rendered
            # values instead of pairing labels by position.
            gstin_match = next(
                (
                    line for line in raw_lines
                    if re.fullmatch(
                        r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9]Z[A-Z0-9]",
                        line,
                        re.IGNORECASE,
                    )
                ),
                "",
            )
            case_id_match = next(
                (
                    line for line in raw_lines
                    if re.fullmatch(
                        r"(?:AD|AA|ZA|ZD)\d+[A-Z0-9]*",
                        line,
                        re.IGNORECASE,
                    )
                ),
                "",
            )
            date_matches = [
                line for line in raw_lines
                if re.fullmatch(r"\d{2}/\d{2}/\d{4}", line)
            ]
            if gstin_match:
                details["GSTIN/UIN"] = gstin_match
            if case_id_match:
                details["Case ID"] = case_id_match
            if date_matches:
                details["Case Creation Date"] = date_matches[0]
            status_match = next(
                (
                    line for line in raw_lines
                    if re.search(
                        r"\b(?:issued|order|pending|closed|disposed|audit)\b",
                        line,
                        re.IGNORECASE,
                    )
                    and line.casefold() not in {
                        "status",
                        "audit type",
                    }
                ),
                "",
            )
            if status_match:
                details["Status"] = status_match

    def normalized(text):
        return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()

    def find_value(*fragments):
        for key, value in details.items():
            if any(fragment in normalized(key) for fragment in fragments):
                return str(value or "")
        return ""

    def valid_case_id(value):
        return bool(re.fullmatch(
            r"(?:AD|AA|ZA|ZD)\d+[A-Z0-9]*",
            str(value or "").strip(),
            re.IGNORECASE,
        ))

    case_id = find_value("case id")
    if not valid_case_id(case_id):
        case_id = ""

    extra_banner_details = {
        key: value
        for key, value in details.items()
        if key not in ("__rendered_text__",)
    }
    values.update({
        "Case_ID": case_id,
        "GSTIN": find_value("gstin", "uin", "temporary id"),
        "Date_of_Application": find_value("application", "creation date"),
        "Tax_Periods": find_value("tax period"),
        "Status": find_value("status"),
        "Banner_Details": json.dumps(details, ensure_ascii=True),
        "Additional_Banner_Data": json.dumps(extra_banner_details, ensure_ascii=True),
    })
    return values


def notice_folder_name(notice_id, notice_type=""):
    """Build a filesystem-safe folder name from the notice ID and type."""
    safe_notice_id = re.sub(
        r"[^A-Za-z0-9_.-]+", "_", str(notice_id or "")
    ).strip("._")
    safe_notice_type = re.sub(
        r"[^A-Za-z0-9_.-]+", "_", str(notice_type or "")
    ).strip("._")
    if safe_notice_type:
        return f"{safe_notice_id}__{safe_notice_type}"
    return safe_notice_id or "unknown_notice"


def attachment_filename_timestamps(value):
    """Return readable timestamps encoded in attachment filenames."""
    timestamps = []
    for match in re.finditer(r"20\d{6}(?:\d{6})?", str(value or "")):
        encoded = match.group(0)
        try:
            date = datetime.strptime(encoded[:8], "%Y%m%d")
            if len(encoded) == 14:
                date = date.replace(
                    hour=int(encoded[8:10]),
                    minute=int(encoded[10:12]),
                    second=int(encoded[12:14]),
                )
        except ValueError:
            continue
        display = date.strftime("%d/%m/%Y")
        if len(encoded) == 14:
            display += date.strftime(" %H:%M:%S")
        if display not in timestamps:
            timestamps.append(display)
    return timestamps


def write_date_details_csv(rows, path=DATE_OUTPUT_CSV):
    """Write source rows with date fields collected from downloaded tab CSVs."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fieldnames = list(DATE_OUTPUT_COLUMNS)
    prepared_rows = []

    for row in rows:
        prepared = {
            field: row.get(field, "")
            for field in fieldnames
        }
        for key, value in flatten_additional_banner_data(row).items():
            if key in fieldnames:
                prepared[key] = value

        date_details = {}
        notice_folder = notice_folder_name(
            row.get("Notice_Demand_Order_Id", ""),
            row.get("Type", ""),
        )
        tab_data_folder = account_type_root(
            row.get("Type", ""),
            notice_folder,
            "tab_data",
        )
        if os.path.isdir(tab_data_folder):
            for filename in sorted(os.listdir(tab_data_folder)):
                if not filename.lower().endswith(".csv"):
                    continue
                tab_name = os.path.splitext(filename)[0]
                csv_path = os.path.join(tab_data_folder, filename)
                with open(csv_path, newline="", encoding="utf-8-sig") as source:
                    reader = csv.DictReader(source)
                    for tab_row in reader:
                        for header, value in tab_row.items():
                            text = str(value or "").strip()
                            if not text:
                                continue
                            header_text = str(header or "")
                            if "date" in header_text.lower():
                                output_header = (
                                    f"{normalize_csv_field_name(tab_name)}_"
                                    f"{normalize_csv_field_name(header_text)}"
                                )
                                if output_header in fieldnames:
                                    values = date_details.setdefault(output_header, [])
                                    if text not in values:
                                        values.append(text)
                            if any(
                                marker in header_text.lower()
                                for marker in ("attachment", "document", "file")
                            ):
                                timestamps = date_details.setdefault(
                                    "Attachment_Filename_Timestamps", []
                                )
                                for timestamp in attachment_filename_timestamps(text):
                                    if timestamp not in timestamps:
                                        timestamps.append(timestamp)

        for header, values in date_details.items():
            prepared[header] = " | ".join(values)
        prepared_rows.append(prepared)

    return safe_write_csv(path, fieldnames, prepared_rows, encoding="utf-8-sig")


def sanitize_csv_header(header, index):
    """Create a stable, non-empty CSV header while preserving its label."""
    header = re.sub(r"\s+", " ", header or "").strip()
    return header or f"Column_{index + 1}"


def extract_table_data(table):
    """Return the rendered table's own headers and rows dynamically."""
    header_cells = get_column_header_cells(table)
    headers = [
        sanitize_csv_header(header_cells.nth(index).inner_text(), index)
        for index in range(header_cells.count())
    ]
    body_rows = table.locator("> tbody > tr")
    if body_rows.count() == 0:
        body_rows = table.locator("tbody tr")
    if body_rows.count() == 0:
        body_rows = table.locator("tr")
        column_count = max(
            (body_rows.nth(index).locator("td").count()
             for index in range(body_rows.count())),
            default=0,
        )
        headers = [f"Column_{index + 1}" for index in range(column_count)]

    unique_headers = []
    used_headers = set()
    for header in headers:
        candidate = header
        suffix = 2
        while candidate in used_headers:
            candidate = f"{header}_{suffix}"
            suffix += 1
        unique_headers.append(candidate)
        used_headers.add(candidate)

    rows = []
    for row_index in range(body_rows.count()):
        cells = body_rows.nth(row_index).locator("td")
        rows.append({
            unique_headers[column_index]: (
                cells.nth(column_index).inner_text().strip()
                if column_index < cells.count() else ""
            )
            for column_index in range(len(unique_headers))
        })
    return unique_headers, rows


def save_tab_csv(reference_number, tab_name, headers, rows, case_type=""):
    """Save one populated tab table and return its relative path."""
    folder = account_type_root(
        case_type,
        re.sub(r"[^A-Za-z0-9_.-]", "_", reference_number),
        "tab_data",
    )
    os.makedirs(folder, exist_ok=True)
    filename = re.sub(r"[^A-Za-z0-9_.-]", "_", tab_name).strip("._") or "TAB"
    path = os.path.join(folder, f"{filename}.csv")
    saved_path = safe_write_csv(path, headers, rows, encoding="utf-8-sig")
    return os.path.relpath(saved_path)


def combine_tab_tables(tab_name, table_results):
    """Combine tables into one row set while retaining each source table name."""
    combined_headers = []
    for headers, _ in table_results:
        for header in headers:
            if header not in combined_headers:
                combined_headers.append(header)

    source_header = "Table_Name"
    suffix = 2
    while source_header in combined_headers:
        source_header = f"Table_Name_{suffix}"
        suffix += 1

    combined_rows = []
    for table_index, (_, rows) in enumerate(table_results, start=1):
        table_label = f"{tab_name}_{table_index}"
        for row in rows:
            combined_row = {source_header: table_label}
            combined_row.update(row)
            combined_rows.append(combined_row)

    return [source_header] + combined_headers, combined_rows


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
    
    # Do not invent tabs when the portal has not rendered its case folder.
    return []


def wait_for_portal_settled(page, timeout_ms=3000):
    """Wait for portal AJAX loaders, dimmers, or spinners to disappear."""
    for selector in (".dimmer-holder", ".loading-spinner", ".spinner", ".loader", "#loading-bar"):
        try:
            spinner = page.locator(selector)
            if spinner.count() > 0 and spinner.first.is_visible():
                spinner.first.wait_for(state="hidden", timeout=timeout_ms)
        except Exception:
            pass


def has_visible_no_records(page, tab_name=None):
    """Return true only when the selected tab's content says it is empty."""
    if tab_name and tab_name.strip().upper() == "REPLIES":
        scope = page.locator("gst-reply-folder")
        if scope.count() == 0:
            return False
        messages = scope.get_by_text("No Records Found", exact=False)
    else:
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


def wait_for_case_folder(page, notice_id, timeout_ms=30000):
    """Wait for tabs and reload once when a case view renders too slowly."""
    tabs = case_folder_tabs(page)
    try:
        tabs.first.wait_for(state="visible", timeout=timeout_ms)
        return tabs
    except PWTimeout:
        print("  (!) Case tabs still loading; reloading case view once...")
        try:
            page.reload(wait_until="domcontentloaded", timeout=30000)
            tabs.first.wait_for(state="visible", timeout=timeout_ms)
            return tabs
        except Exception:
            debug_dir = "debug_screenshots"
            os.makedirs(debug_dir, exist_ok=True)
            screenshot_path = os.path.join(debug_dir, f"{notice_id}_no_tabs.png")
            html_path = os.path.join(debug_dir, f"{notice_id}_no_tabs.html")
            try:
                page.screenshot(path=screenshot_path, full_page=True)
                with open(html_path, "w", encoding="utf-8") as f:
                    f.write(page.content())
                print(
                    f"  (!) Saved diagnostic screenshot/HTML for {notice_id} "
                    f"to {debug_dir}/"
                )
            except Exception as error:
                print(f"  (!) Could not save diagnostics for {notice_id}: {error}")
            return tabs


def wait_for_case_detail_page(page, timeout_ms=10000):
    """Confirm that the View click opened a case-detail page."""
    case_detail_selectors = (
        "yellowbar, gst-case-info, gst-case-management, "
        "div.list-group > a[ng-click*='listClick'], "
        "[ng-controller='refundmainctrl'], [ng-controller='refundsAppCtrl']"
    )
    try:
        page.wait_for_selector(
            case_detail_selectors,
            timeout=timeout_ms,
        )
        if page.locator("yellowbar, gst-case-info, gst-case-management").filter(
            has_text=re.compile(r"Case ID|GSTIN|Status", re.IGNORECASE)
        ).count() > 0:
            return True
        if page.locator(
            "div.list-group > a[ng-click*='listClick'], [ng-controller='refundmainctrl'], [ng-controller='refundsAppCtrl']"
        ).count() > 0:
            return True
        return False
    except PWTimeout:
        return False


def open_case_detail(page, target_row, notice_label, context):
    """Try each row View control until the case detail component appears."""
    all_view_links = target_row.locator("a[role='button'], a").filter(
        has_text=re.compile(r"^\s*View\s*$", re.IGNORECASE)
    )
    if all_view_links.count() == 0:
        raise RuntimeError(f"No View control found for {notice_label}")

    ranked_links = []
    for link_index in range(all_view_links.count()):
        link = all_view_links.nth(link_index)
        try:
            href = (link.get_attribute("href") or "").lower()
            ng_click = (link.get_attribute("ng-click") or "").lower()
            onclick = (link.get_attribute("onclick") or "").lower()
            container_text = link.locator("xpath=ancestor::td[1]").inner_text().lower()
            metadata = f"{href} {ng_click} {onclick} {container_text}"
            is_document_view = (
                ".pdf" in href
                or "download" in metadata
                or "attachment" in metadata
                or "document" in metadata
            )
            score = 0
            if link.get_attribute("role") == "button":
                score += 100
            if any(marker in ng_click + onclick for marker in (
                "viewnotice", "vieworder", "viewcase", "case", "notice", "clickview",
            )):
                score += 50
            if is_document_view:
                score -= 200
            ranked_links.append((score, link_index))
        except Exception:
            ranked_links.append((0, link_index))
    ranked_links.sort(reverse=True)

    for _, view_index in ranked_links:
        try:
            view_link = all_view_links.nth(view_index)
            view_link.scroll_into_view_if_needed(timeout=3000)
            before_pages = set(context.pages)
            before_url = page.url
            href = view_link.get_attribute("href") or ""
            try:
                view_link.click(timeout=5000)
            except Exception:
                try:
                    view_link.click(timeout=5000, force=True)
                except Exception:
                    pass
            dismiss_popups(page)
            if wait_for_case_detail_page(page, timeout_ms=15000):
                page.wait_for_timeout(2000)
                return page
            new_pages = [item for item in context.pages if item not in before_pages]
            for candidate_page in new_pages:
                if wait_for_case_detail_page(candidate_page, timeout_ms=5000):
                    candidate_page.bring_to_front()
                    candidate_page.wait_for_timeout(2000)
                    return candidate_page

            # Some portal rows render a usable route but their Angular click
            # handler occasionally does nothing. Follow that route directly.
            if href and href not in ("#", "javascript:void(0)"):
                if href.startswith("/"):
                    from urllib.parse import urljoin
                    href = urljoin(before_url, href)
                if href.startswith("http") and href != before_url:
                    page.goto(href, wait_until="domcontentloaded", timeout=30000)
                    if wait_for_case_detail_page(page, timeout_ms=15000):
                        return page
        except Exception:
            continue

    debug_dir = "debug_screenshots"
    os.makedirs(debug_dir, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]", "_", notice_label)
    try:
        page.screenshot(
            path=os.path.join(debug_dir, f"{safe_id}_view_failed.png"),
            full_page=True,
        )
        with open(os.path.join(debug_dir, f"{safe_id}_view_failed.html"), "w", encoding="utf-8") as output:
            output.write(page.content())
    except Exception:
        pass
    raise RuntimeError(
        f"View control did not open case detail for {notice_label}"
    )


def reopen_notice_detail(page, row, notice_label, context, list_url=None):
    """Return to the notice list and reopen the same notice row."""
    if page.is_closed():
        open_pages = [candidate for candidate in context.pages if not candidate.is_closed()]
        if open_pages:
            page = open_pages[-1]
        else:
            page = context.new_page()
            open_login_page(page)
            wait_for_manual_login(page)
            go_to_notices_and_orders(page)
    else:
        page = return_to_notices_list(page, list_url)

    page.wait_for_selector(
        "table:has-text('Notice/Demand Order Id') tbody", timeout=10000
    )
    go_to_page_number(
        page,
        row["page_number"],
        expected_row_index=row["row_index"],
        list_url=list_url,
    )
    target_row = find_main_row(page, row)
    return open_case_detail(page, target_row, notice_label, context)


def document_identity(label, href):
    """Return a stable filename identity when the portal exposes one."""
    for value in (label, href):
        match = re.search(r"([^/?#\\]+\.pdf)(?:[?#].*)?$", value, re.IGNORECASE)
        if match:
            return match.group(1).lower()
    return ""


def unique_download_path(folder, filename, allow_reuse=True):
    """Reuse an existing valid PDF when rerunning the same case; otherwise append numeric suffixes."""
    safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", filename).strip("._") or "document.pdf"
    if not safe_name.lower().endswith(".pdf"):
        safe_name = f"{safe_name}.pdf"
    path = os.path.join(folder, safe_name)
    if allow_reuse and os.path.exists(path) and is_valid_pdf_file(path):
        return path
    stem, extension = os.path.splitext(safe_name)
    counter = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{stem}_{counter}{extension}")
        counter += 1
    return path


def is_valid_pdf_file(path):
    """Return true only when a downloaded file contains a PDF payload."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            return False
        with open(path, "rb") as source:
            return source.read(5) == b"%PDF-"
    except OSError:
        return False


DOWNLOAD_CONTROL_SELECTOR = (
    "a, button, [role='button'], [download-doc-secure], "
    "[ng-click]:not(table):not(tbody):not(tr):not(td), "
    "[data-ng-click]:not(table):not(tbody):not(tr):not(td), "
    "[onclick]:not(table):not(tbody):not(tr):not(td), "
    "[title*='download' i], [title*='view' i], [title*='document' i], [title*='pdf' i], "
    "[aria-label*='download' i], [aria-label*='view' i], [aria-label*='pdf' i], "
    ".cursor:not(table):not(tbody):not(tr):not(td), [class*='download']"
)


def score_table_for_extraction(row_count, control_count, attachment_index=None, header_count=0):
    """Score any visible table so both PDF rows and plain summary tables are kept."""
    score = 0
    if attachment_index is not None:
        score += 100000
    if header_count > 0:
        score += 250
    if row_count > 0:
        score += row_count * 100
    score += control_count * 25
    if attachment_index is None and row_count > 0 and header_count > 0:
        score += 500
    return score


def find_data_tables(page):
    """Return all visible case tables ranked from most relevant to least."""
    tables = page.locator("gst-case-management table")
    if tables.count() == 0:
        tables = page.locator("table")

    candidates = []
    for table_index in range(tables.count()):
        candidate_table = tables.nth(table_index)
        if not candidate_table.is_visible():
            continue
        headers = get_column_header_cells(candidate_table)
        attachment_index = None
        for header_index in range(headers.count()):
            header = re.sub(
                r"\s+", " ", headers.nth(header_index).inner_text()
            ).strip().lower()
            if header in (
                "attachment",
                "attachments",
                "document",
                "documents",
                "view document",
                "view documents",
                "supporting document",
                "supporting documents",
                "supporting doc",
            ):
                attachment_index = header_index
                break
        row_count = candidate_table.locator("tbody tr").count()
        control_count = candidate_table.locator(DOWNLOAD_CONTROL_SELECTOR).count()
        score = score_table_for_extraction(
            row_count=row_count,
            control_count=control_count,
            attachment_index=attachment_index,
            header_count=headers.count(),
        )
        if score <= 0 and row_count == 0 and headers.count() == 0:
            continue
        candidates.append(
            {
                "table": candidate_table,
                "attachment_index": attachment_index,
                "score": score,
                "row_count": row_count,
            }
        )

    candidates.sort(key=lambda item: item["score"], reverse=True)
    return candidates


def find_document_table(page):
    """Find the visible tab table containing document controls or data."""
    best_table = None
    best_attachment_index = None
    best_score = -1
    for candidate in find_data_tables(page):
        score = candidate["score"]
        if score > best_score:
            best_table = candidate["table"]
            best_attachment_index = candidate["attachment_index"]
            best_score = score
    return best_table, best_attachment_index


CURRENT_SCRAPING_NOTICE_ID = ""
CURRENT_SCRAPING_TAB = ""
SESSION_NEWLY_DOWNLOADED_PDFS = []


def record_newly_downloaded_pdf(path: str, context_label: str = ""):
    """Record a fresh PDF downloaded during the current crawl session."""
    try:
        abs_p = os.path.abspath(path)
        if not any(item.get("path") == abs_p for item in SESSION_NEWLY_DOWNLOADED_PDFS):
            filename = os.path.basename(path)
            parent_folder = os.path.basename(os.path.dirname(abs_p))
            SESSION_NEWLY_DOWNLOADED_PDFS.append({
                "path": abs_p,
                "filename": filename,
                "section": CURRENT_SCRAPING_TAB or parent_folder,
                "notice_id": CURRENT_SCRAPING_NOTICE_ID or parent_folder,
            })
    except Exception:
        pass


def click_and_capture(page, candidate, context, folder, base_filename):
    """Click a GST document control and save either a download or PDF viewer."""
    os.makedirs(folder, exist_ok=True)
    before_pages = set(context.pages)
    captured_responses = []

    def save_response_pdf(response):
        """Save a captured attachment response when browser download fails."""
        if not response.ok:
            return None
        try:
            response_body = response.body()
        except Exception:
            return None
        if "REQUESTED DOCUMENT NOT FOUND" in response_body.decode(
            "utf-8", errors="ignore"
        ).upper():
            return "NOT_FOUND_ON_PORTAL"
        if not response_body.startswith(b"%PDF-"):
            return None
        filename = re.sub(r"[^A-Za-z0-9_.-]", "_", base_filename)
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"
        path = unique_download_path(folder, filename)
        with open(path, "wb") as output:
            output.write(response_body)
        if not is_valid_pdf_file(path):
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        print(f"      Stored: {path}")
        record_newly_downloaded_pdf(path)
        return path

    href = candidate.get_attribute("href") or ""
    ng_href = candidate.get_attribute("ng-href") or ""
    if not href and not ng_href:
        try:
            closest_a = candidate.locator("xpath=ancestor-or-self::a[1]")
            if closest_a.count() > 0:
                href = closest_a.get_attribute("href") or ""
                ng_href = closest_a.get_attribute("ng-href") or ""
        except Exception:
            pass
    ng_click = (candidate.get_attribute("ng-click") or "").lower()
    onclick = (candidate.get_attribute("onclick") or "").lower()
    meta_url = f"{href} {ng_href} {ng_click} {onclick}".lower()
    if (
        "docid=undefined" in meta_url
        or "doc_id=undefined" in meta_url
        or "download(undefined)" in meta_url
        or "downloaddoc(undefined)" in meta_url
    ):
        print(f"      ⊘ Document ID is undefined on portal: {base_filename}")
        return "NOT_FOUND_ON_PORTAL"

    if href and href not in ("#", "javascript:void(0)"):
        from urllib.parse import urljoin
        direct_url = urljoin(page.url, href)
        if direct_url.startswith("http") and (
            ".pdf" in direct_url.lower() or "download" in direct_url.lower()
        ):
            try:
                direct_response = context.request.get(direct_url, timeout=15000)
                direct_body = direct_response.body()
                direct_type = direct_response.headers.get("content-type", "").lower()
                if direct_response.ok and (
                    "pdf" in direct_type or direct_body.startswith(b"%PDF")
                ):
                    filename = re.sub(r"[^A-Za-z0-9_.-]", "_", base_filename)
                    if not filename.lower().endswith(".pdf"):
                        filename += ".pdf"
                    path = unique_download_path(folder, filename)
                    with open(path, "wb") as output:
                        output.write(direct_body)
                    if not is_valid_pdf_file(path):
                        try:
                            os.remove(path)
                        except OSError:
                            pass
                        return None
                    print(f"      Stored: {path}")
                    record_newly_downloaded_pdf(path)
                    return [path]
            except Exception:
                pass

    def capture_response(response):
        captured_responses.append(response)
        headers = response.headers
        content_type = headers.get("content-type", "").lower()
        disposition = headers.get("content-disposition", "").lower()
        if not (
            "pdf" in content_type
            or "octet-stream" in content_type
            or "/download" in response.url.lower()
            or "attachment" in disposition
            or ".pdf" in disposition
            or "documentcenter" in response.url.lower()
            or "dc_url" in response.url.lower()
        ):
            return

    ng_click_attr = " ".join(filter(None, (
        candidate.get_attribute("ng-click"),
        candidate.get_attribute("data-ng-click"),
    ))).lower()
    is_popup_trigger = "getgstr3a" in ng_click_attr or candidate.get_attribute("target") == "_blank"

    captured_downloads = []

    def on_download(dl):
        if dl not in captured_downloads:
            captured_downloads.append(dl)

    page.on("response", capture_response)
    page.on("download", on_download)
    context.on("download", on_download)
    popup_to_close = None
    try:
        if is_popup_trigger:
            with page.expect_popup(timeout=15000) as popup_info:
                try:
                    candidate.scroll_into_view_if_needed(timeout=2000)
                except Exception:
                    pass
                candidate.click(timeout=5000)
            popup_to_close = popup_info.value
            popup_to_close.on("download", on_download)
            with popup_to_close.expect_download(timeout=15000) as download_info:
                pass
            if download_info.value not in captured_downloads:
                captured_downloads.append(download_info.value)
        else:
            try:
                candidate.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
            try:
                candidate.click(timeout=3000)
            except Exception:
                try:
                    candidate.evaluate("el => el.click()")
                except Exception:
                    candidate.click(timeout=3000, force=True)

            start_wait = time.time()
            while not captured_downloads and (time.time() - start_wait < 12.0):
                page.wait_for_timeout(200)

            if captured_downloads:
                last_count = len(captured_downloads)
                quiet_start = time.time()
                first_dl_time = time.time()
                while (time.time() - quiet_start < 2.5) and (time.time() - first_dl_time < 8.0):
                    page.wait_for_timeout(200)
                    if len(captured_downloads) > last_count:
                        last_count = len(captured_downloads)
                        quiet_start = time.time()

        if not captured_downloads:
            raise PWTimeout("No download captured within timeout")

        generic_names = ("document.pdf", "download.pdf", "attachment.pdf", "file.pdf", "download")
        saved_paths = []
        for idx, download in enumerate(captured_downloads):
            sug_name = download.suggested_filename
            if base_filename and (not sug_name or sug_name.lower() in generic_names):
                if idx == 0:
                    filename = base_filename
                else:
                    base_stem, ext = os.path.splitext(base_filename)
                    ext = ext or ".pdf"
                    filename = f"{base_stem}_{idx + 1}{ext}"
            else:
                filename = sug_name or base_filename

            safe_name = re.sub(r"[^A-Za-z0-9_.-]", "_", filename).strip("._") or f"document_{idx + 1}.pdf"
            if not safe_name.lower().endswith(".pdf"):
                safe_name = f"{safe_name}.pdf"

            target_path = os.path.join(folder, safe_name)
            temp_name = f"_dl_{int(time.time() * 1000)}_{idx}.tmp"
            temp_path = os.path.join(folder, temp_name)
            try:
                download.save_as(temp_path)
            except Exception as dl_err:
                print(f"      (!) Download save error: {dl_err}")
                continue

            if not is_valid_pdf_file(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
                continue

            # If a file already exists at target_path, check if identical
            if os.path.isfile(target_path) and is_valid_pdf_file(target_path):
                if os.path.getsize(target_path) == os.path.getsize(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
                    print(f"      Stored (verified existing): {target_path}")
                    if target_path not in saved_paths:
                        saved_paths.append(target_path)
                    continue

            if os.path.exists(target_path):
                target_path = unique_download_path(folder, safe_name, allow_reuse=False)

            if os.path.exists(target_path):
                try:
                    os.remove(target_path)
                except OSError:
                    pass

            os.replace(temp_path, target_path)
            print(f"      Stored: {target_path}")
            record_newly_downloaded_pdf(target_path)
            if target_path not in saved_paths:
                saved_paths.append(target_path)

        if popup_to_close is not None:
            try:
                popup_to_close.close()
            except Exception:
                pass

        return saved_paths if saved_paths else None
    except PWTimeout:
        for response in reversed(captured_responses):
            saved_path = save_response_pdf(response)
            if saved_path is not None:
                if saved_path == "NOT_FOUND_ON_PORTAL":
                    return "NOT_FOUND_ON_PORTAL"
                return [saved_path]
        new_pages = [item for item in context.pages if item not in before_pages]
        for p in new_pages:
            p_url = (p.url or "").lower()
            if "docid=undefined" in p_url or "doc_id=undefined" in p_url:
                try:
                    p.close()
                except Exception:
                    pass
                return "NOT_FOUND_ON_PORTAL"
        viewer = new_pages[-1] if new_pages else page
        try:
            viewer.wait_for_load_state("domcontentloaded", timeout=10000)
        except Exception:
            pass
        viewer_url = viewer.url
        if not viewer_url or not viewer_url.startswith(("http://", "https://")):
            return None
        try:
            page_text = viewer.locator("body").inner_text(timeout=3000)
        except Exception:
            page_text = ""
        if "REQUESTED DOCUMENT NOT FOUND" in page_text.upper():
            if viewer is not page:
                viewer.close()
            return "NOT_FOUND_ON_PORTAL"
        try:
            response = context.request.get(viewer_url, timeout=15000)
            response_body = response.body()
        except Exception:
            if viewer is not page:
                viewer.close()
            return None
        if not response.ok or (
            "pdf" not in response.headers.get("content-type", "").lower()
            and not response_body.startswith(b"%PDF")
        ):
            if viewer is not page:
                viewer.close()
            return None
        filename = re.sub(r"[^A-Za-z0-9_.-]", "_", base_filename)
        path = os.path.join(folder, filename)
        if not path.lower().endswith(".pdf"):
            path += ".pdf"
        path = unique_download_path(folder, os.path.basename(path))
        with open(path, "wb") as output:
            output.write(response_body)
        if viewer is not page:
            viewer.close()
        if not is_valid_pdf_file(path):
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        print(f"      Stored: {path}")
        return [path]
    except Exception:
        for response in reversed(captured_responses):
            saved_path = save_response_pdf(response)
            if saved_path is not None:
                if saved_path == "NOT_FOUND_ON_PORTAL":
                    return "NOT_FOUND_ON_PORTAL"
                return [saved_path]
        return None
    finally:
        try:
            page.remove_listener("download", on_download)
        except Exception:
            pass
        try:
            context.remove_listener("download", on_download)
        except Exception:
            pass
        try:
            page.remove_listener("response", capture_response)
        except Exception:
            pass
        for p in context.pages:
            if p != page and not p.is_closed():
                try:
                    p.close()
                except Exception:
                    pass
        try:
            page.bring_to_front()
        except Exception:
            pass


def download_tab_pdfs(page, reference_number, tab_name, context, case_type=""):
    """
    Download all PDFs from the current tab across all visible tables and sections.
    Creates: downloads/[ACCOUNT]/[TYPE]/[Reference_Number]/[TAB_NAME]/
    Prevents duplicate downloads and handles multi-table tabs.
    """
    saved = []
    seen = set()
    document_seen = set()
    total_pdf_count = 0
    not_found_count = 0

    folder = account_type_root(
        case_type,
        re.sub(r"[^A-Za-z0-9_.-]", "_", reference_number),
        tab_name,
    )
    os.makedirs(folder, exist_ok=True)

    def is_ignored_element(el, label=""):
        norm = re.sub(r"\s+", " ", label).strip().lower()
        ignore_words = (
            "financial year wise",
            "financial year-wise",
            "year wise details",
            "details of form",
            "no records found",
        )
        if any(w in norm for w in ignore_words):
            return True
        if norm in (
            "na", "n/a", "none", "-",
            "document", "documents",
            "attachment", "attachments",
            "view document", "view documents",
        ):
            return True
        try:
            is_bad = el.evaluate("""el => {
                const href = (el.getAttribute('href') || '').toLowerCase();
                const ngClick = (el.getAttribute('ng-click') || '').toLowerCase();
                const onclick = (el.getAttribute('onclick') || '').toLowerCase();
                const meta = `${href} ${ngClick} ${onclick}`;
                if (meta.includes('docid=undefined') || meta.includes('doc_id=undefined')) return true;
                if (meta.includes('download(undefined)') || meta.includes('downloaddoc(undefined)')) return true;
                if (window.angular) {
                    try {
                        const sc = window.angular.element(el).scope();
                        if (sc && sc.doc && sc.doc.docId === undefined && !sc.doc.documentId && !sc.doc.id) return true;
                    } catch(e) {}
                }
                return false;
            }""")
            if is_bad:
                return True
        except Exception:
            pass
        return False

    def resolve_candidate_label(el):
        try:
            lbl = el.inner_text().strip()
        except Exception:
            lbl = ""
        if not lbl:
            lbl = (el.get_attribute("title") or "").strip()
        if not lbl:
            lbl = (el.get_attribute("aria-label") or "").strip()
        if not lbl:
            try:
                td_txt = el.evaluate("""el => {
                    const td = el.closest('td');
                    return td ? td.innerText.trim() : '';
                }""").strip()
                if td_txt and not any(w in td_txt.lower() for w in ("na", "n/a", "none", "-")):
                    lbl = td_txt
            except Exception:
                pass
        return lbl

    def compute_unique_key(el, label, tbl_idx, row_idx, cand_idx=0):
        norm = re.sub(r"\s+", " ", label).strip().lower()
        generic_words = {"download", "view", "click here", "document", "attachment", "file", "na", "n/a"}
        if norm and norm not in generic_words:
            return f"label|{norm}"

        href = (el.get_attribute("href") or "").strip()
        doc_id = document_identity(label, href)
        if doc_id:
            return f"doc|{doc_id}"

        if href and href not in ("#", "javascript:void(0)", "javascript:;", ""):
            return f"href|{href.lower()}"

        hashkey = (el.get_attribute("hashkey") or "").strip()
        ekey = (el.get_attribute("ekey") or "").strip()
        if hashkey or ekey:
            return f"key|{tbl_idx}|{row_idx}|{cand_idx}|{hashkey}|{ekey}"

        ng_click = (el.get_attribute("ng-click") or "").strip()
        if ng_click:
            return f"ng|{tbl_idx}|{row_idx}|{cand_idx}|{ng_click}|{norm}"

        onclick = (el.get_attribute("onclick") or "").strip()
        if onclick:
            return f"onclick|{tbl_idx}|{row_idx}|{cand_idx}|{onclick}|{norm}"

        return f"generic|{tbl_idx}|{row_idx}|{cand_idx}|{norm}"

    tab_tables = find_data_tables(page)
    tables_to_process = [
        t for t in tab_tables
        if t["table"].locator(DOWNLOAD_CONTROL_SELECTOR).count() > 0
    ]
    if not tables_to_process and tab_tables:
        best_table, best_attachment_index = find_document_table(page)
        if best_table is not None:
            tables_to_process = [{"table": best_table, "attachment_index": best_attachment_index}]

    if not tables_to_process:
        return saved, not_found_count

    for tbl_idx in range(len(tables_to_process)):
        live_tables = find_data_tables(page)
        live_matches = [
            t for t in live_tables
            if t["table"].locator(DOWNLOAD_CONTROL_SELECTOR).count() > 0
        ]
        if tbl_idx >= len(live_matches):
            break
        table_info = live_matches[tbl_idx]
        table = table_info["table"]
        attachment_index = table_info.get("attachment_index")

        body_rows = table.locator("> tbody > tr")
        if body_rows.count() == 0:
            body_rows = table.locator("tbody tr")
        if body_rows.count() == 0:
            body_rows = table.locator("tr")
        row_count = body_rows.count()

        for row_idx in range(row_count):
            row_pdf_count = 0
            while True:
                re_tables = find_data_tables(page)
                re_matches = [
                    t for t in re_tables
                    if t["table"].locator(DOWNLOAD_CONTROL_SELECTOR).count() > 0
                ]
                if tbl_idx >= len(re_matches):
                    break
                r_tbl = re_matches[tbl_idx]["table"]
                r_att = re_matches[tbl_idx].get("attachment_index")
                r_rows = r_tbl.locator("> tbody > tr")
                if r_rows.count() == 0:
                    r_rows = r_tbl.locator("tbody tr")
                if r_rows.count() == 0:
                    r_rows = r_tbl.locator("tr")
                if row_idx >= r_rows.count():
                    break
                curr_row = r_rows.nth(row_idx)

                if r_att is not None and curr_row.locator("td").count() > r_att:
                    cand_locator = curr_row.locator("td").nth(r_att).locator(DOWNLOAD_CONTROL_SELECTOR)
                else:
                    cand_locator = curr_row.locator(DOWNLOAD_CONTROL_SELECTOR)

                cand_count = cand_locator.count()
                target_cand = None
                target_key = None
                target_label = None

                for c_i in range(cand_count):
                    candidate = cand_locator.nth(c_i)
                    try:
                        c_tag = candidate.evaluate("el => el.tagName.toLowerCase()").strip()
                    except Exception:
                        c_tag = ""

                    if c_tag not in ("a", "button"):
                        try:
                            if candidate.locator("a, button, [download-doc-secure]").count() > 0:
                                continue
                        except Exception:
                            pass

                    label = resolve_candidate_label(candidate)

                    if is_ignored_element(candidate, label):
                        continue

                    key = compute_unique_key(candidate, label, tbl_idx, row_idx, c_i)
                    if key in seen:
                        continue

                    href = candidate.get_attribute("href") or ""
                    ng_click = candidate.get_attribute("ng-click") or ""
                    onclick = candidate.get_attribute("onclick") or ""
                    title = candidate.get_attribute("title") or ""
                    aria_label = candidate.get_attribute("aria-label") or ""
                    has_sec = candidate.get_attribute("download-doc-secure") is not None
                    if not any((label, href, ng_click, onclick, title, aria_label, has_sec)):
                        continue

                    metadata = " ".join((label, href, ng_click, onclick, title, aria_label)).lower()
                    is_pdf = ".pdf" in metadata
                    is_likely_doc = any(x in metadata for x in [
                        "download", "view", "attachment", "file", "document",
                        "pdf", "annexure", "schedule", "letter", "apl", "drc", "form",
                    ]) or has_sec

                    if not (is_pdf or is_likely_doc):
                        continue

                    norm = re.sub(r"\s+", " ", label).strip().lower()
                    if norm in ("view", "download") and not is_pdf:
                        try:
                            has_named_sibling = candidate.evaluate("""el => {
                                const td = el.closest('td');
                                if (!td) return false;
                                const links = td.querySelectorAll('a, button');
                                for (const link of links) {
                                    if (link === el) continue;
                                    const txt = link.innerText.trim();
                                    const h = link.getAttribute('href') || '';
                                    if (txt.toLowerCase().includes('.pdf') || h.toLowerCase().includes('.pdf') || txt.length > 5) {
                                        return true;
                                    }
                                }
                                return false;
                            }""")
                            if has_named_sibling:
                                continue
                        except Exception:
                            pass

                    target_cand = candidate
                    target_key = key
                    target_label = label
                    break

                if target_cand is None:
                    break

                seen.add(target_key)
                display_label = target_label[:60] if target_label else "Attachment"
                print(f"      [{tab_name}] Downloading: {display_label}")
                filename_hint = target_label or f"attachment_{total_pdf_count + 1}.pdf"

                path = None
                for download_attempt in range(3):
                    re_tables = find_data_tables(page)
                    re_matches = [
                        t for t in re_tables
                        if t["table"].locator(DOWNLOAD_CONTROL_SELECTOR).count() > 0
                    ]
                    if tbl_idx >= len(re_matches):
                        break
                    r_tbl = re_matches[tbl_idx]["table"]
                    r_att = re_matches[tbl_idx].get("attachment_index")
                    r_rows = r_tbl.locator("> tbody > tr")
                    if r_rows.count() == 0:
                        r_rows = r_tbl.locator("tbody tr")
                    if r_rows.count() == 0:
                        r_rows = r_tbl.locator("tr")
                    if row_idx >= r_rows.count():
                        break
                    curr_row = r_rows.nth(row_idx)

                    if r_att is not None and curr_row.locator("td").count() > r_att:
                        cand_locator = curr_row.locator("td").nth(r_att).locator(DOWNLOAD_CONTROL_SELECTOR)
                    else:
                        cand_locator = curr_row.locator(DOWNLOAD_CONTROL_SELECTOR)

                    fresh_cand = None
                    for c_i in range(cand_locator.count()):
                        cand_el = cand_locator.nth(c_i)
                        lbl = resolve_candidate_label(cand_el)
                        if compute_unique_key(cand_el, lbl, tbl_idx, row_idx, c_i) == target_key:
                            fresh_cand = cand_el
                            break
                    if fresh_cand is None and cand_locator.count() > 0:
                        fresh_cand = cand_locator.first

                    if fresh_cand is not None:
                        paths = click_and_capture(page, fresh_cand, context, folder, filename_hint)
                        if paths:
                            break
                    if download_attempt == 0:
                        print(f"      (!) [{tab_name}] Retrying document: {display_label}")

                if paths == "NOT_FOUND_ON_PORTAL":
                    print(f"      ⊘ [{tab_name}] Document not found on portal: {display_label}")
                    not_found_count += 1
                    continue
                if not paths:
                    print(f"      (!) [{tab_name}] Download failed: {display_label}")
                    continue

                path_list = [paths] if isinstance(paths, str) else paths
                for p in path_list:
                    rel_path = os.path.relpath(p)
                    if rel_path not in saved:
                        saved.append(rel_path)
                        total_pdf_count += 1
                        row_pdf_count += 1
                page.wait_for_timeout(500)

            if row_pdf_count > 0:
                print(f"      ✓ [{tab_name}] Downloaded {row_pdf_count} PDF(s) from table {tbl_idx + 1}, row {row_idx + 1}")

    if total_pdf_count > 0:
        print(f"      ✓ [{tab_name}] Total: {total_pdf_count} PDF(s)")
    if not_found_count > 0:
        print(f"      ⊘ [{tab_name}] Documents not found on portal: {not_found_count}")

    return saved, not_found_count


def download_support_documents(page, row, notice_id, context, notice_type=""):
    """Download PDF/support-document links shown on the main list row."""
    saved = []
    not_found_count = 0
    folder_identity = notice_folder_name(notice_id, notice_type)
    folder = account_type_root(
        notice_type,
        re.sub(r"[^A-Za-z0-9_.-]", "_", folder_identity),
        "SUPPORT_DOCS",
    )
    candidates = row.locator(DOWNLOAD_CONTROL_SELECTOR)
    for index in range(candidates.count()):
        candidate = candidates.nth(index)
        label = candidate.inner_text().strip()
        href = candidate.get_attribute("href") or ""
        metadata = f"{label} {href}".lower()
        is_support_document = any(
            marker in metadata
            for marker in (
                "support doc",
                ".pdf",
                "attachment",
                "document",
                "download",
            )
        )
        if not is_support_document:
            continue
        try:
            paths = None
            for download_attempt in range(2):
                paths = click_and_capture(
                    page,
                    candidate,
                    context,
                    folder,
                    label or f"support_document_{index + 1}.pdf",
                )
                if paths:
                    break
            if paths == "NOT_FOUND_ON_PORTAL":
                print("      ⊘ [SUPPORT_DOCS] Document not found on portal")
                not_found_count += 1
                continue
            if not paths:
                print(f"      (!) [SUPPORT_DOCS] Download failed: {label}")
                continue
            path_list = [paths] if isinstance(paths, str) else paths
            for p in path_list:
                rel_p = os.path.relpath(p)
                if rel_p not in saved:
                    saved.append(rel_p)
                    print(f"      [SUPPORT_DOCS] Downloaded: {os.path.basename(p)}")
        except Exception as error:
            print(
                f"      (!) [SUPPORT_DOCS] Download failed: "
                f"{type(error).__name__}: {str(error)[:100]}"
            )
    return saved, not_found_count

def download_view_documents(page, row, notice_id, notice_type, context):
    """Try row-level View controls as PDFs after case-detail navigation fails."""
    saved = []
    not_found_count = 0
    folder_identity = notice_folder_name(notice_id, notice_type)
    folder = account_type_root(
        notice_type,
        re.sub(r"[^A-Za-z0-9_.-]", "_", folder_identity),
        "VIEW_DOCUMENTS",
    )
    controls = row.locator("a[role='button'], a").filter(
        has_text=re.compile(r"^\s*View\s*$", re.IGNORECASE)
    )
    candidates = []
    for index in range(controls.count()):
        control = controls.nth(index)
        href = (control.get_attribute("href") or "").lower()
        ng_click = (control.get_attribute("ng-click") or "").lower()
        onclick = (control.get_attribute("onclick") or "").lower()
        metadata = f"{href} {ng_click} {onclick}"
        document_hint = any(
            marker in metadata
            for marker in (".pdf", "download", "attachment", "document")
        )
        candidates.append((0 if document_hint else 1, index))

    for _, index in sorted(candidates):
        control = controls.nth(index)
        try:
            paths = click_and_capture(
                page,
                control,
                context,
                folder,
                f"{notice_id}_{notice_type}_view_{index + 1}.pdf",
            )
            if paths == "NOT_FOUND_ON_PORTAL":
                not_found_count += 1
                print("      ⊘ [VIEW_DOCUMENTS] Document not found on portal")
            elif paths:
                path_list = [paths] if isinstance(paths, str) else paths
                for p in path_list:
                    rel_p = os.path.relpath(p)
                    if rel_p not in saved:
                        saved.append(rel_p)
                        print(
                            f"      [VIEW_DOCUMENTS] Downloaded: "
                            f"{os.path.basename(p)}"
                        )
        except Exception as error:
            print(
                f"      (!) [VIEW_DOCUMENTS] Download failed: "
                f"{type(error).__name__}: {str(error)[:100]}"
            )

    return saved, not_found_count


def scrape_case_details(page, notice_id, context, notice_type="", resume_state=None):
    """
    Scrape case details: banner + all available tabs + PDFs.
    Gracefully handles missing tabs and "No Records Found" cases.
    """
    global CURRENT_SCRAPING_NOTICE_ID, CURRENT_SCRAPING_TAB
    CURRENT_SCRAPING_NOTICE_ID = str(notice_id).strip()
    CURRENT_SCRAPING_TAB = ""
    banner = parse_banner(page)
    if resume_state is None:
        resume_state = {
            "completed_tabs": set(),
            "failed_tabs": {},
            "tabs_data": {},
            "tab_csv_files": [],
            "pdf_files": [],
            "tab_extraction_times": {},
            "not_found_count": 0,
        }
    completed_tabs = resume_state["completed_tabs"]
    failed_tabs = resume_state["failed_tabs"]
    tabs_data = resume_state["tabs_data"]
    tab_csv_files = resume_state["tab_csv_files"]
    pdf_files = resume_state["pdf_files"]
    tab_extraction_times = resume_state["tab_extraction_times"]
    not_found_count = resume_state["not_found_count"]
    reference_number = notice_folder_name(notice_id, notice_type)
    print(f"  Case folder: {account_type_root(notice_type, reference_number)}")

    wait_for_case_folder(page, notice_id)
    
    available_tabs = get_available_tabs(page)
    for wanted in ("NOTICES", "REPLIES"):
        if not any(tab.strip().upper() == wanted for tab in available_tabs):
            if case_folder_tabs(page).filter(
                has_text=re.compile(rf"^\s*{wanted}\s*$", re.IGNORECASE)
            ).count() > 0:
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
    failed_tabs.pop("__CASE_TABS__", None)
    if not available_tabs:
        failed_tabs["__CASE_TABS__"] = "Case tabs not detected"
    
    for tab in available_tabs:
        CURRENT_SCRAPING_TAB = str(tab).strip()
        tab_key = tab.strip().casefold()
        if tab_key in completed_tabs:
            print(f"  ✓ Skipping completed tab: '{tab}'")
            continue
        failed_tabs.pop(tab_key, None)
        tab_started = time.perf_counter()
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
                    failed_tabs[tab_key] = tab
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
            wait_for_portal_settled(page, timeout_ms=4000)
            if tab.strip().upper() == "REPLIES":
                try:
                    page.locator("gst-reply-folder table").first.wait_for(
                        state="visible", timeout=10000
                    )
                except PWTimeout:
                    pass

            # Inspect the selected tab's table before checking any empty-state
            # message. Allow up to 4-5 seconds for slow Angular tables to render.
            table_results = []
            for attempt_poll in range(6):
                all_tables = find_data_tables(page)
                if all_tables:
                    current_results = []
                    for index, candidate in enumerate(all_tables, start=1):
                        table = candidate["table"]
                        headers, rows_data = extract_table_data(table)
                        has_values = any(
                            any(str(value or "").strip() for value in row.values())
                            for row in rows_data
                        )
                        if not rows_data or not has_values:
                            continue
                        current_results.append((headers, rows_data))
                    if current_results:
                        table_results = current_results
                        for index, (headers, rows_data) in enumerate(table_results, start=1):
                            print(f"    [{tab}] Table {index} rows detected: {len(rows_data)}")
                        break

                # Never break on 'No Records Found' on the first two attempts (0, 1),
                # as slow Angular AJAX requests initially render default empty states
                # before the table rows are populated into the DOM.
                if attempt_poll >= 2:
                    wait_for_portal_settled(page, timeout_ms=1000)
                    if has_visible_no_records(page, tab):
                        break

                page.wait_for_timeout(600)

            if not table_results:
                tabs_data[tab] = []
                if has_visible_no_records(page, tab):
                    print(f"    ⊘ No records in '{tab}' tab")
                else:
                    print(f"    ⊘ No data tables in '{tab}' tab")
                completed_tabs.add(tab_key)
                continue

            merged_headers, merged_rows = combine_tab_tables(tab, table_results)
            tab_csv_file = save_tab_csv(
                reference_number,
                tab,
                merged_headers,
                merged_rows,
                case_type=notice_type,
            )
            if tab_csv_file not in tab_csv_files:
                tab_csv_files.append(tab_csv_file)
            tabs_data[tab] = merged_rows
            print(f"    [{tab}] Total extracted rows across tables: {len(merged_rows)}")

            # Download PDFs from this tab
            tab_pdfs, tab_not_found_count = download_tab_pdfs(
                page, reference_number, tab, context, case_type=notice_type
            )
            pdf_files.extend(tab_pdfs)
            not_found_count += tab_not_found_count
            if len(tab_pdfs) == 0:
                print(f"    ⊘ [{tab}] No PDFs in this tab (data exists but no files)")
            completed_tabs.add(tab_key)
            
        except Exception as e:
            error_str = str(e)[:40]
            if "Timeout" in str(e):
                print(f"    ⊘ Timeout loading tab '{tab}' (skipped)")
            else:
                print(f"    ⊘ Skipped tab '{tab}': {error_str}")
            tabs_data[tab] = []
            failed_tabs[tab_key] = tab
        finally:
            elapsed = time.perf_counter() - tab_started
            total_elapsed = tab_extraction_times.get(tab, 0) + elapsed
            tab_extraction_times[tab] = round(total_elapsed, 2)
            print(f"    Tab '{tab}' elapsed: {total_elapsed:.2f} seconds total")

    resume_state["not_found_count"] = not_found_count
    
    return (
        banner,
        tabs_data,
        tab_csv_files,
        pdf_files,
        not_found_count,
        tab_extraction_times,
        failed_tabs,
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def update_manual_review_queue(processed_rows, unresolved_notice_ids):
    queue_path = os.path.join(BASE_DIR, "needs_manual_review.txt")
    queued_identities = {}
    if os.path.isfile(queue_path):
        with open(queue_path, "r", encoding="utf-8") as source:
            for raw_line in source:
                value = raw_line.strip()
                if not value:
                    continue
                notice_id, separator, case_type = value.partition(" | ")
                identity = (notice_id.strip(), case_type.strip() if separator else "")
                if identity[0]:
                    queued_identities[identity] = None

    processed_identities = {notice_identity(row) for row in processed_rows}
    for identity in processed_identities:
        queued_identities.pop(identity, None)
    for notice_id, case_type in unresolved_notice_ids:
        queued_identities[(str(notice_id).strip(), str(case_type).strip())] = None

    if queued_identities:
        with open(queue_path, "w", encoding="utf-8") as output:
            output.write(
                "\n".join(
                    f"{notice_id} | {case_type}" if case_type else notice_id
                    for notice_id, case_type in sorted(queued_identities)
                )
                + "\n"
            )
    elif os.path.exists(queue_path):
        os.remove(queue_path)


def has_complete_saved_case_artifacts(row):
    if not row or str(row.get("PDF_Downloaded", "")).strip().casefold() != "yes":
        return False

    pdf_paths = [value.strip() for value in str(row.get("PDF_Files", "")).split("|") if value.strip()]
    tab_paths = [value.strip() for value in str(row.get("Tab_CSV_Files", "")).split("|") if value.strip()]
    if not pdf_paths or not tab_paths:
        return False

    for saved_path in pdf_paths:
        path = saved_path
        if not os.path.isabs(path):
            path = os.path.join(BASE_DIR, path)
        if not is_valid_pdf_file(path):
            return False

    for saved_path in tab_paths:
        path = saved_path
        if not os.path.isabs(path):
            path = os.path.join(BASE_DIR, path)
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            return False

    return True


def run_single_account(
    known_notice_ids=None,
    progress_callback=None,
    known_notice_identities=None,
    missing_notice_identities=(),
    target_identity=None,
    sync_mode="smart",
    known_status_by_identity=None,
    closed_identities=(),
):
    global CURRENT_SCRAPING_NOTICE_ID, CURRENT_SCRAPING_TAB, SESSION_NEWLY_DOWNLOADED_PDFS
    CURRENT_SCRAPING_NOTICE_ID = ""
    CURRENT_SCRAPING_TAB = ""
    SESSION_NEWLY_DOWNLOADED_PDFS = []
    enriched_rows = []
    unresolved_notice_ids = []

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=False,
            slow_mo=100,
            ignore_default_args=["--enable-automation"],
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-infobars",
            ],
        )
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()

        open_login_page(page)
        emit_progress(
            progress_callback,
            phase="waiting_login",
            message="Complete CAPTCHA and login in the opened GST browser.",
        )
        wait_for_manual_login(page, progress_callback=progress_callback)
        page.wait_for_timeout(1500)
        dismiss_popups(page)
        emit_progress(
            progress_callback,
            phase="navigating",
            message="Login confirmed. Opening Notices and Orders.",
        )

        print("Navigating to Notices & Orders list...")
        go_to_notices_and_orders(page)
        page_size_verified = set_page_size_max(page, required=False)
        notices_list_url = page.url

        print("Collecting rows from every page...")
        portal_rows = collect_all_main_rows(
            page,
            progress_callback,
            page_size_verified=page_size_verified,
        )
        portal_notice_ids = {
            row["Notice_Demand_Order_Id"].strip()
            for row in portal_rows
            if row.get("Notice_Demand_Order_Id", "").strip()
        }
        if target_identity is not None:
            main_rows = select_target_notice_rows(portal_rows, target_identity)
            if not main_rows:
                raise RuntimeError(
                    "The requested case was not found in the current portal list: "
                    f"{target_identity[0]} | {target_identity[1]}"
                )
            new_notice_ids = set()
        elif known_notice_ids is None:
            main_rows = portal_rows
            new_notice_ids = portal_notice_ids
        else:
            main_rows = select_unseen_notice_rows(
                portal_rows,
                known_notice_ids,
                known_notice_identities=known_notice_identities,
                missing_notice_identities=missing_notice_identities,
                sync_mode=sync_mode,
                known_status_by_identity=known_status_by_identity,
                closed_identities=closed_identities,
            )
            new_notice_ids = portal_notice_ids - {
                str(notice_id).strip() for notice_id in known_notice_ids
            }
        missing_identity_set = set(missing_notice_identities)
        retry_identities = {
            notice_identity(row)
            for row in main_rows
            if notice_identity(row) in missing_identity_set
        }
        if target_identity is not None:
            retry_identities.update(notice_identity(row) for row in main_rows)
        print(f"Total rows collected: {len(portal_rows)}")
        initial_est_seconds = int(len(main_rows) * 15) if main_rows else 0
        emit_progress(
            progress_callback,
            phase="comparison_complete",
            total_ids=len(portal_notice_ids),
            new_ids=len(new_notice_ids),
            retry_cases=len(retry_identities),
            total_cases=len(main_rows),
            est_seconds_left=initial_est_seconds,
            message=(
                f"Target case verified: {notice_identity_text(main_rows[0])}."
                if target_identity is not None
                else (
                    f"Portal list complete: {len(portal_notice_ids)} IDs found; "
                    f"{len(new_notice_ids)} are new; "
                    f"{len(retry_identities)} known folders are missing; "
                    f"{len(main_rows)} case(s) queued for {sync_mode.replace('_', ' ')}."
                )
            ),
        )

        if known_notice_ids is not None and not main_rows:
            no_cases_msg = (
                "Deep Sync complete: All active cases up to date (closed cases skipped)."
                if sync_mode == "deep_sync"
                else "No new Notice/Demand Order IDs or case changes found."
            )
            print(no_cases_msg)
            browser.close()
            emit_progress(
                progress_callback,
                phase="complete",
                processed=0,
                failed=0,
                est_seconds_left=0,
                message=no_cases_msg,
            )
            return {
                "total_ids": len(portal_notice_ids),
                "new_ids": 0,
                "retry_cases": 0,
                "processed_cases": 0,
                "failed_cases": 0,
                "failed_notice_ids": [],
            }

        existing_rows = []
        if os.path.isfile(OUTPUT_CSV):
                try:
                    with open(
                        OUTPUT_CSV,
                        newline="",
                        encoding="utf-8-sig",
                    ) as source:
                        existing_rows = list(csv.DictReader(source))
                except (OSError, csv.Error, UnicodeError) as error:
                    raise RuntimeError(
                        f"Could not preserve the existing summary CSV: {error}"
                    ) from error
        enriched_rows, row_output_indices = merge_extracted_notice_rows(
            existing_rows, main_rows
        )
        write_summary_csv(enriched_rows, path=OUTPUT_CSV)
        print(f"Main table checkpoint saved to {OUTPUT_CSV}")
        write_date_details_csv(enriched_rows, path=DATE_OUTPUT_CSV)
        print(f"Date details checkpoint saved to {DATE_OUTPUT_CSV}")

        case_durations = []
        for index, row in enumerate(main_rows, start=1):
            CURRENT_SCRAPING_NOTICE_ID = str(row.get("Notice_Demand_Order_Id", "")).strip()
            CURRENT_SCRAPING_TAB = ""
            saved_case_row = enriched_rows[row_output_indices[id(row)]]
            saved_artifacts_complete = has_complete_saved_case_artifacts(
                saved_case_row
            )
            avg_duration = (sum(case_durations) / len(case_durations)) if case_durations else 15.0
            remaining_cases = len(main_rows) - (index - 1)
            est_seconds_left = max(5, int(round(remaining_cases * avg_duration)))
            emit_progress(
                progress_callback,
                phase="processing",
                processed=index - 1,
                total_cases=len(main_rows),
                current_notice_id=row["Notice_Demand_Order_Id"],
                failed=len(unresolved_notice_ids),
                est_seconds_left=est_seconds_left,
                message=f"Processing new case {index} of {len(main_rows)}",
            )
            print(
                f"[{index}/{len(main_rows)}] Opening "
                f"{notice_identity_text(row)} "
                f"(page {row['page_number']}, row {row['row_index'] + 1})..."
            )
            notice_started = time.perf_counter()

            detail = {
                "Case_ID": "",
                "GSTIN": "",
                "Date_of_Application": "",
                "Tax_Periods": "",
                "Status": "",
                "PDF_Downloaded": "No",
                "PDF_Files": "",
                "Needs_Manual_Review": "No",
                "Docs_Not_Found_On_Portal": "0",
                "Banner_Details": "{}",
                "Additional_Banner_Data": "{}",
                "Tab_CSV_Files": "",
                "Notice_Extraction_Time_Seconds": "",
                "Tab_Extraction_Times": "{}",
            }
            tab_resume_state = {
                "completed_tabs": set(),
                "failed_tabs": {},
                "tabs_data": {},
                "tab_csv_files": [],
                "pdf_files": [],
                "tab_extraction_times": {},
                "not_found_count": 0,
            }
            detail_banner = {}
            tabs_data = tab_resume_state["tabs_data"]
            tab_csv_files = tab_resume_state["tab_csv_files"]
            pdf_files = tab_resume_state["pdf_files"]
            detail_not_found_count = 0
            failed_tabs = {}
            tab_extraction_times = {}
            opened_detail = False
            direct_pdf_fallback_used = False

            try:
                identity_label = notice_identity_text(row)
                target_row = None
                for row_attempt in range(3):
                    try:
                        if page.is_closed():
                            open_pages = [
                                candidate
                                for candidate in context.pages
                                if not candidate.is_closed()
                            ]
                            if open_pages:
                                page = open_pages[-1]
                            else:
                                page = context.new_page()
                                page.goto(LOGIN_URL)
                                wait_for_manual_login(page)

                        if find_main_table(page).count() == 0:
                            page = return_to_notices_list(
                                page, notices_list_url
                            )
                        go_to_page_number(
                            page,
                            row["page_number"],
                            expected_row_index=row["row_index"],
                            list_url=notices_list_url,
                        )
                        target_row = find_main_row(page, row)
                        break
                    except Exception as navigation_error:
                        if row_attempt == 2:
                            raise
                        print(
                            f"    (!) Could not reach {identity_label}; "
                            f"recovering list before retry "
                            f"{row_attempt + 2}/3: "
                            f"{str(navigation_error)[:100]}"
                        )
                        try:
                            page = return_to_notices_list(
                                page, notices_list_url
                            )
                        except Exception as recovery_error:
                            print(
                                f"    (!) List recovery attempt failed: "
                                f"{str(recovery_error)[:100]}"
                            )
                if target_row is None:
                    raise RuntimeError(
                        f"Could not locate notice row for {identity_label}"
                    )
                support_files, support_not_found_count = download_support_documents(
                    page,
                    target_row,
                    row["Notice_Demand_Order_Id"],
                    context,
                    row.get("Type", ""),
                )
                detail["Docs_Not_Found_On_Portal"] = str(support_not_found_count)
                # A support-document download can refresh the Angular row.
                # Resolve the row again before opening the case details.
                target_row = find_main_row(page, row)
                is_order_case = str(row.get("Type", "")).strip().casefold() == "order"
                has_direct_download_action = (
                    target_row.locator("a[data-ng-click*='getGSTR3A'], a[ng-click*='getGSTR3A']").count() > 0
                )
                if is_order_case or has_direct_download_action:
                    doc_kind = "Order" if is_order_case else "Direct Document"
                    print(f"  → Direct PDF download for {doc_kind} case: {identity_label}")
                    view_files, view_not_found_count = download_view_documents(
                        page,
                        target_row,
                        row["Notice_Demand_Order_Id"],
                        row.get("Type", ""),
                        context,
                    )
                    if not view_files:
                        fallback_files, fallback_not_found_count = download_support_documents(
                            page,
                            target_row,
                            row["Notice_Demand_Order_Id"],
                            context,
                            row.get("Type", ""),
                        )
                        view_files.extend(fallback_files)
                        view_not_found_count += fallback_not_found_count

                    detail["Docs_Not_Found_On_Portal"] = str(view_not_found_count)
                    if view_files:
                        direct_pdf_fallback_used = True
                        detail["PDF_Downloaded"] = "Yes"
                        detail["PDF_Files"] = " | ".join(view_files)
                        detail["Needs_Manual_Review"] = "No"
                        print(
                            f"  ✓ Direct PDF download succeeded for "
                            f"{identity_label}"
                        )
                        raise RuntimeError("DIRECT_PDF_FALLBACK")
                    elif view_not_found_count > 0:
                        detail["Needs_Manual_Review"] = "No"
                        print(
                            f"  ⊘ Direct PDF confirmed document is not available on portal for "
                            f"{identity_label}"
                        )
                        raise RuntimeError("DIRECT_PDF_FALLBACK")

                try:
                    page = open_case_detail(
                        page, target_row, identity_label, context
                    )
                except RuntimeError:
                    print(
                        f"    (!) 'View' click did not open case detail for "
                        f"{identity_label}, retrying..."
                    )
                    # Try direct row download on existing target_row before reloading
                    view_files, view_not_found_count = download_view_documents(
                        page,
                        target_row,
                        row["Notice_Demand_Order_Id"],
                        row.get("Type", ""),
                        context,
                    )
                    if view_files:
                        direct_pdf_fallback_used = True
                        detail["PDF_Downloaded"] = "Yes"
                        detail["PDF_Files"] = " | ".join(view_files)
                        detail["Needs_Manual_Review"] = "No"
                        detail["Docs_Not_Found_On_Portal"] = str(view_not_found_count)
                        print(
                            f"  ✓ View-document fallback succeeded for "
                            f"{identity_label}"
                        )
                        return_to_notices_list(page, notices_list_url)
                        raise RuntimeError("DIRECT_PDF_FALLBACK")

                    if page.is_closed():
                        open_pages = [candidate for candidate in context.pages if not candidate.is_closed()]
                        if not open_pages:
                            page = context.new_page()
                            page.goto(LOGIN_URL)
                            wait_for_manual_login(page)
                        else:
                            page = open_pages[-1]
                    page.reload(wait_until="commit", timeout=30000)
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=10000)
                    except PWTimeout:
                        pass
                    dismiss_popups(page)
                    try:
                        go_to_page_number(
                            page,
                            row["page_number"],
                            expected_row_index=row["row_index"],
                            list_url=notices_list_url,
                        )
                    except Exception:
                        page = return_to_notices_list(page, notices_list_url)
                    retry_row = find_main_row(page, row)
                    try:
                        page = open_case_detail(
                            page, retry_row, identity_label, context
                        )
                    except RuntimeError:
                        print(
                            f"    (!) Falling back to direct PDF download for "
                            f"{identity_label}"
                        )
                        view_files, view_not_found_count = download_view_documents(
                            page,
                            retry_row,
                            row["Notice_Demand_Order_Id"],
                            row.get("Type", ""),
                            context,
                        )
                        if view_files:
                            detail["PDF_Downloaded"] = "Yes"
                            detail["PDF_Files"] = " | ".join(view_files)
                            detail["Needs_Manual_Review"] = "No"
                            detail["Docs_Not_Found_On_Portal"] = str(
                                view_not_found_count
                            )
                            print(
                                f"  ✓ View-document fallback succeeded for "
                                f"{identity_label}"
                            )
                            return_to_notices_list(page, notices_list_url)
                            raise RuntimeError("DIRECT_PDF_FALLBACK")
                        try:
                            return_to_notices_list(page, notices_list_url)
                            retry_row = find_main_row(page, row)
                        except Exception:
                            pass
                        fallback_files, fallback_not_found_count = download_support_documents(
                            page,
                            retry_row,
                            row["Notice_Demand_Order_Id"],
                            context,
                            row.get("Type", ""),
                        )
                        detail["Docs_Not_Found_On_Portal"] = str(
                            view_not_found_count + fallback_not_found_count
                        )
                        if fallback_files:
                            direct_pdf_fallback_used = True
                            detail["PDF_Downloaded"] = "Yes"
                            detail["PDF_Files"] = " | ".join(fallback_files)
                            detail["Needs_Manual_Review"] = "No"
                            print(
                                f"  ✓ Direct PDF fallback succeeded for "
                                f"{identity_label}"
                            )
                            return_to_notices_list(page, notices_list_url)
                            raise RuntimeError("DIRECT_PDF_FALLBACK")
                        if view_not_found_count + fallback_not_found_count > 0:
                            detail["Needs_Manual_Review"] = "No"
                            print(
                                f"  ⊘ Direct PDF fallback confirmed document is not available on the portal for "
                                f"{identity_label}"
                            )
                            return_to_notices_list(page, notices_list_url)
                            raise RuntimeError("DIRECT_PDF_FALLBACK")
                        raise
                opened_detail = True
                if direct_pdf_fallback_used:
                    raise RuntimeError("DIRECT_PDF_FALLBACK")
                page.wait_for_timeout(1000)
                print("  Step 1/3: Extracting yellow case banner...")
                detail.update(parse_banner(page))
                print(
                    f"  Yellow banner: Case_ID={detail.get('Case_ID') or 'not found'}"
                )
                print("  Step 2/3: Processing tabs one by one...")
                for attempt in range(3):
                    try:
                        if attempt:
                            pending_tabs = ", ".join(failed_tabs.values())
                            print(
                                f"  (!) Reopening {identity_label} to retry "
                                f"unfinished tabs: {pending_tabs} "
                                f"(attempt {attempt + 1}/3)..."
                            )
                            page = reopen_notice_detail(
                                page,
                                row,
                                identity_label,
                                context,
                                notices_list_url,
                            )
                            detail.update(parse_banner(page))

                        (
                            detail_banner,
                            tabs_data,
                            tab_csv_files,
                            pdf_files,
                            detail_not_found_count,
                            tab_extraction_times,
                            failed_tabs,
                        ) = scrape_case_details(
                            page,
                            row["Notice_Demand_Order_Id"],
                            context,
                            row.get("Type", ""),
                            resume_state=tab_resume_state,
                        )
                    except Exception as retry_error:
                        failed_tabs = {
                            "__CASE_TABS__": str(retry_error)[:120]
                        }
                        print(
                            f"    (!) Notice/tab attempt failed: "
                            f"{str(retry_error)[:120]}"
                        )

                    if not failed_tabs:
                        break

                if failed_tabs:
                    pending_tabs = ", ".join(failed_tabs.values())
                    print(
                        f"  (!) Could not finish tabs for {identity_label} "
                        f"after 3 attempts: {pending_tabs}"
                    )
                    if saved_artifacts_complete:
                        print(
                            f"  ✓ Keeping verified saved artifacts for "
                            f"{identity_label}; portal tabs were unavailable."
                        )
                    else:
                        if notice_identity(row) not in unresolved_notice_ids:
                            unresolved_notice_ids.append(notice_identity(row))
                        detail["Needs_Manual_Review"] = "Yes"
                pdf_files = support_files + pdf_files
                detail_not_found_count += support_not_found_count
                if not tabs_data:
                    if not saved_artifacts_complete:
                        if notice_identity(row) not in unresolved_notice_ids:
                            unresolved_notice_ids.append(notice_identity(row))
                        detail["Needs_Manual_Review"] = "Yes"
                detail.update(detail_banner)
                if saved_artifacts_complete and (failed_tabs or not tabs_data):
                    detail.update(saved_case_row)
                    detail["Needs_Manual_Review"] = "No"
                else:
                    detail["PDF_Downloaded"] = "Yes" if pdf_files else "No"
                    detail["PDF_Files"] = " | ".join(pdf_files)
                    detail["Tab_CSV_Files"] = " | ".join(tab_csv_files)
                    detail["Docs_Not_Found_On_Portal"] = str(detail_not_found_count)
                print("  Step 3/3: Updating summary CSV checkpoint...")
            except Exception as error:
                if str(error) == "DIRECT_PDF_FALLBACK":
                    pass
                else:
                    print(f"    (!) Could not extract case details: {error}")
                    portal_miss_count = int(detail.get("Docs_Not_Found_On_Portal", "0") or "0")
                    if portal_miss_count > 0 or detail.get("PDF_Files") or saved_artifacts_complete:
                        if saved_artifacts_complete:
                            detail.update(saved_case_row)
                        detail["Needs_Manual_Review"] = "No"
                    else:
                        if notice_identity(row) not in unresolved_notice_ids:
                            unresolved_notice_ids.append(notice_identity(row))
                        detail["Needs_Manual_Review"] = "Yes"
            finally:
                detail["Notice_Extraction_Time_Seconds"] = (
                    f"{time.perf_counter() - notice_started:.2f}"
                )
                detail["Tab_Extraction_Times"] = json.dumps(
                    tab_extraction_times, ensure_ascii=True
                )
                print(
                    f"  Notice {row['Notice_Demand_Order_Id']} extraction time: "
                    f"{detail['Notice_Extraction_Time_Seconds']} seconds"
                )
                if detail.get("PDF_Downloaded") == "Yes":
                    pdf_count = len(detail.get("PDF_Files", "").split(" | ")) if detail.get("PDF_Files") else 0
                    print(f"  ✓ Case complete: {pdf_count} PDF(s) downloaded, marked in CSV as PDF_Downloaded=Yes")
                output_index = row_output_indices[id(row)]
                enriched_rows[output_index] = {
                    **enriched_rows[output_index],
                    **row,
                    **detail,
                }
                write_summary_csv(enriched_rows, path=OUTPUT_CSV)
                write_date_details_csv(enriched_rows, path=DATE_OUTPUT_CSV)
                if opened_detail and index < len(main_rows):
                    try:
                        return_to_notices_list(page, notices_list_url)
                    except Exception as return_error:
                        print(
                            f"  (!) Could not return to notices list after "
                            f"{notice_identity_text(row)}: {return_error}"
                        )
                duration = time.perf_counter() - notice_started
                case_durations.append(duration)
                avg_duration = sum(case_durations) / len(case_durations)
                remaining_cases = len(main_rows) - index
                est_seconds_left = max(0, int(round(remaining_cases * avg_duration)))
                emit_progress(
                    progress_callback,
                    phase="processing",
                    processed=index,
                    total_cases=len(main_rows),
                    current_notice_id=row["Notice_Demand_Order_Id"],
                    failed=len(unresolved_notice_ids),
                    est_seconds_left=est_seconds_left,
                    message=f"Finished case {index} of {len(main_rows)}",
                )
        browser.close()

    write_summary_csv(enriched_rows, path=OUTPUT_CSV)
    write_date_details_csv(enriched_rows, path=DATE_OUTPUT_CSV)

    update_manual_review_queue(main_rows, unresolved_notice_ids)
    if unresolved_notice_ids:
        print(
            f"⚠ {len(unresolved_notice_ids)} case(s) could not be read automatically "
            "— see needs_manual_review.txt"
        )

    pdf_downloaded_count = sum(1 for row in enriched_rows if row.get("PDF_Downloaded") == "Yes")
    print(f"\n{'='*60}")
    print(f"Done. Wrote {len(enriched_rows)} enriched rows to {OUTPUT_CSV}")
    print(f"Date details saved to {DATE_OUTPUT_CSV}")
    print(f"Cases with PDF downloads: {pdf_downloaded_count}/{len(enriched_rows)}")
    print(f"{'='*60}")
    emit_progress(
        progress_callback,
        phase="complete",
        processed=len(main_rows),
        total_cases=len(main_rows),
        failed=len(unresolved_notice_ids),
        est_seconds_left=0,
        message="Portal check and new-case extraction finished.",
    )
    return {
        "total_ids": len(portal_notice_ids),
        "new_ids": len(new_notice_ids),
        "retry_cases": len(retry_identities),
        "processed_cases": len(main_rows),
        "failed_cases": len(unresolved_notice_ids),
        "failed_notice_ids": [
            f"{notice_id} | {notice_type}"
            for notice_id, notice_type in unresolved_notice_ids
        ],
        "new_pdfs_count": len(SESSION_NEWLY_DOWNLOADED_PDFS),
        "new_pdf_files": list(SESSION_NEWLY_DOWNLOADED_PDFS),
    }


def main():
    if not ACCOUNTS:
        sys.exit("ERROR: No GST accounts configured. Add entries in config/accounts.json or set GST_USERNAME / GST_PASSWORD in .env")

    import argparse
    parser = argparse.ArgumentParser(description="GST Notices & Orders Extraction")
    parser.add_argument("notice_id", nargs="?", default="", help="Optional target Notice/Order ID")
    parser.add_argument("notice_type", nargs="?", default="", help="Optional target Notice Type")
    parser.add_argument("--account", default="", help="Optional account username or name")
    args = parser.parse_args()

    target_identity = (args.notice_id, args.notice_type) if args.notice_id else None

    for account in ACCOUNTS:
        if args.account and args.account.lower() not in (
            str(account.get("username", "")).lower(),
            str(account.get("name", "")).lower(),
        ):
            continue
        set_active_account(account)
        print(f"\n=== Processing account: {USERNAME} ===")

        known_ids = None
        known_identities = None
        known_status = None
        missing_identities = set()
        if not target_identity and os.path.isfile(OUTPUT_CSV):
            try:
                with open(OUTPUT_CSV, newline="", encoding="utf-8-sig") as source:
                    existing_rows = list(csv.DictReader(source))
                    known_ids = {
                        r.get("Notice_Demand_Order_Id", "").strip()
                        for r in existing_rows
                        if r.get("Notice_Demand_Order_Id", "").strip()
                    }
                    known_identities = {
                        (r.get("Notice_Demand_Order_Id", "").strip(), r.get("Type", "").strip())
                        for r in existing_rows
                        if r.get("Notice_Demand_Order_Id", "").strip()
                    }
                    known_status = {
                        (r.get("Notice_Demand_Order_Id", "").strip(), r.get("Type", "").strip()): (r.get("Status") or "").strip()
                        for r in existing_rows
                        if r.get("Notice_Demand_Order_Id", "").strip()
                    }
                    for nid, ntype in known_identities:
                        folder = account_type_root(ntype, notice_folder_name(nid, ntype))
                        if not os.path.isdir(folder):
                            missing_identities.add((nid, ntype))
            except Exception:
                pass

        run_single_account(
            known_notice_ids=known_ids,
            known_notice_identities=known_identities,
            known_status_by_identity=known_status,
            missing_notice_identities=missing_identities,
            target_identity=target_identity,
        )


if __name__ == "__main__":
    main()

