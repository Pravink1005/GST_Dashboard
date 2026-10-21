# ISSUES_DETAIL.md

Detailed observation log of issues and unexpected behaviors encountered during the extraction run.

---

### Issue ID: ISSUE-01
- **Time:** 2026-10-20 13:12:00 - 13:15:00 IST
- **Where:** Account `SRS_Imp17` (masked: `SRS_***`), `main.py`, function `open_login_page()`, initial navigation step before login.
- **What the program was doing right before it:** Navigated to public homepage `https://www.gst.gov.in` and attempted to click the Login button (`a[href*='/services/login'], a:has-text('Login')`).
- **What happened:** The click timed out after 30,000 ms on each attempt because an informational banner modal dialog on the GST homepage intercepted pointer events.
  - Exact log output:
    ```text
    Locator.click: Timeout 30000ms exceeded.
    Call log:
      - waiting for locator("a[href*='/services/login'], a:has-text('Login')").first
        - locator resolved to <a target="_self" class="button" href="//services.gst.gov.in/services/login"> Login</a>
      - attempting click action
        - <div role="dialog" id="lbnrPopup" aria-modal="true" aria-label="GST Updates" class="lbnr-popup is-open">…</div> from <div class="content-wrapper">…</div> subtree intercepts pointer events
        - retrying click action
    ```
- **What was expected instead:** The Login link to be clicked directly without pointer event interception by the `#lbnrPopup` dialog, or navigation to proceed directly to the login URL.
- **How often:** Repeated across all 3 retry attempts during `open_login_page()`.
- **Effect:** Delayed login page arrival by approximately 90 seconds (3 timeouts). Navigation eventually completed via the fallback direct navigation branch.
- **Severity:** Medium. The run was not halted because fallback direct navigation succeeded once cookies were set, but each attempt stalled for the full 30-second timeout.
- **Facts proven by evidence vs suspicion:**
  - *Proven by evidence:* Playwright log lines prove `#lbnrPopup` was open and intercepted pointer events on `a:has-text('Login')` for 30s across attempts 1, 2, and 3. Fallback direct navigation then succeeded, automated CAPTCHA solved on attempt 1, and 25 portal rows were collected.
  - *Suspicion:* None.

---

