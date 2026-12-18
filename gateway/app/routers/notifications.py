"""Ustawienia alertów o kończących się oknach limitów: połączenie z Telegramem, reguły, historia."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from .. import alerts, db, notify
from ..config import get_settings as app_settings
from ..deps import current_user
from ..security import decrypt_secret, encrypt_secret, key_hint
from .subscriptions import present

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


class RuleIn(BaseModel):
    enabled:       bool = True
    leads_min:     list[int] = Field(min_length=1, max_length=4)
    min_remaining: float = Field(ge=0, le=100)

    @field_validator("leads_min")
    @classmethod
    def _leads(cls, v: list[int]) -> list[int]:
        if any(m < 5 or m > 14 * 1440 for m in v):
            raise ValueError("progi od 5 minut do 14 dni")
        return sorted(set(v), reverse=True)


class SettingsIn(BaseModel):
    enabled:    bool | None = None
    rules:      dict[str, RuleIn] | None = None
    quiet_from: int | None = Field(default=None, ge=0, le=23)
    quiet_to:   int | None = Field(default=None, ge=0, le=23)


class TelegramIn(BaseModel):
    token: str = Field(min_length=20, max_length=200, pattern=r"^\d+:[A-Za-z0-9_-]+$")


async def _row(user_id) -> dict | None:
    row = await db.pool().fetchrow("SELECT * FROM gw_notify_settings WHERE user_id = $1", user_id)
    return dict(row) if row else None


async def _token(user_id) -> tuple[str, dict]:
    row = await _row(user_id)
    token = decrypt_secret(row["telegram_token_enc"]) if row and row["telegram_token_enc"] else None
    if not token:
        raise HTTPException(409, "Najpierw podłącz bota Telegram (token od @BotFather)")
    return token, row


def _view(row: dict | None) -> dict:
    row = row or {}
    return {
        "enabled": row.get("enabled", True),
        "telegram": {
            "token_hint": row.get("telegram_token_hint"),
            "bot": row.get("telegram_bot"),
            "chat_connected": bool(row.get("telegram_chat_id")),
            "chat_name": row.get("telegram_chat_name"),
        },
        "rules": alerts.merge_rules(row.get("rules")),
        "default_rules": alerts.DEFAULT_RULES,
        "quiet_from": row.get("quiet_from", 23),
        "quiet_to": row.get("quiet_to", 7),
    }


@router.get("")
async def get_settings(user: dict = Depends(current_user)):
    return _view(await _row(user["id"]))


@router.put("")
async def update_settings(body: SettingsIn, user: dict = Depends(current_user)):
    rules = None
    if body.rules is not None:
        unknown = set(body.rules) - set(alerts.DEFAULT_RULES)
        if unknown:
            raise HTTPException(422, f"Nieznane klasy okien: {', '.join(sorted(unknown))}")
        rules = json.dumps({k: v.model_dump() for k, v in body.rules.items()})
    await db.pool().execute(
        """
        INSERT INTO gw_notify_settings (user_id, enabled, rules, quiet_from, quiet_to)
        VALUES ($1, COALESCE($2, TRUE), COALESCE($3::jsonb, '{}'), COALESCE($4, 23), COALESCE($5, 7))
        ON CONFLICT (user_id) DO UPDATE SET
            enabled    = COALESCE($2, gw_notify_settings.enabled),
            rules      = COALESCE($3::jsonb, gw_notify_settings.rules),
            quiet_from = COALESCE($4, gw_notify_settings.quiet_from),
            quiet_to   = COALESCE($5, gw_notify_settings.quiet_to),
            updated_at = NOW()
        """,
        user["id"], body.enabled, rules, body.quiet_from, body.quiet_to,
    )
    return _view(await _row(user["id"]))


@router.put("/telegram")
async def set_telegram(body: TelegramIn, user: dict = Depends(current_user)):
    """Zapisuje token bota (zaszyfrowany). Czat łączy się osobno: /start do bota → detect."""
    token = body.token.strip()
    try:
        bot = await notify.bot_name(token)
    except notify.NotifyError as exc:
        raise HTTPException(422, f"Token odrzucony przez Telegram: {exc}") from None
    await db.pool().execute(
        """
        INSERT INTO gw_notify_settings (user_id, telegram_token_enc, telegram_token_hint, telegram_bot)
        VALUES ($1, $2, $3, $4)
        ON CONFLICT (user_id) DO UPDATE SET
            telegram_token_enc = EXCLUDED.telegram_token_enc, telegram_token_hint = EXCLUDED.telegram_token_hint,
            telegram_bot = EXCLUDED.telegram_bot, telegram_chat_id = NULL, telegram_chat_name = NULL,
            updated_at = NOW()
        """,
        user["id"], encrypt_secret(token), key_hint(token), bot,
    )
    return _view(await _row(user["id"]))


@router.post("/telegram/detect")
async def detect_chat(user: dict = Depends(current_user)):
    token, _ = await _token(user["id"])
    try:
        chat = await notify.detect_chat(token)
        await notify.send(token, chat["chat_id"], "✅ <b>AIGateway-X</b> połączony. Tu będą przychodzić ostrzeżenia "
                                                  "o kończących się oknach limitów abonamentów.")
    except notify.NotifyError as exc:
        raise HTTPException(422, str(exc)) from None
    await db.pool().execute(
        """UPDATE gw_notify_settings SET telegram_chat_id = $2, telegram_chat_name = $3, updated_at = NOW()
           WHERE user_id = $1""",
        user["id"], chat["chat_id"], chat["name"],
    )
    return _view(await _row(user["id"]))


@router.delete("/telegram", status_code=204)
async def disconnect_telegram(user: dict = Depends(current_user)):
    await db.pool().execute(
        """UPDATE gw_notify_settings SET telegram_token_enc = NULL, telegram_token_hint = NULL, telegram_bot = NULL,
           telegram_chat_id = NULL, telegram_chat_name = NULL, updated_at = NOW() WHERE user_id = $1""",
        user["id"],
    )


@router.post("/test")
async def send_test(user: dict = Depends(current_user)):
    """Próbny alert z prawdziwych danych: okno, któremu najbliżej do resetu (albo przykład, gdy brak odczytów)."""
    token, row = await _token(user["id"])
    if not row["telegram_chat_id"]:
        raise HTTPException(409, "Najpierw połącz czat: wyślij /start do bota i kliknij „Wykryj czat”")
    now = datetime.now(timezone.utc)
    rows = await db.pool().fetch("SELECT * FROM gw_subscription_usage WHERE user_id = $1", user["id"])
    candidates = []
    for r in rows:
        acc = present(dict(r), now)
        for w in acc["windows"]:
            if w["state"] == "active" and w["resets_at"]:
                resets_at = datetime.fromisoformat(w["resets_at"])
                candidates.append({
                    "account_key": acc["key"], "account_label": acc["label"], "product": acc["product"],
                    "window_id": w["id"], "window_label": w["label"], "remaining_percent": w["remaining_percent"],
                    "resets_at": resets_at, "minutes_left": (resets_at - now).total_seconds() / 60,
                    "observed_age_s": acc["age_seconds"],
                })
    alert = min(candidates, key=lambda c: c["minutes_left"]) if candidates else {
        "account_label": "Przykładowy abonament", "product": "claude", "window_label": "5 godzin",
        "remaining_percent": 62.0, "resets_at": now + timedelta(minutes=55), "minutes_left": 55, "observed_age_s": 0,
    }
    tasks = alerts.pick_tasks(await alerts.load_tasks(user["id"]), alert["product"], alert["minutes_left"])
    text = "🧪 <i>Wiadomość próbna</i>\n\n" + alerts.build_message(alert, tasks, app_settings().gateway_public_url)
    try:
        await notify.send(token, row["telegram_chat_id"], text)
    except notify.NotifyError as exc:
        raise HTTPException(502, str(exc)) from None
    return {"sent": True}


@router.get("/alerts")
async def alert_history(limit: int = Query(50, ge=1, le=500), user: dict = Depends(current_user)):
    """Historia wysłanych alertów; progi jednego powiadomienia zwinięte do jednego wpisu."""
    rows = await db.pool().fetch(
        """
        SELECT a.account_key, a.window_id, a.cycle, MIN(a.lead_min) AS lead_min, MAX(a.remaining_percent) AS remaining_percent,
               MAX(a.resets_at) AS resets_at, MAX(a.sent_at) AS sent_at, MAX(a.status) AS status, MAX(a.error) AS error,
               MAX(u.label) AS account_label
          FROM gw_limit_alerts a
          LEFT JOIN gw_subscription_usage u ON u.user_id = a.user_id AND u.account_key = a.account_key
         WHERE a.user_id = $1
         GROUP BY a.account_key, a.window_id, a.cycle, date_trunc('minute', a.sent_at)
         ORDER BY MAX(a.sent_at) DESC LIMIT $2
        """,
        user["id"], limit,
    )
    return [
        {**dict(r), "cycle": r["cycle"].isoformat(), "sent_at": r["sent_at"].isoformat(),
         "resets_at": r["resets_at"].isoformat() if r["resets_at"] else None}
        for r in rows
    ]
