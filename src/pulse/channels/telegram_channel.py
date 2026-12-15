"""Outbound long-polling Telegram bot channel with strict user allowlist & inline approvals."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from typing import Any

import httpx
from rich.console import Console

from pulse.core.agent import PulseEngine
from pulse.security.policy import ActionTier


class TelegramBotChannel:
    """Secure remote control channel over Telegram Bot API (zero open ports)."""

    def __init__(
        self,
        engine: PulseEngine,
        token: str,
        allowed_user_ids: list[int] | None = None,
        console: Console | None = None,
    ) -> None:
        self.engine = engine
        self._token = token.strip()
        self._base = f"https://api.telegram.org/bot{self._token}"
        ids = (
            allowed_user_ids
            if allowed_user_ids is not None
            else engine.settings.telegram.allowed_user_ids
        )
        self.allowed_ids: set[int] = set(ids)
        env_ids = os.getenv("PULSE_TELEGRAM_USER_IDS", "")
        for part in env_ids.split(","):
            if part.strip().isdigit():
                self.allowed_ids.add(int(part.strip()))
        self.console = console or Console()
        self._pending_approvals: dict[str, asyncio.Future[bool]] = {}
        self._offset = 0

    async def _api_post(self, method: str, payload: dict[str, Any], timeout_s: float = 15.0) -> Any:
        resp = await self.engine.http_client.post(
            f"{self._base}/{method}",
            json=payload,
            timeout=httpx.Timeout(timeout_s),
        )
        resp.raise_for_status()
        data = resp.json()
        return data.get("result")

    async def send_text(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """Send a text message (split safely if > 3900 chars)."""
        cleaned = text.strip() or "(empty response)"
        payload: dict[str, Any] = {"chat_id": chat_id, "text": cleaned[:3900]}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        res = await self._api_post("sendMessage", payload)
        return res if isinstance(res, dict) else None

    async def process_update(self, update: dict[str, Any]) -> None:
        """Handle a single Telegram update (message or inline approval callback)."""
        if "callback_query" in update:
            await self._handle_callback(update["callback_query"])
            return

        msg = update.get("message")
        if not isinstance(msg, dict):
            return
        sender = msg.get("from", {})
        user_id = int(sender.get("id", 0)) if isinstance(sender, dict) else 0
        chat = msg.get("chat", {})
        chat_id = int(chat.get("id", user_id)) if isinstance(chat, dict) else user_id
        text = str(msg.get("text", "")).strip()

        if not self.allowed_ids or user_id not in self.allowed_ids:
            await self.send_text(
                chat_id,
                f"Unauthorized user ({user_id}). On your PC run:\n"
                f"pulse telegram-allow {user_id}",
            )
            return

        if not text:
            await self.send_text(chat_id, "Send a text command or question for Pulse.")
            return

        if text.lower() in {"/start", "/help"}:
            await self.send_text(
                chat_id,
                "Pulse Remote connected. Send any question, web search, or PC task.",
            )
            return

        loop = asyncio.get_running_loop()

        async def tg_approval_cb(
            tool_name: str, reason: str, _tier: ActionTier, args: dict[str, Any]
        ) -> bool:
            aid = uuid.uuid4().hex[:10]
            fut: asyncio.Future[bool] = loop.create_future()
            self._pending_approvals[aid] = fut
            args_txt = json.dumps(args, ensure_ascii=False)[:180]
            markup = {
                "inline_keyboard": [
                    [
                        {"text": "Approve", "callback_data": f"approve:{aid}"},
                        {"text": "Deny", "callback_data": f"deny:{aid}"},
                    ]
                ]
            }
            await self.send_text(
                chat_id,
                f"Confirm {tool_name} ({reason})?\n{args_txt}",
                reply_markup=markup,
            )
            try:
                timeout = float(self.engine.policy.config.limits.approval_timeout_seconds)
                return await asyncio.wait_for(fut, timeout=timeout)
            except TimeoutError:
                return False
            finally:
                self._pending_approvals.pop(aid, None)

        try:
            resp = await self.engine.run_turn(
                text,
                session_id=f"tg_{chat_id}",
                channel="telegram",
                approval_cb=tg_approval_cb,
            )
            await self.send_text(chat_id, resp.reply)
        except Exception as exc:
            await self.send_text(chat_id, f"Error: {exc}")

    async def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb.get("id", ""))
        sender = cb.get("from", {})
        user_id = int(sender.get("id", 0)) if isinstance(sender, dict) else 0
        data = str(cb.get("data", ""))

        if user_id not in self.allowed_ids:
            await self._api_post(
                "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Denied"}
            )
            return

        if ":" in data:
            action, aid = data.split(":", 1)
            fut = self._pending_approvals.get(aid)
            if fut is not None and not fut.done():
                approved = action == "approve"
                fut.set_result(approved)
                await self._api_post(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": cb_id,
                        "text": "Approved" if approved else "Denied",
                    },
                )
                return

        await self._api_post("answerCallbackQuery", {"callback_query_id": cb_id, "text": "Expired"})

    async def run_polling(self) -> None:
        """Poll Telegram updates continuously without exposing any inbound port."""
        poll_s = self.engine.settings.telegram.poll_timeout_seconds
        self.console.print(
            f"[cyan]Pulse Telegram polling started[/cyan] (allowed_ids={sorted(self.allowed_ids)})"
        )
        tasks: set[asyncio.Task[None]] = set()
        while True:
            try:
                updates = await self._api_post(
                    "getUpdates",
                    {"offset": self._offset, "timeout": poll_s},
                    timeout_s=float(poll_s) + 10.0,
                )
                if isinstance(updates, list):
                    for upd in updates:
                        if not isinstance(upd, dict):
                            continue
                        uid = int(upd.get("update_id", 0))
                        self._offset = max(self._offset, uid + 1)
                        t = asyncio.create_task(self.process_update(upd))
                        tasks.add(t)
                        t.add_done_callback(tasks.discard)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.console.print(f"[yellow]Telegram poll retry:[/yellow] {exc}")
                await asyncio.sleep(3.0)
