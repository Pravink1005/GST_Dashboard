"""Annual Return (GSTR-9 and GSTR-9C) automated crawler.

Inspects the GST Portal for Annual Return (Form GSTR-9) and Reconciliation Statement (Form GSTR-9C),
extracts filing status / due dates, and downloads offline PDF details for each financial year.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import sync_playwright

import gst_dashboard
import main as scraper

logger = logging.getLogger("annual_return_crawler")


def emit_progress(
    progress_callback: Callable[[dict[str, Any]], None] | None,
    **event: Any,
) -> None:
    """Send progress update to the background worker/dashboard job."""
    if progress_callback is None:
        return
    try:
        progress_callback(event)
    except Exception:
        pass


def is_annual_return_page(page) -> bool:
    """Check if the current page is the File Annual Returns search page."""
    try:
        content = page.content().lower()
        if "file annual returns" in content:
            return True
        if "annual return" in content and "financial year" in content:
            return True
    except Exception:
        pass
    return False


def get_fy_select(page, timeout_ms: int = 15000):
    """Find the Financial Year dropdown select element with retries."""
    selectors = [
        "select[ng-model*='year']",
        "select[name*='year']",
        "select#fin_year",
        "select#year",
        "label:has-text('Financial Year') ~ select",
        "div:has(> label:has-text('Financial Year')) select",
        "select:has(option)",
        "select",
    ]
    start_time = time.time()
    while (time.time() - start_time) * 1000 < timeout_ms:
        scraper.dismiss_popups(page)
        for selector in selectors:
            try:
                candidates = page.locator(selector)
                for i in range(candidates.count()):
                    cand = candidates.nth(i)
                    if cand.is_visible():
                        opts = cand.locator("option").all_inner_texts()
                        if opts and any("20" in opt for opt in opts):
                            return cand
            except Exception:
                continue
        page.wait_for_timeout(800)

    # Fallback check: return any visible select
    for selector in selectors:
        try:
            candidates = page.locator(selector)
            for i in range(candidates.count()):
                cand = candidates.nth(i)
                if cand.is_visible():
                    return cand
        except Exception:
            continue

    # Debug screenshot on failure
    debug_path = os.path.join(os.getcwd(), "annual_return_fy_debug.png")
    try:
        page.screenshot(path=debug_path, full_page=True)
    except Exception:
        pass
    return None


def wait_for_settled(page, timeout_ms: int = 25000) -> None:
    """Wait for all spinners and dimmers to disappear and page to settle."""
    for selector in (".dimmer-holder", ".loading-spinner", ".spinner", ".loader", "#loading-bar"):
        try:
            loc = page.locator(selector)
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.wait_for(state="hidden", timeout=timeout_ms)
        except Exception:
            pass
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except Exception:
        pass
    scraper.dismiss_popups(page)


def go_to_annual_returns(page) -> None:
    """Navigate to the Annual Return page via direct dashboard button or Services > Returns > Annual Return."""
    wait_for_settled(page, timeout_ms=25000)

    # 1. If we are already on the page with FY select visible, don't re-navigate
    fy = get_fy_select(page, timeout_ms=1500)
    if fy is not None:
        return

    # 2. Check if the direct 'ANNUAL RETURN >' button is visible on the current page (e.g. on Welcome page)
    scraper.dismiss_popups(page, max_attempts=2)
    direct_btn = None
    try:
        candidates = page.locator("button, a, input[type='button'], div.btn, [role='button']").all()
        for cand in candidates:
            try:
                if cand.is_visible():
                    txt = (cand.inner_text() or cand.get_attribute("value") or "").strip()
                    txt_clean = " ".join(txt.split())
                    if re.search(r"^Annual\s*Return\b", txt_clean, re.I):
                        direct_btn = cand
                        break
            except Exception:
                continue
    except Exception:
        pass

    if direct_btn is not None:
        logger.info("Found visible direct Annual Return button on page. Clicking...")
        try:
            direct_btn.click(timeout=5000, no_wait_after=True)
            wait_for_settled(page, timeout_ms=25000)
            page.wait_for_timeout(1000)
            if is_annual_return_page(page) or get_fy_select(page, timeout_ms=15000) is not None:
                return
        except Exception as e:
            logger.warning("Direct Annual Return button click attempt failed: %s", e)

    # If the user ended up on quicklinks or another subpage, go back to main welcome dashboard
    if "quicklinks" in page.url.lower():
        try:
            dash_link = page.locator("a").filter(has_text=re.compile(r"^\s*Dashboard\s*$", re.I)).first
            if dash_link.is_visible(timeout=2000):
                dash_link.click(timeout=3000, no_wait_after=True)
                wait_for_settled(page, timeout_ms=20000)
        except Exception:
            pass

    # 3. Top Navbar Menu Flow:
    # First: Open Services dropdown
    services_link = None
    for link in page.locator("header a, nav a, .navbar a, a").all():
        try:
            if link.is_visible() and re.match(r"^Services\b", (link.inner_text() or "").strip(), re.I):
                services_link = link
                break
        except Exception:
            continue

    if services_link is not None:
        try:
            services_link.locator("xpath=ancestor::li[1]").hover(timeout=2000)
        except Exception:
            pass
        page.wait_for_timeout(300)

        # Check if Returns tab is visible; if not, click Services to open dropdown
        returns_visible = False
        for r in page.locator("a").filter(has_text=re.compile(r"^\s*Returns\s*$", re.I)).all():
            try:
                if r.is_visible():
                    returns_visible = True
                    break
            except Exception:
                continue

        if not returns_visible:
            try:
                services_link.click(timeout=3000, no_wait_after=True)
                page.wait_for_timeout(500)
            except Exception:
                pass

    # Find the visible 'Returns' tab link inside Services dropdown
    returns_tab = None
    for r in page.locator("a").filter(has_text=re.compile(r"^\s*Returns\s*$", re.I)).all():
        try:
            if r.is_visible():
                returns_tab = r
                break
        except Exception:
            continue

    if returns_tab is not None:
        # User emphasized: "just take the mouse on return then annual return"
        # Hover Returns (do NOT click)
        try:
            returns_tab.hover(timeout=3000)
        except Exception:
            pass
        try:
            returns_tab.locator("xpath=ancestor::li[1]").hover(timeout=1000)
        except Exception:
            pass

        # Also dispatch mouseenter/mouseover in DOM so GST Angular/Bootstrap tab panel opens
        try:
            page.evaluate("""
                () => {
                    const el = Array.from(document.querySelectorAll('a')).find(
                        a => a.textContent.trim().toLowerCase() === 'returns' && a.offsetParent !== null
                    );
                    if (el) {
                        el.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                        el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                        const li = el.closest('li');
                        if (li) {
                            li.dispatchEvent(new MouseEvent('mouseenter', { bubbles: true }));
                            li.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
                            li.classList.add('active');
                        }
                    }
                }
            """)
        except Exception:
            pass
        page.wait_for_timeout(500)

    # 4. Click 'Annual Return' link inside the Returns tab panel
    ar_found = False
    ar_link = None
    for l in page.locator("a, button").filter(has_text=re.compile(r"^\s*Annual\s*Return\s*$", re.I)).all():
        try:
            if l.is_visible():
                ar_link = l
                break
        except Exception:
            continue

    if ar_link is not None:
        try:
            ar_link.click(timeout=5000, no_wait_after=True)
            ar_found = True
        except Exception:
            pass

    if not ar_found:
        # Try JS click on any anchor/button with text 'Annual Return'
        try:
            res = page.evaluate("""
                () => {
                    const allLinks = Array.from(document.querySelectorAll('a, button'));
                    const target = allLinks.find(el => {
                        const txt = (el.innerText || el.textContent || '').trim().toLowerCase();
                        return txt === 'annual return';
                    });
                    if (target) {
                        target.click();
                        return true;
                    }
                    return false;
                }
            """)
            if res:
                ar_found = True
        except Exception:
            pass

    if not ar_found:
        debug_path = os.path.join(os.getcwd(), "annual_return_nav_debug.png")
        try:
            page.screenshot(path=debug_path, full_page=True)
        except Exception:
            pass
        raise TimeoutError(
            "Could not find or click 'Annual Return' in the Services > Returns dropdown menu. "
            f"Saved debug screenshot to {debug_path}."
        )

    wait_for_settled(page, timeout_ms=25000)
    page.wait_for_timeout(1500)
    scraper.dismiss_popups(page)

def parse_card_status(card_text: str) -> tuple[str, str]:
    """Parse filing status and statutory due date from card text.

    Returns:
        (status, due_date) where status is 'Filed' or 'Not Filed'.
    """
    if not card_text:
        return "Not Filed", ""

    is_filed = bool(re.search(r"Status\s*-\s*Filed\b", card_text, re.I))
    due_date_match = re.search(r"Due\s*Date\s*-\s*(\d{1,2}/\d{1,2}/\d{4})", card_text, re.I)
    due_date = due_date_match.group(1) if due_date_match else ""

    if is_filed:
        return "Filed", ""
    return "Not Filed", due_date


def crawl_annual_returns(
    account_id: str,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Automate the crawl of Annual Returns (GSTR-9 & GSTR-9C) for an account.

    1. Logs in to the GST Portal.
    2. Navigates to Services > Returns > Annual Return.
    3. Reads all Financial Years from the dropdown.
    4. Evaluates GSTR-9 and GSTR-9C side-by-side for each FY.
    5. Downloads offline PDF details for filed returns.
    6. Persists filing records into the database.
    """
    clean_account = scraper.sanitize_account_name(account_id)
    accounts = scraper.resolve_accounts()
    account_config = next(
        (
            cfg
            for cfg in accounts
            if scraper.sanitize_account_name(cfg.get("username") or "") == clean_account
        ),
        None,
    )
    if account_config is None:
        raise RuntimeError(f"Account '{account_id}' not found in configuration.")

    scraper.set_active_account(account_config)
    downloads_root = getattr(scraper, "PDF_ROOT", None) or getattr(gst_dashboard, "DOWNLOADS_DIR", "downloads")
    annual_return_dir = Path(downloads_root) / clean_account / "Annual_Return"
    annual_return_dir.mkdir(parents=True, exist_ok=True)

    summary = {
        "account_id": clean_account,
        "years_checked": 0,
        "gstr9_filed": 0,
        "gstr9c_filed": 0,
        "pdfs_downloaded": 0,
        "financial_years": [],
    }

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=False,
            slow_mo=100,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-infobars",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            accept_downloads=True,
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1366, "height": 768},
        )
        context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        page = context.new_page()

        try:
            emit_progress(
                progress_callback,
                phase="waiting_login",
                status="waiting_login",
                message="Complete CAPTCHA and login in the opened GST browser.",
            )
            page.goto(scraper.LOGIN_URL)
            if "rejected" in page.title().lower() or "the requested url was rejected" in (page.content() or "").lower():
                go_back = page.locator("a:has-text('Go Back')").first
                if go_back.is_visible(timeout=1500):
                    go_back.click()
                    page.wait_for_timeout(1500)
                else:
                    page.goto("https://www.gst.gov.in", timeout=15000)
                    page.wait_for_timeout(1000)
                    page.goto(scraper.LOGIN_URL)
            scraper.wait_for_manual_login(page, progress_callback=progress_callback)
            page.wait_for_timeout(1500)
            scraper.dismiss_popups(page)
            wait_for_settled(page, timeout_ms=25000)

            emit_progress(
                progress_callback,
                phase="navigating",
                status="navigating",
                message="Login verified. Opening Annual Returns (GSTR-9 / GSTR-9C)...",
            )
            go_to_annual_returns(page)
            page.wait_for_timeout(1500)

            fy_select = get_fy_select(page)
            if fy_select is None:
                raise RuntimeError("Could not find the Financial Year dropdown on the Annual Return page.")

            # Extract available financial years
            options = fy_select.locator("option").all_inner_texts()
            fy_list = [
                opt.strip()
                for opt in options
                if re.search(r"^\d{4}-\d{2}$", opt.strip())
            ]
            fy_list = sorted(set(fy_list), reverse=True)

            # User requirement: Top 3 financial years (e.g. 2025-26, 2024-25, 2023-24)
            # Evaluates the latest 3 financial years displayed in the portal dropdown
            if len(fy_list) >= 3:
                fy_list = fy_list[:3]
            elif not fy_list:
                fy_list = ["2025-26", "2024-25", "2023-24"]

            total_years = len(fy_list)
            summary["years_checked"] = total_years

            for idx, fy in enumerate(fy_list):
                emit_progress(
                    progress_callback,
                    phase="checking_fy",
                    status="processing",
                    total_cases=total_years,
                    processed_cases=idx,
                    est_seconds_left=int((total_years - idx) * 12),
                    message=f"Checking FY {fy} ({idx + 1}/{total_years})...",
                )

                # Ensure we are on the Annual Return search page
                if not is_annual_return_page(page):
                    go_to_annual_returns(page)

                fy_select = get_fy_select(page)
                if fy_select is None:
                    continue

                try:
                    fy_select.select_option(label=fy)
                except Exception:
                    try:
                        fy_select.select_option(value=fy)
                    except Exception:
                        pass
                page.wait_for_timeout(400)

                # Click SEARCH
                search_btn = page.locator(
                    'button:has-text("SEARCH"), button[type="submit"]:has-text("SEARCH"), button[ng-click*="search"]'
                ).first
                if search_btn.is_visible(timeout=3000):
                    search_btn.click()
                    scraper.wait_for_portal_settled(page)
                    page.wait_for_timeout(1200)
                    scraper.dismiss_popups(page)
                    try:
                        page.screenshot(path=os.path.join(os.getcwd(), f"annual_return_fy_{fy}.png"), full_page=True)
                    except Exception:
                        pass

                # Extract both card texts accurately
                cards_data = page.evaluate("""
                    () => {
                        let g9 = '';
                        let g9c = '';

                        // Find all elements that contain a status or due date and mention GSTR-9
                        const candidateCards = Array.from(document.querySelectorAll('div, section')).filter(el => {
                            const text = (el.innerText || '').trim();
                            const hasStatus = text.includes('Status -') || text.includes('Due Date -');
                            const hasForm = text.includes('GSTR-9');
                            return hasStatus && hasForm;
                        });

                        // For GSTR-9C: find the innermost element (shortest text) containing GSTR-9C
                        const g9cCards = candidateCards.filter(el => el.innerText.includes('GSTR-9C'));
                        if (g9cCards.length > 0) {
                            g9cCards.sort((a, b) => a.innerText.length - b.innerText.length);
                            g9c = g9cCards[0].innerText.trim();
                        }

                        // For GSTR-9: find the innermost element containing GSTR-9 but NOT GSTR-9C
                        const g9Cards = candidateCards.filter(el => el.innerText.includes('GSTR-9') && !el.innerText.includes('GSTR-9C'));
                        if (g9Cards.length > 0) {
                            g9Cards.sort((a, b) => a.innerText.length - b.innerText.length);
                            g9 = g9Cards[0].innerText.trim();
                        }

                        // Fallback if candidateCards did not find both
                        if (!g9 || !g9c) {
                            const allDivs = Array.from(document.querySelectorAll('.col-md-6, .col-sm-6, .card, div.box, div[class*="box"]'));
                            for (const el of allDivs) {
                                const text = (el.innerText || '').trim();
                                if (text.includes('GSTR-9C') && !g9c) {
                                    g9c = text;
                                } else if (text.includes('GSTR-9') && !text.includes('GSTR-9C') && !g9) {
                                    g9 = text;
                                }
                            }
                        }

                        return { g9: g9, g9c: g9c };
                    }
                """)

                g9_text = cards_data.get("g9") or ""
                g9c_text = cards_data.get("g9c") or ""

                status_9, due_date_9 = parse_card_status(g9_text)
                status_9c, due_date_9c = parse_card_status(g9c_text)

                if status_9 == "Filed":
                    summary["gstr9_filed"] += 1
                if status_9c == "Filed":
                    summary["gstr9c_filed"] += 1

                # 1. Download GSTR-9 PDF if filed
                pdf_path_9 = ""
                target_pdf_9 = annual_return_dir / f"GSTR-9_{fy}.pdf"
                if target_pdf_9.exists() and target_pdf_9.stat().st_size > 1000:
                    pdf_path_9 = f"downloads/{clean_account}/Annual_Return/GSTR-9_{fy}.pdf"
                elif status_9 == "Filed":
                    download_9_btn = page.locator("button, a, [role='button']").filter(
                        has_text=re.compile(r"DOWNLOAD\s*GSTR[- ]*9\b(?!C)", re.I)
                    ).first
                    if download_9_btn.is_visible(timeout=2500):
                        emit_progress(
                            progress_callback,
                            phase="downloading",
                            status="processing",
                            message=f"Downloading GSTR-9 PDF details for FY {fy}...",
                        )
                        try:
                            download_9_btn.click()
                            scraper.wait_for_portal_settled(page)
                            page.wait_for_timeout(1000)

                            pdf_btn = page.locator(
                                'button:has-text("DOWNLOAD GSTR-9 DETAILS (PDF)"), '
                                'button:has-text("DETAILS (PDF)"), '
                                'button:has-text("(PDF)")'
                            ).first
                            if pdf_btn.is_visible(timeout=6000):
                                with page.expect_download(timeout=25000) as dl_info:
                                    pdf_btn.click()
                                dl = dl_info.value
                                dl.save_as(str(target_pdf_9))
                                if target_pdf_9.exists() and target_pdf_9.stat().st_size > 1000:
                                    pdf_path_9 = f"downloads/{clean_account}/Annual_Return/GSTR-9_{fy}.pdf"
                                    summary["pdfs_downloaded"] += 1

                            back_btn = page.locator('button:has-text("BACK"), a:has-text("BACK")').first
                            if back_btn.is_visible(timeout=3000):
                                back_btn.click()
                            else:
                                page.go_back()
                            scraper.wait_for_portal_settled(page)
                            page.wait_for_timeout(800)
                        except Exception as e:
                            logger.warning("Could not download GSTR-9 PDF for %s: %s", fy, e)

                # 2. Download GSTR-9C PDF if filed
                pdf_path_9c = ""
                target_pdf_9c = annual_return_dir / f"GSTR-9C_{fy}.pdf"
                if target_pdf_9c.exists() and target_pdf_9c.stat().st_size > 1000:
                    pdf_path_9c = f"downloads/{clean_account}/Annual_Return/GSTR-9C_{fy}.pdf"
                elif status_9c == "Filed":
                    download_9c_btn = page.locator("button, a, [role='button']").filter(
                        has_text=re.compile(r"DOWNLOAD\s*GSTR[- ]*9C\b", re.I)
                    ).first
                    if not download_9c_btn.is_visible(timeout=2000):
                        # Re-search FY
                        fy_select = get_fy_select(page)
                        if fy_select:
                            try:
                                fy_select.select_option(label=fy)
                            except Exception:
                                pass
                            search_btn = page.locator('button:has-text("SEARCH")').first
                            if search_btn.is_visible(timeout=2000):
                                search_btn.click()
                                scraper.wait_for_portal_settled(page)
                                page.wait_for_timeout(1000)
                        download_9c_btn = page.locator("button, a, [role='button']").filter(
                            has_text=re.compile(r"DOWNLOAD\s*GSTR[- ]*9C\b", re.I)
                        ).first

                    if download_9c_btn.is_visible(timeout=2500):
                        emit_progress(
                            progress_callback,
                            phase="downloading",
                            status="processing",
                            message=f"Downloading GSTR-9C PDF details for FY {fy}...",
                        )
                        try:
                            download_9c_btn.click()
                            scraper.wait_for_portal_settled(page)
                            page.wait_for_timeout(1000)

                            pdf_9c_btn = page.locator(
                                'button:has-text("DOWNLOAD GSTR-9C DETAILS (PDF)"), '
                                'button:has-text("DETAILS (PDF)"), '
                                'button:has-text("(PDF)")'
                            ).first
                            if pdf_9c_btn.is_visible(timeout=6000):
                                with page.expect_download(timeout=25000) as dl_info:
                                    pdf_9c_btn.click()
                                dl = dl_info.value
                                dl.save_as(str(target_pdf_9c))
                                if target_pdf_9c.exists() and target_pdf_9c.stat().st_size > 1000:
                                    pdf_path_9c = f"downloads/{clean_account}/Annual_Return/GSTR-9C_{fy}.pdf"
                                    summary["pdfs_downloaded"] += 1

                            back_btn = page.locator('button:has-text("BACK"), a:has-text("BACK")').first
                            if back_btn.is_visible(timeout=3000):
                                back_btn.click()
                            else:
                                page.go_back()
                            scraper.wait_for_portal_settled(page)
                            page.wait_for_timeout(800)
                        except Exception as e:
                            logger.warning("Could not download GSTR-9C PDF for %s: %s", fy, e)

                # Persist both returns to SQLite database
                with gst_dashboard.connect_database() as conn:
                    for r_type, st, dd, p_path in [
                        ("GSTR-9", status_9, due_date_9, pdf_path_9),
                        ("GSTR-9C", status_9c, due_date_9c, pdf_path_9c),
                    ]:
                        fname = os.path.basename(p_path) if p_path else ""
                        conn.execute(
                            """INSERT INTO annual_returns (
                                account_id, financial_year, return_type, status, due_date, pdf_path, filename, checked_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            ON CONFLICT(account_id, financial_year, return_type) DO UPDATE SET
                                status = excluded.status,
                                due_date = excluded.due_date,
                                pdf_path = CASE WHEN excluded.pdf_path != '' THEN excluded.pdf_path ELSE annual_returns.pdf_path END,
                                filename = CASE WHEN excluded.filename != '' THEN excluded.filename ELSE annual_returns.filename END,
                                checked_at = excluded.checked_at""",
                            (
                                clean_account,
                                fy,
                                r_type,
                                st,
                                dd,
                                p_path,
                                fname,
                                gst_dashboard.utc_now(),
                            ),
                        )
                    conn.commit()

                summary["financial_years"].append({
                    "financial_year": fy,
                    "gstr9_status": status_9,
                    "gstr9_due_date": due_date_9,
                    "gstr9_pdf": pdf_path_9,
                    "gstr9c_status": status_9c,
                    "gstr9c_due_date": due_date_9c,
                    "gstr9c_pdf": pdf_path_9c,
                })

            emit_progress(
                progress_callback,
                phase="syncing",
                status="processing",
                total_cases=total_years,
                processed_cases=total_years,
                message="Finalizing local disk sync for Annual Returns...",
            )
            with gst_dashboard.connect_database() as conn:
                gst_dashboard.sync_annual_returns_from_disk(conn, clean_account)
                conn.commit()

        finally:
            try:
                context.close()
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass

    return summary


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="GST Annual Return Crawler")
    parser.add_argument("--account", default="SRS_Imp17", help="GST Account identifier")
    args = parser.parse_args()

    result = crawl_annual_returns(args.account, progress_callback=lambda evt: print(f"[{evt.get('phase')}] {evt.get('message')}"))
    print("\nCrawl Result:", result)

