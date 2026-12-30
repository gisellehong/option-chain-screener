"""Telegram alerts for scheduled option chain fetch outages.

One alert when an outage starts, at most one reminder per New York date while it
lasts, and one recovery message. An unsent message is retried on the next run.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

NY_TZ = ZoneInfo("America/New_York")
MAX_REASON_LENGTH = 300


def load_state(path: Path) -> dict[str, Any]:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def file_time(path: Path) -> str | None:
    """Modification time of the latest-options file, which only a finished fetch rewrites."""
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).astimezone().isoformat(timespec="seconds")
    except OSError:
        return None


def failure_reason(exit_code: int | None, stderr: str, candidate_count: int) -> str | None:
    if exit_code == 0:
        return None if candidate_count > 0 else "抓取完成，但合約數是 0（zero candidates）"
    if "OpenD is not listening" in stderr:
        return "連不到 moomoo OpenD（not listening）"
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    detail = lines[-1][:MAX_REASON_LENGTH] if lines else "沒有錯誤訊息（no error output）"
    return f"抓取程式錯誤（exit code {exit_code}）：{detail}"


def display_time(value: str | None) -> str:
    if not value:
        return "查不到（unknown）"
    try:
        return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M (UTC%z)")
    except ValueError:
        return value


def failure_message(reason: str, session_label: str, state: dict[str, Any], reminder: bool) -> str:
    title = "Option Chain 仍然抓不到資料（Still failing）" if reminder else "Option Chain 抓取失敗（Fetch failed）"
    return "\n".join([
        f"⚠️ {title}",
        f"時段（Session）：{session_label}",
        f"原因（Reason）：{reason}",
        f"開始失敗（Since）：{display_time(state.get('outageStartedAt'))}",
        f"最後有效資料（Last good data）：{display_time(state.get('lastGoodAt'))}",
        "處理方式（Action）：在跑排程的 Mac 打開 moomoo OpenD 並登入。如果已經登入，請檢查 scheduler.err.log。",
    ])


def recovery_message(state: dict[str, Any], now: datetime, candidate_count: int) -> str:
    return "\n".join([
        "✅ Option Chain 已恢復抓取（Recovered）",
        f"中斷期間（Outage）：{display_time(state.get('outageStartedAt'))} → {display_time(now.isoformat())}",
        f"這次抓到（Contracts）：{candidate_count:,} 筆",
        "中斷期間的資料不會自動補抓（No backfill）。",
    ])


def deliver(send: Callable[[str], dict[str, Any]], message: str) -> bool:
    try:
        result = send(message)
        error = None if result.get("sent") else (result.get("error") or "not sent")
    except Exception as exc:  # noqa: BLE001 - alerts must never stop the scheduler
        error = str(exc)
    if error is None:
        return True
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        secret = os.getenv(name)
        if secret:
            error = error.replace(secret, "[redacted]")
    print(f"Fetch alert not sent, will retry on the next run: {error}", file=sys.stderr)
    return False


def process(
    state_path: Path,
    send: Callable[[str], dict[str, Any]],
    *,
    exit_code: int | None,
    stderr: str,
    candidate_count: int,
    session_label: str,
    previous_data_at: str | None,
    now: datetime | None = None,
) -> None:
    """Record one fetch result and send whichever alert is due. Never raises."""
    try:
        now = now or datetime.now().astimezone()
        stamp = now.isoformat(timespec="seconds")
        state = load_state(state_path)
        reason = failure_reason(exit_code, stderr or "", candidate_count)

        if reason is None:
            if state.get("active"):
                state["recoveryPending"] = True
                if deliver(send, recovery_message(state, now, candidate_count)):
                    state = {}
            state["lastGoodAt"] = stamp
            save_state(state_path, state)
            return

        # A failure after an unsent recovery message is a new outage.
        if not state.get("active") or state.get("recoveryPending"):
            state = {
                "active": True,
                "outageStartedAt": stamp,
                "lastGoodAt": state.get("lastGoodAt") or previous_data_at,
                "lastAlertNyDate": None,
            }
        state["lastFailureAt"] = stamp
        state["lastReason"] = reason
        # Saved before sending, so an interrupted run still remembers the outage.
        save_state(state_path, state)

        ny_date = now.astimezone(NY_TZ).date().isoformat()
        last_alert = state.get("lastAlertNyDate")
        if last_alert != ny_date and deliver(
            send, failure_message(reason, session_label, state, reminder=last_alert is not None)
        ):
            state["lastAlertNyDate"] = ny_date
            save_state(state_path, state)
    except Exception as exc:  # noqa: BLE001 - alerts must never stop the scheduler
        print(f"Fetch alert handling failed: {type(exc).__name__}", file=sys.stderr)
