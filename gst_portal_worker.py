"""Background runner for account-scoped live GST portal checks."""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import HTTPException


_job_lock = threading.Lock()
import queue

_ACTIVE_STATUSES = {
    "queued",
    "waiting_login",
    "waiting_for_captcha",
    "navigating",
    "scanning",
    "processing",
}


class CaptchaAction:
    def __init__(self, action_type: str, payload: Any = None):
        self.action_type = action_type  # "solve" | "reload"
        self.payload = payload
        self.event = threading.Event()
        self.response: dict[str, Any] = {}

    def complete(self, response: dict[str, Any]):
        self.response = response
        self.event.set()

    def wait(self, timeout: float = 15.0) -> bool:
        return self.event.wait(timeout)


class CaptchaSession:
    def __init__(self, job_id: str, image_b64: str, timeout_seconds: int = 180):
        self.job_id = job_id
        self.image_b64 = image_b64
        self.timeout_seconds = timeout_seconds
        self.start_time = time.time()
        self.action_queue: queue.Queue[CaptchaAction] = queue.Queue()
        self.is_active = True
        self.last_error = ""

    @property
    def seconds_remaining(self) -> int:
        elapsed = time.time() - self.start_time
        return max(0, int(self.timeout_seconds - elapsed))

    @property
    def is_expired(self) -> bool:
        return self.seconds_remaining <= 0


_captcha_session_lock = threading.Lock()
_active_captcha_session: CaptchaSession | None = None


def register_captcha_session(
    job_id: str,
    image_b64: str,
    timeout_seconds: int = 180,
) -> CaptchaSession:
    global _active_captcha_session
    with _captcha_session_lock:
        _active_captcha_session = CaptchaSession(job_id, image_b64, timeout_seconds)
        return _active_captcha_session


def get_active_captcha_session(job_id: str | None = None) -> CaptchaSession | None:
    with _captcha_session_lock:
        if _active_captcha_session is None:
            return None
        if not _active_captcha_session.is_active or _active_captcha_session.is_expired:
            return None
        if job_id and _active_captcha_session.job_id and _active_captcha_session.job_id != job_id:
            return None
        return _active_captcha_session


def update_captcha_session_image(image_b64: str, error: str = "") -> None:
    with _captcha_session_lock:
        if _active_captcha_session and _active_captcha_session.is_active:
            _active_captcha_session.image_b64 = image_b64
            _active_captcha_session.last_error = error


def clear_captcha_session(job_id: str | None = None) -> None:
    global _active_captcha_session
    with _captcha_session_lock:
        if _active_captcha_session is None:
            return
        if job_id is None or not _active_captcha_session.job_id or _active_captcha_session.job_id == job_id:
            _active_captcha_session.is_active = False
            _active_captcha_session = None


def get_pending_captcha_action(timeout: float = 1.0) -> CaptchaAction | None:
    with _captcha_session_lock:
        session = _active_captcha_session
    if session is None or not session.is_active or session.is_expired:
        return None
    try:
        return session.action_queue.get(timeout=timeout)
    except queue.Empty:
        return None


def submit_captcha_solution(job_id: str, solution: str, timeout: float = 15.0) -> dict[str, Any]:
    session = get_active_captcha_session(job_id)
    if session is None:
        raise HTTPException(
            status_code=400,
            detail="No active CAPTCHA verification is currently waiting for input.",
        )
    action = CaptchaAction("solve", payload=solution)
    session.action_queue.put(action)
    finished = action.wait(timeout=timeout)
    if not finished:
        raise HTTPException(
            status_code=504,
            detail="Timed out waiting for portal login to process CAPTCHA.",
        )
    return action.response


def request_captcha_reload(job_id: str, timeout: float = 10.0) -> dict[str, Any]:
    session = get_active_captcha_session(job_id)
    if session is None:
        raise HTTPException(
            status_code=400,
            detail="No active CAPTCHA verification is currently waiting for reload.",
        )
    action = CaptchaAction("reload")
    session.action_queue.put(action)
    finished = action.wait(timeout=timeout)
    if not finished:
        raise HTTPException(
            status_code=504,
            detail="Timed out waiting for portal to reload CAPTCHA.",
        )
    return action.response


def missing_case_folder_identities(scraper, known_notice_rows):
    missing = set()
    for row in known_notice_rows:
        notice_id = row["notice_id"]
        case_type = row["case_type"]
        case_folder = Path(
            scraper.account_type_root(
                case_type,
                scraper.notice_folder_name(notice_id, case_type),
            )
        )
        if not case_folder.is_absolute():
            case_folder = Path(scraper.BASE_DIR) / case_folder
        if not case_folder.is_dir():
            missing.add((notice_id, case_type))
    return missing


def _build_failed_case_message(result: dict[str, Any]) -> str:
    failed_ids = result.get("failed_notice_ids", []) or []
    ordered_ids = []
    seen = set()
    for failed_id in failed_ids:
        if failed_id in seen:
            continue
        seen.add(failed_id)
        ordered_ids.append(str(failed_id))

    message = (
        f"Processed {int(result.get('new_ids', 0))} new ID(s); "
        f"{int(result.get('failed_cases', 0))} case(s) need review."
    )
    if ordered_ids:
        message += " Manual review: " + "; ".join(ordered_ids)[:1200]
    return message


def _write_job(
    job_id: str,
    database_path=None,
    **values: Any,
) -> None:
    import gst_dashboard

    allowed = {
        "status",
        "phase",
        "message",
        "total_ids",
        "new_ids",
        "retry_cases",
        "processed_cases",
        "total_cases",
        "failed_cases",
        "pages_read",
        "notices_seen",
        "current_notice_id",
        "est_seconds_left",
        "finished_at",
    }
    updates = {key: value for key, value in values.items() if key in allowed}
    updates["updated_at"] = gst_dashboard.utc_now()
    if not updates:
        return
    assignments = ", ".join(f"{column} = ?" for column in updates)
    with gst_dashboard.connect_database(database_path or gst_dashboard.DATABASE_PATH) as connection:
        connection.execute(
            f"UPDATE portal_jobs SET {assignments} WHERE job_id = ?",
            [*updates.values(), job_id],
        )


def _report_progress(
    job_id: str,
    event: dict[str, Any],
    database_path=None,
) -> None:
    phase = str(event.get("phase") or "running")
    status = phase if phase in _ACTIVE_STATUSES else "processing"
    values = {key: value for key, value in event.items() if key != "phase"}
    for source, target in (
        ("processed", "processed_cases"),
        ("failed", "failed_cases"),
    ):
        if source in values:
            values[target] = values.pop(source)
    _write_job(
        job_id,
        database_path=database_path,
        status=status,
        phase=phase,
        **values,
    )


def _finish_job(
    job_id: str,
    status: str,
    message: str,
    *,
    result: dict[str, Any] | None = None,
    database_path=None,
) -> None:
    import gst_dashboard

    values = {
        "status": status,
        "phase": "complete" if status != "failed" else "failed",
        "message": message,
        "finished_at": gst_dashboard.utc_now(),
        "est_seconds_left": 0,
    }
    if result is not None:
        processed_cases = int(result.get("processed_cases", 0))
        total_cases = int(result.get("total_cases", processed_cases))
        values.update({
            "total_ids": int(result.get("total_ids", 0)),
            "new_ids": int(result.get("new_ids", 0)),
            "retry_cases": int(result.get("retry_cases", 0)),
            "processed_cases": processed_cases,
            "total_cases": total_cases,
            "failed_cases": int(result.get("failed_cases", 0)),
        })
    values["current_notice_id"] = ""
    _write_job(job_id, database_path=database_path, **values)
    clear_captcha_session(job_id)


def _run_portal_job(
    job_id: str,
    account_id: str,
    target_identity: tuple[str, str] | None = None,
    sync_mode: str = "smart",
) -> None:
    start_time = time.time()
    try:
        import main as scraper
        import gst_dashboard

        accounts = scraper.resolve_accounts()
        account = next(
            (
                configured
                for configured in accounts
                if scraper.sanitize_account_name(
                    configured.get("username") or ""
                )
                == account_id
            ),
            None,
        )
        if account is None:
            raise RuntimeError(
                f"Account '{account_id}' is not present in config/accounts.json or environment settings."
            )

        _write_job(
            job_id,
            status="scanning",
            phase="preparing",
            message="Preparing known IDs from saved exports.",
        )
        local_sync = gst_dashboard.sync_local_exports()
        if local_sync["status"] == "incomplete":
            selected_account_errors = [
                error
                for error in local_sync.get("errors", [])
                if error.startswith(f"{account_id}:")
                or error.startswith(f"{account_id} files:")
            ]
            if selected_account_errors:
                raise RuntimeError(
                    "Could not safely load this account's existing IDs: "
                    + "; ".join(selected_account_errors)
                )

        scraper.set_active_account(account)
        with gst_dashboard.connect_database() as connection:
            known_notice_rows = connection.execute(
                """SELECT DISTINCT notice_id, case_type, case_status FROM notices
                   WHERE account_id = ?""",
                (account_id,),
            ).fetchall()
        known_notice_ids = {row["notice_id"] for row in known_notice_rows}
        known_notice_identities = {
            (row["notice_id"], row["case_type"])
            for row in known_notice_rows
        }
        known_status_by_identity = {
            (row["notice_id"], row["case_type"]): (row["case_status"] or "").strip()
            for row in known_notice_rows
        }
        closed_identities = {
            (row["notice_id"], row["case_type"])
            for row in known_notice_rows
            if gst_dashboard.is_case_closed_status(row["case_status"])[0]
        }
        missing_notice_identities = missing_case_folder_identities(
            scraper,
            known_notice_rows,
        )

        if missing_notice_identities:
            _write_job(
                job_id,
                status="scanning",
                phase="preparing",
                message=(
                    f"Found {len(missing_notice_identities)} known case folder(s) "
                    "missing on disk; they will be re-extracted if still on the portal."
                ),
            )

        def progress_cb(event):
            _report_progress(job_id, event)
        progress_cb.job_id = job_id

        result = scraper.run_single_account(
            known_notice_ids=known_notice_ids,
            progress_callback=progress_cb,
            known_notice_identities=known_notice_identities,
            missing_notice_identities=missing_notice_identities,
            target_identity=target_identity,
            sync_mode=sync_mode,
            known_status_by_identity=known_status_by_identity,
            closed_identities=closed_identities,
        )

        sync_result = gst_dashboard.sync_local_exports()
        if sync_result["status"] == "incomplete":
            selected_account_errors = [
                error
                for error in sync_result.get("errors", [])
                if error.startswith(f"{account_id}:")
                or error.startswith(f"{account_id} files:")
            ]
            if selected_account_errors:
                raise RuntimeError(
                    "Extraction finished, but local results could not be indexed: "
                    + "; ".join(selected_account_errors)
                )

        new_ids = int(result.get("new_ids", 0))
        new_pdfs_count = int(result.get("new_pdfs_count", 0))
        new_pdf_files = result.get("new_pdf_files", [])
        status_changes: list[dict] = sync_result.get("status_changes", []) or result.get("status_changes", [])
        date_changes: list[dict] = sync_result.get("date_changes", []) or result.get("date_changes", [])
        retry_cases = int(result.get("retry_cases", 0))
        failed_cases = int(result.get("failed_cases", 0))
        processed_cases = int(result.get("processed_cases", 0))
        new_notice_items: list[dict[str, Any]] = []

        if target_identity is not None and not failed_cases:
            status = "completed"
            target_label = (
                f"{target_identity[0]} | {target_identity[1]}"
                if target_identity[1]
                else target_identity[0]
            )
            message = f"Re-extracted {target_label}."
            try:
                with gst_dashboard.connect_database() as connection:
                    target_row = connection.execute(
                        """SELECT notice_id, case_type, description, issue_date, due_date, case_status
                           FROM notices
                           WHERE account_id = ? AND notice_id = ?""",
                        (account_id, target_identity[0]),
                    ).fetchone()
                    if target_row:
                        new_notice_items = [dict(target_row)]
            except Exception:
                pass
        elif failed_cases:
            status = "completed_with_errors"
            message = _build_failed_case_message(result)
            if retry_cases:
                message += f" Re-extracted {retry_cases} case(s) with missing folders."
        elif processed_cases == 0 and new_ids == 0 and retry_cases == 0 and new_pdfs_count == 0:
            status = "no_new_ids"
            message = (
                "Deep Sync completed: All active cases are up-to-date (closed cases were skipped)."
                if sync_mode == "deep_sync"
                else "Portal list was read completely. No new Notice/Demand Order IDs found."
            )
        else:
            status = "completed"
            action_desc = "deep-synced" if sync_mode == "deep_sync" else "processed"
            if sync_mode == "deep_sync" and new_pdfs_count > 0:
                doc_lbl = "1 new PDF document" if new_pdfs_count == 1 else f"{new_pdfs_count} new PDF documents"
                unique_cases = len(set(p.get("notice_id") for p in new_pdf_files if p.get("notice_id")))
                up_to_date = max(0, processed_cases - unique_cases)
                if up_to_date > 0:
                    message = f"Deep Sync completed: {processed_cases} cases scanned ({up_to_date} already up to date) · {doc_lbl} downloaded."
                else:
                    message = f"Deep Sync completed: {processed_cases} case(s) scanned · {doc_lbl} downloaded."
            elif new_pdfs_count > 0 and new_ids > 0:
                message = f"Successfully {action_desc} {processed_cases} case(s) ({new_ids} new notices, {new_pdfs_count} new PDFs downloaded)."
            elif new_pdfs_count > 0:
                message = f"Successfully {action_desc} {processed_cases} case(s) ({new_pdfs_count} new PDFs downloaded)."
            else:
                message = f"Successfully {action_desc} {processed_cases} case(s) ({new_ids} new)."
            if retry_cases:
                message += f" Re-extracted {retry_cases} case(s) with missing folders."
            if new_ids > 0:
                try:
                    with gst_dashboard.connect_database() as connection:
                        current_rows = connection.execute(
                            """SELECT notice_id, case_type, description, issue_date, due_date, case_status
                               FROM notices
                               WHERE account_id = ?""",
                            (account_id,),
                        ).fetchall()
                        new_notice_items = [
                            dict(row)
                            for row in current_rows
                            if row["notice_id"] not in known_notice_ids
                        ]
                except Exception:
                    pass

        _finish_job(job_id, status, message, result=result)

        # Automated Email Notification (Gmail)
        try:
            import email_notifier
            email_notifier.notify_job_completion(
                account_name=account.get("name") or account_id,
                account_id=account_id,
                sync_mode=sync_mode,
                status=status,
                message=message,
                processed=processed_cases,
                new_ids=new_ids,
                new_pdfs_count=new_pdfs_count,
                new_pdf_files=new_pdf_files,
                failed_cases=failed_cases,
                target_identity=target_identity,
                new_notices=new_notice_items,
                duration_seconds=time.time() - start_time,
            )
        except Exception:
            pass

        # Send separate urgent email if case statuses or statutory dates changed during Deep Sync
        if sync_mode == "deep_sync" and (status_changes or date_changes):
            acc_status_changes = [c for c in status_changes if not c.get("account_id") or c.get("account_id") == account_id]
            acc_date_changes = [c for c in date_changes if not c.get("account_id") or c.get("account_id") == account_id]
            if acc_status_changes or acc_date_changes:
                try:
                    import email_notifier
                    email_notifier.notify_case_evolution(
                        account_name=account.get("name") or account_id,
                        status_changes=acc_status_changes,
                        date_changes=acc_date_changes,
                    )
                except Exception:
                    pass
    except SystemExit as error:
        message = str(error) or "The scraper exited before completing the portal check."
        _finish_job(job_id, "failed", message)
        try:
            import email_notifier
            email_notifier.notify_job_completion(
                account_name=account_id,
                account_id=account_id,
                sync_mode=sync_mode,
                status="failed",
                message=message,
                target_identity=target_identity,
                duration_seconds=time.time() - start_time if "start_time" in locals() else None,
            )
        except Exception:
            pass
    except Exception as error:
        err_msg = f"Portal check failed: {error}"
        _finish_job(job_id, "failed", err_msg)
        try:
            import email_notifier
            email_notifier.notify_job_completion(
                account_name=account_id,
                account_id=account_id,
                sync_mode=sync_mode,
                status="failed",
                message=err_msg,
                target_identity=target_identity,
                duration_seconds=time.time() - start_time if "start_time" in locals() else None,
            )
        except Exception:
            pass
    finally:
        clear_captcha_session(job_id)
        _job_lock.release()


def start_portal_job(
    account_id: str,
    target_notice_id: str | None = None,
    target_case_type: str | None = None,
    sync_mode: str = "smart",
) -> dict[str, str]:
    import main as scraper
    import gst_dashboard

    valid_modes = {"smart", "deep_sync"}
    mode = sync_mode.strip().lower() if sync_mode else "smart"
    if mode not in valid_modes:
        mode = "smart"

    if (target_notice_id is None) != (target_case_type is None):
        raise HTTPException(
            status_code=422,
            detail="A targeted rerun requires both a notice ID and case type.",
        )
    target_identity = (
        (target_notice_id.strip(), target_case_type.strip())
        if target_notice_id is not None and target_case_type is not None
        else None
    )
    if target_identity is not None and not target_identity[0]:
        raise HTTPException(status_code=422, detail="Choose a valid notice ID.")

    if not _job_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A portal check is already running.")

    try:
        accounts = scraper.resolve_accounts()
        known_account = any(
            scraper.sanitize_account_name(configured.get("username") or "")
            == account_id
            for configured in accounts
        )
        if not known_account:
            raise HTTPException(
                status_code=404,
                detail="Select an account configured for the scraper first.",
            )
        job_id = str(uuid.uuid4())
        now = gst_dashboard.utc_now()
        with gst_dashboard.connect_database() as connection:
            connection.execute(
                """INSERT INTO portal_jobs(
                    job_id, account_id, status, phase, message, started_at, updated_at
                ) VALUES (?, ?, 'queued', 'queued', ?, ?, ?)""",
                (
                    job_id,
                    account_id,
                    "Portal worker is starting.",
                    now,
                    now,
                ),
            )

        thread = threading.Thread(
            target=_run_portal_job,
            args=(job_id, account_id, target_identity, mode),
            name=f"gst-portal-{account_id}",
            daemon=True,
        )
        thread.start()
        return {"job_id": job_id, "status": "queued", "account_id": account_id}
    except Exception:
        _job_lock.release()
        raise


def _run_annual_return_job(
    job_id: str,
    account_id: str,
) -> None:
    try:
        import importlib
        import gst_dashboard
        import annual_return_crawler
        annual_return_crawler = importlib.reload(annual_return_crawler)

        _write_job(
            job_id,
            status="navigating",
            phase="starting",
            message="Launching browser for Annual Returns (GSTR-9 / GSTR-9C)...",
        )

        def ar_progress_cb(event):
            _report_progress(job_id, event)
        ar_progress_cb.job_id = job_id

        result = annual_return_crawler.crawl_annual_returns(
            account_id=account_id,
            progress_callback=ar_progress_cb,
        )

        years_checked = int(result.get("years_checked", 0))
        pdfs_downloaded = int(result.get("pdfs_downloaded", 0))
        gstr9_filed = int(result.get("gstr9_filed", 0))
        gstr9c_filed = int(result.get("gstr9c_filed", 0))

        message = (
            f"Annual Returns check complete: {years_checked} financial year(s) evaluated; "
            f"GSTR-9 Filed: {gstr9_filed}, GSTR-9C Filed: {gstr9c_filed}; "
            f"{pdfs_downloaded} new PDF(s) archived."
        )
        _finish_job(
            job_id,
            status="completed",
            message=message,
            result={
                "total_cases": years_checked,
                "processed_cases": years_checked,
                "new_ids": pdfs_downloaded,
            },
        )
    except SystemExit as error:
        message = str(error) or "The crawler exited before completing."
        _finish_job(job_id, "failed", message)
    except Exception as error:
        err_msg = f"Annual Return check failed: {error}"
        _finish_job(job_id, "failed", err_msg)
    finally:
        _job_lock.release()


def start_annual_return_job(account_id: str = "") -> dict[str, str]:
    """Initiate a dedicated background job to crawl Annual Returns (GSTR-9 / GSTR-9C)."""
    import main as scraper
    import gst_dashboard

    accounts = scraper.resolve_accounts()
    if not accounts:
        raise HTTPException(
            status_code=400,
            detail="No GST accounts configured in config/accounts.json.",
        )

    clean_id = account_id.strip()
    if not clean_id or clean_id.lower() in ("all", "all accounts"):
        clean_id = scraper.sanitize_account_name(accounts[0].get("username") or "")

    known_account = any(
        scraper.sanitize_account_name(configured.get("username") or "") == clean_id
        for configured in accounts
    )
    if not known_account:
        raise HTTPException(
            status_code=404,
            detail=f"Account '{clean_id}' is not configured in config/accounts.json.",
        )

    if not _job_lock.acquire(blocking=False):
        raise HTTPException(
            status_code=409,
            detail="A portal task is already running. Please wait for it to finish.",
        )

    try:
        job_id = str(uuid.uuid4())
        now = gst_dashboard.utc_now()
        with gst_dashboard.connect_database() as connection:
            connection.execute(
                """INSERT INTO portal_jobs(
                    job_id, account_id, status, phase, message, started_at, updated_at
                ) VALUES (?, ?, 'queued', 'queued', ?, ?, ?)""",
                (
                    job_id,
                    clean_id,
                    f"Annual Return check queued for {clean_id}.",
                    now,
                    now,
                ),
            )

        thread = threading.Thread(
            target=_run_annual_return_job,
            args=(job_id, clean_id),
            name=f"gst-annual-return-{clean_id}",
            daemon=True,
        )
        thread.start()
        return {"job_id": job_id, "status": "queued", "account_id": clean_id}
    except Exception:
        _job_lock.release()
        raise
