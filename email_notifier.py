"""Email notification service for GST extraction jobs.

Sends automated summary alerts via Gmail SMTP upon completion of:
1. ⚡ Check portal (Routine incremental checks)
2. 🔄 Deep Sync (Comprehensive lifecycle audits)
3. 🔍 Quick Lookup (Targeted single-case extracts)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import smtplib
import ssl
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

logger = logging.getLogger("email_notifier")

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config" / "notifications.json"


def load_notification_config() -> dict[str, Any]:
    """Load email configuration from config/notifications.json with env fallbacks."""
    config: dict[str, Any] = {
        "enabled": False,
        "smtp_host": os.getenv("SMTP_HOST", "smtp.gmail.com"),
        "smtp_port": int(os.getenv("SMTP_PORT", "587")),
        "use_tls": True,
        "sender_email": os.getenv("GMAIL_SENDER", ""),
        "sender_password": os.getenv("GMAIL_APP_PASSWORD", ""),
        "sender_name": "GST Legal Intelligence",
        "recipient_emails": [],
        "notify_on_new_notices": True,
        "notify_on_new_orders": True,
        "notify_on_status_change": True,
        "notify_on_routine_checks": True,
        "dashboard_url": os.getenv("GST_DASHBOARD_URL", "http://127.0.0.1:8765"),
    }

    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user_cfg = json.load(f)
                if isinstance(user_cfg, dict):
                    config.update(user_cfg)
        except Exception as exc:
            logger.warning("Could not read %s: %s", CONFIG_PATH, exc)

    recipients = config.get("recipient_emails")
    if isinstance(recipients, str):
        config["recipient_emails"] = [
            r.strip() for r in recipients.split(",") if r.strip()
        ]
    elif not isinstance(recipients, list):
        config["recipient_emails"] = []

    pwd = str(config.get("sender_password") or "").replace(" ", "").strip()
    config["sender_password"] = pwd

    sender = str(config.get("sender_email") or "").strip()
    if not sender or not pwd or not config["recipient_emails"]:
        config["enabled"] = False
    elif "enabled" not in config:
        config["enabled"] = True

    return config


def calculate_statutory_badge(issue_date_str: str, case_status: str) -> str:
    """Return a plain-language deadline badge for email reporting."""
    status_lower = (case_status or "").lower()
    if not issue_date_str:
        return "Date to be confirmed"

    try:
        parts = [int(p) for p in issue_date_str.split("/") if p.isdigit()]
        if len(parts) == 3:
            dt = datetime(parts[2], parts[1], parts[0])
            today = datetime.now()
            days_since = (today - dt).days

            if any(term in status_lower for term in ("order", "demand", "drc-07")):
                days_left = 90 - days_since
                if days_left > 0:
                    return f"⚖️ Appeal: {days_left}d left (Sec 107)"
                return f"⚠️ Appeal: Expired {abs(days_left)}d ago (Sec 107)"
            if any(term in status_lower for term in ("drop", "closed", "withdrawn")):
                return "✓ Concluded (Proceedings dropped)"

            days_left = 30 - days_since
            if days_left > 0:
                return f"⏳ Reply due: {days_left}d left (30d statutory)"
            return f"🔴 Reply overdue by {abs(days_left)}d"
    except Exception:
        pass
    return "Statutory timeline active"


def calculate_date_change_badge(old_date_str: str, new_date_str: str, date_type: str = "due_date") -> str:
    """Calculate the statutory impact badge for a date movement."""
    try:
        new_parts = [int(p) for p in new_date_str.split("/") if p.isdigit()]
        if len(new_parts) == 3:
            new_dt = datetime(new_parts[2], new_parts[1], new_parts[0])
            today = datetime.now()
            days_left = (new_dt - today).days

            old_parts = [int(p) for p in (old_date_str or "").split("/") if p.isdigit()]
            if len(old_parts) == 3:
                old_dt = datetime(old_parts[2], old_parts[1], old_parts[0])
                delta_days = (new_dt - old_dt).days
                if delta_days > 0:
                    return f"⏳ +{delta_days}d Ext. ({days_left}d left)"
                elif delta_days < 0:
                    return f"⚠️ Advanced by {abs(delta_days)}d ({days_left}d left)"

            if "order" in date_type.lower():
                days_since_order = (today - new_dt).days
                appeal_left = 90 - days_since_order
                if appeal_left > 0:
                    return f"⚖️ Sec 107 Appeal: {appeal_left}d left"
                return "⚠️ Sec 107 Appeal: Expired"

            if days_left > 0:
                return f"⏳ {days_left}d remaining"
            elif days_left == 0:
                return "🔴 Due today"
            else:
                return f"🔴 Overdue by {abs(days_left)}d"
    except Exception:
        pass
    return "📅 Statutory timeline active"


def get_case_total_pdfs(notice_id: str) -> int | None:
    """Return the total number of PDFs currently indexed in SQLite for this notice."""
    if not notice_id or notice_id == "-":
        return None
    db_path = BASE_DIR / "Data" / "dashboard.sqlite3"
    if not db_path.is_file():
        return None
    try:
        import sqlite3
        with sqlite3.connect(str(db_path)) as conn:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM documents WHERE notice_id = ? AND lower(filename) LIKE '%.pdf'",
                (notice_id,),
            )
            row = cur.fetchone()
            return int(row[0]) if row and row[0] is not None else None
    except Exception:
        return None


def build_email_html(
    account_name: str,
    operation_title: str,
    headline: str,
    status_summary: str,
    items: list[dict[str, Any]],
    duration_str: str,
    dashboard_url: str,
    is_alert: bool = False,
    is_error: bool = False,
    new_pdf_files: list[dict[str, Any]] | None = None,
) -> str:
    """Construct a clean, professional responsive HTML email."""
    header_color = "#dc2626" if is_error else ("#1e3a8a" if not is_alert else "#b91c1c")
    badge_bg = "#fee2e2" if is_alert or is_error else "#eff6ff"
    badge_text = "#991b1b" if is_alert or is_error else "#1e40af"

    rows_html = ""
    if items:
        rows_tr = []
        for itm in items:
            nid = itm.get("notice_id", "-")
            ctype = itm.get("case_type", "-")
            idate = itm.get("issue_date", "-")
            cstat = itm.get("case_status", "-")
            badge = calculate_statutory_badge(idate, cstat)
            rows_tr.append(f"""
            <tr style="border-bottom: 1px solid #e2e8f0; font-size: 13px;">
              <td style="padding: 10px 12px; font-weight: bold; font-family: monospace; color: #0f172a;">{nid}</td>
              <td style="padding: 10px 12px; color: #334155;">{ctype}</td>
              <td style="padding: 10px 12px; color: #475569;">{idate}</td>
              <td style="padding: 10px 12px; color: #0f172a; font-weight: 500;">{cstat}</td>
              <td style="padding: 10px 12px; font-weight: 600; color: #1e3a8a;">{badge}</td>
            </tr>
            """)
        rows_html = f"""
        <div style="margin-top: 20px; overflow-x: auto;">
          <table style="width: 100%; border-collapse: collapse; text-align: left; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 6px;">
            <thead>
              <tr style="background: #f8fafc; border-bottom: 2px solid #cbd5e1; font-size: 12px; color: #475569; text-transform: uppercase;">
                <th style="padding: 10px 12px;">Notice / Order ID</th>
                <th style="padding: 10px 12px;">Category</th>
                <th style="padding: 10px 12px;">Issued</th>
                <th style="padding: 10px 12px;">Portal Status</th>
                <th style="padding: 10px 12px;">Statutory Deadline</th>
              </tr>
            </thead>
            <tbody>
              {''.join(rows_tr)}
            </tbody>
          </table>
        </div>
        """

    pdfs_html = ""
    if new_pdf_files:
        case_new_counts: dict[str, int] = {}
        for p in new_pdf_files:
            nid = str(p.get("notice_id") or "-")
            case_new_counts[nid] = case_new_counts.get(nid, 0) + 1

        pdfs_tr = []
        for p_item in new_pdf_files:
            p_nid = str(p_item.get("notice_id") or "-")
            p_sec = p_item.get("section", "-")
            p_file = p_item.get("filename", "-")
            total_pdfs = get_case_total_pdfs(p_nid)
            new_for_case = case_new_counts.get(p_nid, 1)
            if total_pdfs is not None:
                prev_for_case = max(0, total_pdfs - new_for_case)
                if prev_for_case > 0:
                    badge_detail = f"{prev_for_case} previous + {new_for_case} new"
                else:
                    badge_detail = f"{new_for_case} new"
                total_badge = (
                    f"{total_pdfs} in case <span style=\"font-size: 11px; color: #16a34a; font-weight: normal;\">({badge_detail})</span>"
                )
            else:
                total_badge = f"{new_for_case} new"
            pdfs_tr.append(f"""
            <tr style="border-bottom: 1px solid #e2e8f0; font-size: 13px;">
              <td style="padding: 9px 12px; font-weight: bold; font-family: monospace; color: #0f172a;">{p_nid}</td>
              <td style="padding: 9px 12px; color: #0284c7; font-weight: 600;">{p_sec}</td>
              <td style="padding: 9px 12px; color: #334155; font-family: monospace;">{p_file}</td>
              <td style="padding: 9px 12px; color: #0f172a; font-weight: 600; white-space: nowrap;">{total_badge}</td>
            </tr>
            """)
        count_lbl = f"{len(new_pdf_files)} File" if len(new_pdf_files) == 1 else f"{len(new_pdf_files)} Files"
        pdfs_html = f"""
        <div style="margin-top: 22px;">
          <div style="font-size: 13px; font-weight: 700; color: #0284c7; text-transform: uppercase; margin-bottom: 8px;">
            📥 What's New This Sync ({count_lbl})
          </div>
          <table style="width: 100%; border-collapse: collapse; text-align: left; background: #ffffff; border: 1px solid #cbd5e1; border-radius: 6px;">
            <thead>
              <tr style="background: #f8fafc; border-bottom: 2px solid #cbd5e1; font-size: 12px; color: #475569; text-transform: uppercase;">
                <th style="padding: 8px 12px;">Case / Notice ID</th>
                <th style="padding: 8px 12px;">Tab / Section</th>
                <th style="padding: 8px 12px;">Downloaded File Name</th>
                <th style="padding: 8px 12px;">Total in Case</th>
              </tr>
            </thead>
            <tbody>
              {''.join(pdfs_tr)}
            </tbody>
          </table>
          <div style="margin-top: 10px; font-size: 12px; color: #475569; background: #f8fafc; border: 1px dashed #cbd5e1; border-radius: 6px; padding: 10px 14px; line-height: 1.5;">
            ℹ️ <strong>Note on Dashboard Counts:</strong> The dashboard displays the complete case folder (all previously existing documents + fresh downloads). The table above only lists the <strong>{len(new_pdf_files)} fresh file(s)</strong> downloaded during this specific sync.
          </div>
        </div>
        """

    now_str = datetime.now().strftime("%d-%b-%Y %H:%M:%S")

    html = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f1f5f9; margin: 0; padding: 24px; color: #1e293b;">
  <div style="max-width: 680px; margin: 0 auto; background: #ffffff; border-radius: 8px; border: 1px solid #e2e8f0; overflow: hidden; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
    
    <!-- Top Header Banner -->
    <div style="background: {header_color}; padding: 18px 24px; color: #ffffff;">
      <div style="font-size: 11px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; opacity: 0.9;">GST Legal Proceedings Intelligence</div>
      <div style="font-size: 20px; font-weight: 700; margin-top: 4px;">{operation_title}</div>
    </div>

    <!-- Main Content Area -->
    <div style="padding: 24px;">
      
      <div style="display: inline-block; background: {badge_bg}; color: {badge_text}; padding: 4px 10px; border-radius: 4px; font-size: 12px; font-weight: 700; margin-bottom: 14px;">
        {account_name}
      </div>

      <h2 style="margin: 0 0 10px 0; font-size: 17px; color: #0f172a;">{headline}</h2>
      <p style="margin: 0 0 16px 0; font-size: 14px; line-height: 1.5; color: #334155;">{status_summary}</p>

      {rows_html}
      {pdfs_html}

      <!-- Metadata Box -->
      <div style="margin-top: 24px; padding: 12px 16px; background: #f8fafc; border-radius: 6px; border: 1px solid #e2e8f0; font-size: 12.5px; color: #64748b;">
        <div><strong>Checked at:</strong> {now_str} &nbsp;|&nbsp; <strong>Duration:</strong> {duration_str}</div>
      </div>

      <!-- Action Button -->
      <div style="margin-top: 24px; text-align: center;">
        <a href="{dashboard_url}" style="display: inline-block; background: #1e40af; color: #ffffff; text-decoration: none; padding: 11px 24px; font-size: 14px; font-weight: 600; border-radius: 6px; box-shadow: 0 2px 4px rgba(0,0,0,0.1);">
          Open Local Dashboard
        </a>
      </div>

    </div>

    <!-- Footer -->
    <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 14px 24px; font-size: 11.5px; color: #94a3b8; text-align: center;">
      This is an automated legal compliance alert from your local GST Extractor system.<br>
      Confidential Taxpayer Data — For internal professional use only.
    </div>
  </div>
</body>
</html>"""
    return html


def build_email_text(
    account_name: str,
    operation_title: str,
    headline: str,
    status_summary: str,
    items: list[dict[str, Any]],
    duration_str: str,
    dashboard_url: str,
    new_pdf_files: list[dict[str, Any]] | None = None,
) -> str:
    """Construct clean plain text fallback."""
    now_str = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    lines = [
        f"GST Legal Proceedings Intelligence — {operation_title}",
        "=" * 60,
        f"Account:  {account_name}",
        f"Checked:  {now_str} ({duration_str})",
        f"Status:   {headline}",
        f"Details:  {status_summary}",
        "",
    ]
    if items:
        lines.append("Detected Documents / Cases:")
        lines.append("-" * 60)
        for itm in items:
            nid = itm.get("notice_id", "-")
            ctype = itm.get("case_type", "-")
            idate = itm.get("issue_date", "-")
            cstat = itm.get("case_status", "-")
            badge = calculate_statutory_badge(idate, cstat)
            lines.append(f"• ID:       {nid}")
            lines.append(f"  Type:     {ctype}")
            lines.append(f"  Issued:   {idate}")
            lines.append(f"  Status:   {cstat}")
            lines.append(f"  Deadline: {badge}")
            lines.append("")
    if new_pdf_files:
        case_new_counts: dict[str, int] = {}
        for p in new_pdf_files:
            nid = str(p.get("notice_id") or "-")
            case_new_counts[nid] = case_new_counts.get(nid, 0) + 1

        count_lbl = f"{len(new_pdf_files)} File" if len(new_pdf_files) == 1 else f"{len(new_pdf_files)} Files"
        lines.append(f"📥 What's New This Sync ({count_lbl}):")
        lines.append("-" * 60)
        for p_item in new_pdf_files:
            p_nid = str(p_item.get("notice_id") or "-")
            p_sec = p_item.get("section", "-")
            p_file = p_item.get("filename", "-")
            total_pdfs = get_case_total_pdfs(p_nid)
            new_for_case = case_new_counts.get(p_nid, 1)
            if total_pdfs is not None:
                prev_for_case = max(0, total_pdfs - new_for_case)
                if prev_for_case > 0:
                    badge_detail = f"{prev_for_case} previous + {new_for_case} new"
                else:
                    badge_detail = f"{new_for_case} new"
                tot_str = f" | Total in Case: {total_pdfs} ({badge_detail})"
            else:
                tot_str = f" | New files: {new_for_case}"
            lines.append(f"• Case: {p_nid} | Section: {p_sec} | File: {p_file}{tot_str}")
        lines.append("")
        lines.append("Note: Dashboard displays all cumulative PDFs for each case. This list highlights only fresh files downloaded during this sync.")
        lines.append("")
    lines.append(f"Open Dashboard: {dashboard_url}")
    return "\n".join(lines)


def send_email(
    subject: str,
    html_content: str,
    text_content: str,
    config: dict[str, Any] | None = None,
) -> bool:
    """Send an email using SMTP credentials from config."""
    cfg = config or load_notification_config()
    if not cfg.get("enabled"):
        logger.info("Email notifications disabled in config.")
        return False

    sender = cfg["sender_email"]
    password = cfg["sender_password"]
    recipients = cfg["recipient_emails"]
    host = cfg.get("smtp_host", "smtp.gmail.com")
    port = int(cfg.get("smtp_port", 587))
    sender_name = cfg.get("sender_name", "GST Legal Intelligence")

    if not sender or not password or not recipients:
        logger.warning("Missing email credentials or recipients.")
        return False

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = f"{sender_name} <{sender}>"
    msg["To"] = ", ".join(recipients)

    msg.attach(MIMEText(text_content, "plain", "utf-8"))
    msg.attach(MIMEText(html_content, "html", "utf-8"))

    try:
        context = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=20) as server:
            if cfg.get("use_tls", True):
                server.starttls(context=context)
            server.login(sender, password)
            server.sendmail(sender, recipients, msg.as_string())
        logger.info("Successfully sent email alert to %s", recipients)
        return True
    except Exception as exc:
        logger.error("Failed to send email alert: %s", exc)
        return False


def notify_job_completion(
    account_name: str,
    account_id: str,
    sync_mode: str,
    status: str,
    message: str,
    result: dict[str, Any] | None = None,
    target_identity: tuple[str, str] | None = None,
    new_notices: list[dict[str, Any]] | None = None,
    duration_seconds: float | None = None,
    new_pdfs_count: int | None = None,
    new_pdf_files: list[dict[str, Any]] | None = None,
    **kwargs: Any,
) -> bool:
    """High-level dispatcher invoked by gst_portal_worker upon job completion."""
    cfg = load_notification_config()
    if not cfg.get("enabled"):
        return False

    res = result or {}
    new_ids = int(res.get("new_ids", kwargs.get("new_ids", 0)))
    if new_pdfs_count is None:
        new_pdfs_count = int(res.get("new_pdfs_count", kwargs.get("new_pdfs_count", 0)))
    if new_pdf_files is None:
        new_pdf_files = res.get("new_pdf_files") or kwargs.get("new_pdf_files") or []
    failed_cases = int(res.get("failed_cases", kwargs.get("failed_cases", 0)))
    processed = int(res.get("processed_cases", kwargs.get("processed", 0)))

    duration_str = f"{int(duration_seconds)}s" if duration_seconds is not None else "Completed"
    dash_url = cfg.get("dashboard_url", "http://127.0.0.1:8765")
    items = new_notices or []

    # 1. Quick Lookup Mode
    if target_identity is not None:
        target_nid, target_type = target_identity
        op_title = "🔍 Quick Lookup Report"
        if status == "completed":
            headline = f"Successfully Extracted Notice: {target_nid}"
            subject = f"🔍 [GST Quick Lookup] Extracted {target_nid} — {account_name}"
            is_alert = False
            is_error = False
        else:
            headline = f"Lookup Warning for {target_nid}"
            subject = f"⚠️ [GST Quick Lookup] Attention Required: {target_nid} — {account_name}"
            is_alert = True
            is_error = (status == "failed")
        return send_email(
            subject=subject,
            html_content=build_email_html(
                account_name=account_name,
                operation_title=op_title,
                headline=headline,
                status_summary=message,
                items=items,
                duration_str=duration_str,
                dashboard_url=dash_url,
                is_alert=is_alert,
                is_error=is_error,
                new_pdf_files=new_pdf_files,
            ),
            text_content=build_email_text(
                account_name=account_name,
                operation_title=op_title,
                headline=headline,
                status_summary=message,
                items=items,
                duration_str=duration_str,
                dashboard_url=dash_url,
                new_pdf_files=new_pdf_files,
            ),
            config=cfg,
        )

    # 2. Deep Sync Mode
    if sync_mode == "deep_sync":
        op_title = "🔄 Deep Sync Report"
        if new_pdfs_count > 0:
            doc_str = "1 New PDF Downloaded" if new_pdfs_count == 1 else f"{new_pdfs_count} New PDFs Downloaded"
            headline = f"Deep Sync Complete: {doc_str} ({processed} cases scanned)"
            subject = f"🔄 [GST Deep Sync] {doc_str} ({processed} Cases Scanned) — {account_name}"
            is_alert = True
            is_error = False
        elif status == "no_new_ids" or (new_ids == 0 and failed_cases == 0 and new_pdfs_count == 0):
            if not cfg.get("notify_on_routine_checks", True):
                return False
            headline = "All Active Cases Are Up to Date"
            subject = f"✅ [GST Deep Sync] All Cases Up to Date — {account_name}"
            is_alert = False
            is_error = False
        elif failed_cases > 0:
            headline = f"Deep Sync Completed with {failed_cases} Item(s) Needing Review"
            subject = f"⚠️ [GST Deep Sync] Manual Review Needed — {account_name}"
            is_alert = True
            is_error = False
        else:
            headline = f"Deep Sync Successfully Processed {processed} Case(s)"
            subject = f"🔄 [GST Deep Sync] {processed} Case(s) Checked — {account_name}"
            is_alert = False
            is_error = False

        return send_email(
            subject=subject,
            html_content=build_email_html(
                account_name=account_name,
                operation_title=op_title,
                headline=headline,
                status_summary=message,
                items=items,
                duration_str=duration_str,
                dashboard_url=dash_url,
                is_alert=is_alert,
                is_error=is_error,
                new_pdf_files=new_pdf_files,
            ),
            text_content=build_email_text(
                account_name=account_name,
                operation_title=op_title,
                headline=headline,
                status_summary=message,
                items=items,
                duration_str=duration_str,
                dashboard_url=dash_url,
                new_pdf_files=new_pdf_files,
            ),
            config=cfg,
        )

    # 3. Smart Portal Check (⚡ Check portal)
    op_title = "⚡ Portal Check Report"
    if new_ids > 0 or new_pdfs_count > 0:
        if new_ids > 0 and new_pdfs_count > 0:
            headline = f"Action Required: {new_ids} New Notice(s) Detected & {new_pdfs_count} PDF(s) Downloaded"
            subject = f"🚨 [GST Alert] {new_ids} New Notice(s), {new_pdfs_count} New PDF(s) — {account_name}"
        elif new_ids > 0:
            headline = f"Action Required: {new_ids} New Statutory Document(s) Detected"
            subject = f"🚨 [GST Alert] {new_ids} New Notice(s) Detected — {account_name}"
        else:
            headline = f"Updated: {new_pdfs_count} New PDF Document(s) Downloaded"
            subject = f"📥 [GST Update] {new_pdfs_count} New PDF(s) Downloaded — {account_name}"
        is_alert = True
        is_error = False
    elif status == "failed":
        headline = "Portal Check Could Not Complete"
        subject = f"🚨 [GST Error] Portal Check Interrupted — {account_name}"
        is_alert = True
        is_error = True
    else:
        if not cfg.get("notify_on_routine_checks", True):
            return False
        headline = "All Clear — No New Notices or Orders Issued"
        subject = f"✅ [GST All-Clear] No New Notices — {account_name}"
        is_alert = False
        is_error = False

    return send_email(
        subject=subject,
        html_content=build_email_html(
            account_name=account_name,
            operation_title=op_title,
            headline=headline,
            status_summary=message,
            items=items,
            duration_str=duration_str,
            dashboard_url=dash_url,
            is_alert=is_alert,
            is_error=is_error,
            new_pdf_files=new_pdf_files,
        ),
        text_content=build_email_text(
            account_name=account_name,
            operation_title=op_title,
            headline=headline,
            status_summary=message,
            items=items,
            duration_str=duration_str,
            dashboard_url=dash_url,
            new_pdf_files=new_pdf_files,
        ),
        config=cfg,
    )



def notify_case_evolution(
    account_name: str,
    status_changes: list[dict] | None = None,
    date_changes: list[dict] | None = None,
    dashboard_url: str = "http://127.0.0.1:8765",
    config: dict | None = None,
) -> bool:
    """Send an urgent alert email when case statuses or statutory dates change during Deep Sync."""
    cfg = config or load_notification_config()
    if not cfg.get("enabled"):
        return False
    if not cfg.get("notify_on_status_change", True):
        return False

    st_list = status_changes or []
    dt_list = date_changes or []
    if not st_list and not dt_list:
        return False

    dash_url = cfg.get("dashboard_url", dashboard_url)
    total_updates = len(st_list) + len(dt_list)

    if st_list and dt_list:
        subject = f"⚠️ [GST Case Evolution] {len(st_list)} Status & {len(dt_list)} Date Change(s) — {account_name}"
    elif st_list:
        subject = f"⚠️ [GST Status Change] {len(st_list)} Case Status Update(s) Detected — {account_name}"
    else:
        subject = f"📅 [GST Date Update] {len(dt_list)} Statutory Date Change(s) Detected — {account_name}"

    now_str = datetime.now().strftime("%d-%b-%Y %H:%M")
    sections_html = []
    text_lines = [
        f"GST Case Evolution & Statutory Update Alert — {account_name}",
        "=" * 60,
        f"Detected: {now_str}",
        f"{total_updates} case evolution update(s) detected during Deep Sync.",
        "",
    ]

    # 1. Status Transitions Section
    if st_list:
        rows_tr = []
        text_lines.append(f"🔴 LEGAL STATUS TRANSITIONS ({len(st_list)} cases):")
        for chg in st_list:
            nid = chg.get("notice_id", "-")
            ctype = chg.get("case_type", "-")
            idate = chg.get("issue_date", "-")
            old_s = chg.get("old_status") or "(blank)"
            new_s = chg.get("new_status", "-")
            badge = calculate_statutory_badge(idate, new_s)
            rows_tr.append(f"""
                <tr style="border-bottom:1px solid #e2e8f0;font-size:13px;">
                  <td style="padding:10px 12px;font-weight:bold;font-family:monospace;color:#0f172a;">{nid}</td>
                  <td style="padding:10px 12px;color:#334155;">{ctype}</td>
                  <td style="padding:10px 12px;color:#dc2626;text-decoration:line-through;">{old_s}</td>
                  <td style="padding:10px 12px;color:#16a34a;font-weight:600;">{new_s}</td>
                  <td style="padding:10px 12px;font-weight:600;color:#1e3a8a;">{badge}</td>
                </tr>""")
            text_lines.append(f"  • {nid} ({ctype})")
            text_lines.append(f"    Status: {old_s} -> {new_s} | Deadline: {badge}")

        sections_html.append(f"""
            <div style="margin-top:16px;">
              <h3 style="margin:0 0 8px;font-size:14px;color:#b91c1c;">
                🔴 Legal Status Transitions ({len(st_list)})
              </h3>
              <table style="width:100%;border-collapse:collapse;text-align:left;background:#fff;border:1px solid #cbd5e1;border-radius:6px;overflow:hidden;">
                <thead>
                  <tr style="background:#f8fafc;border-bottom:2px solid #cbd5e1;font-size:12px;color:#475569;text-transform:uppercase;">
                    <th style="padding:10px 12px;">Notice / Order ID</th>
                    <th style="padding:10px 12px;">Category</th>
                    <th style="padding:10px 12px;">Previous Status</th>
                    <th style="padding:10px 12px;">New Status</th>
                    <th style="padding:10px 12px;">Statutory Deadline</th>
                  </tr>
                </thead>
                <tbody>{''.join(rows_tr)}</tbody>
              </table>
            </div>""")

    # 2. Date Movements Section
    if dt_list:
        rows_tr = []
        text_lines.append("")
        text_lines.append(f"🟡 STATUTORY DATE MOVEMENTS ({len(dt_list)} cases):")
        for chg in dt_list:
            nid = chg.get("notice_id", "-")
            ctype = chg.get("case_type", "-")
            dtype = chg.get("date_type", "Statutory Date")
            old_d = chg.get("old_date") or "(None)"
            new_d = chg.get("new_date", "-")
            badge = calculate_date_change_badge(old_d, new_d, dtype)
            rows_tr.append(f"""
                <tr style="border-bottom:1px solid #e2e8f0;font-size:13px;">
                  <td style="padding:10px 12px;font-weight:bold;font-family:monospace;color:#0f172a;">{nid}</td>
                  <td style="padding:10px 12px;color:#334155;">{dtype}</td>
                  <td style="padding:10px 12px;color:#dc2626;text-decoration:line-through;">{old_d}</td>
                  <td style="padding:10px 12px;color:#16a34a;font-weight:600;">{new_d}</td>
                  <td style="padding:10px 12px;font-weight:600;color:#1e3a8a;">{badge}</td>
                </tr>""")
            text_lines.append(f"  • {nid} ({ctype}) - {dtype}")
            text_lines.append(f"    Date: {old_d} -> {new_d} | Impact: {badge}")

        sections_html.append(f"""
            <div style="margin-top:20px;">
              <h3 style="margin:0 0 8px;font-size:14px;color:#d97706;">
                🟡 Statutory Date Movements & Extensions ({len(dt_list)})
              </h3>
              <table style="width:100%;border-collapse:collapse;text-align:left;background:#fff;border:1px solid #cbd5e1;border-radius:6px;overflow:hidden;">
                <thead>
                  <tr style="background:#f8fafc;border-bottom:2px solid #cbd5e1;font-size:12px;color:#475569;text-transform:uppercase;">
                    <th style="padding:10px 12px;">Notice / Order ID</th>
                    <th style="padding:10px 12px;">Date Category</th>
                    <th style="padding:10px 12px;">Previous Date</th>
                    <th style="padding:10px 12px;">New Portal Date</th>
                    <th style="padding:10px 12px;">Statutory Impact</th>
                  </tr>
                </thead>
                <tbody>{''.join(rows_tr)}</tbody>
              </table>
            </div>""")

    html = f"""<!DOCTYPE html><html><body style="font-family:Arial,sans-serif;background:#f1f5f9;margin:0;padding:20px;">
  <div style="max-width:720px;margin:0 auto;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 2px 8px rgba(0,0,0,.12);">
    <div style="background:#b91c1c;padding:20px 28px;">
      <h2 style="color:#fff;margin:0;font-size:18px;">⚠️ GST Case Evolution & Statutory Update Alert</h2>
      <p style="color:#fecaca;margin:6px 0 0;font-size:13px;">{account_name} &mdash; {now_str}</p>
    </div>
    <div style="padding:24px 28px;">
      <p style="font-size:14px;color:#0f172a;font-weight:600;margin-top:0;">{total_updates} case evolution update(s) detected during Deep Sync. Immediate review recommended.</p>
      {''.join(sections_html)}
      <div style="margin-top:24px;">
        <a href="{dash_url}" style="background:#1e3a8a;color:#fff;padding:10px 20px;border-radius:5px;text-decoration:none;font-size:13px;font-weight:bold;display:inline-block;">Open GST Dashboard</a>
      </div>
    </div>
    <div style="background:#f8fafc;padding:12px 28px;font-size:11px;color:#94a3b8;border-top:1px solid #e2e8f0;">
      Automated legal compliance alert &mdash; Confidential Taxpayer Data.
    </div>
  </div>
</body></html>"""

    text_lines.append("")
    text_lines.append(f"Open Dashboard: {dash_url}")

    return send_email(
        subject=subject,
        html_content=html,
        text_content="\n".join(text_lines),
        config=cfg,
    )


def notify_status_changes(
    account_name: str,
    status_changes: list[dict],
    dashboard_url: str = "http://127.0.0.1:8765",
    config: dict | None = None,
) -> bool:
    """Backward-compatible wrapper for case status change alerts."""
    return notify_case_evolution(
        account_name=account_name,
        status_changes=status_changes,
        date_changes=None,
        dashboard_url=dashboard_url,
        config=config,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test email notification delivery.")
    parser.add_argument("--test", action="store_true", help="Send a test verification email.")
    args = parser.parse_args()

    cfg = load_notification_config()
    print("Email Notifier Status:")
    print(f"  Configuration File: {CONFIG_PATH} (exists: {CONFIG_PATH.exists()})")
    print(f"  Enabled:            {cfg.get('enabled')}")
    print(f"  Sender:             {cfg.get('sender_email')}")
    print(f"  Recipients:         {cfg.get('recipient_emails')}")
    print(f"  SMTP Host:          {cfg.get('smtp_host')}:{cfg.get('smtp_port')}")

    if args.test:
        print("\nSending test verification email...")
        sample_items = [
            {
                "notice_id": "ZD331026009999K",
                "case_type": "Determination Of Tax MFY",
                "issue_date": "16/10/2026",
                "case_status": "Order for creation of demand issued",
            }
        ]
        success = notify_job_completion(
            account_name="Sample Account [Test]",
            account_id="sample_acc",
            sync_mode="smart",
            status="completed",
            message="Test verification run executed via CLI.",
            result={"new_ids": 1, "processed_cases": 1, "failed_cases": 0},
            new_notices=sample_items,
            duration_seconds=15.2,
        )
        if success:
            print(">>> SUCCESS: Test email delivered successfully!")
        else:
            print(">>> FAILURE: Could not deliver test email. Check credentials or network.")

