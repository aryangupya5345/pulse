"""Safe Draft -> Confirm -> Send messaging tools (Telegram API & WhatsApp Desktop/URI)."""

from __future__ import annotations

import asyncio
import os
import time
import urllib.parse
from typing import Any

import httpx

from pulse.security.policy import ActionTier, PolicyDecision
from pulse.security.vault import SecretVault
from pulse.tools.registry import ToolRegistry, ToolSpec


def _send_whatsapp_desktop_sync(recipient: str, message: str) -> str:
    """Open WhatsApp Desktop chat via URI or UIA search and send confirmed message."""
    digits = "".join(ch for ch in recipient if ch.isdigit())
    if len(digits) >= 8:
        encoded = urllib.parse.quote(message)
        os.startfile(f"whatsapp://send?phone={digits}&text={encoded}")
        import uiautomation as auto

        time.sleep(2.0)
        with auto.UIAutomationInitializerInThread():
            win = auto.WindowControl(searchDepth=1, SubName="WhatsApp")
            if win.Exists(2, 0.3):
                win.SetFocus()
                auto.SendKeys("{Enter}")
                return f"Sent WhatsApp message to {recipient}."
        return f"Opened WhatsApp draft for {recipient} (press Enter if window is still loading)."

    import uiautomation as auto

    os.startfile("whatsapp:")
    time.sleep(1.5)
    with auto.UIAutomationInitializerInThread():
        win = auto.WindowControl(searchDepth=1, SubName="WhatsApp")
        if not win.Exists(3, 0.3):
            raise RuntimeError(
                "WhatsApp Desktop window not found. Open WhatsApp Web via browser instead."
            )
        win.SetFocus()
        auto.SendKeys("{Ctrl}f", waitTime=0.2)
        auto.SendKeys(recipient, interval=0.02, waitTime=0.6)
        auto.SendKeys("{Enter}", waitTime=0.4)
        auto.SendKeys(message, interval=0.01, waitTime=0.2)
        auto.SendKeys("{Enter}")
        return f"Sent WhatsApp message to '{recipient}'."


def register_messaging_tools(
    registry: ToolRegistry,
    http_client: httpx.AsyncClient,
    vault: SecretVault,
) -> None:
    """Register send_message (ALWAYS requires explicit Draft -> Confirm -> Send)."""

    async def handle_send_message(args: dict[str, Any]) -> str:
        platform = str(args["platform"]).strip().lower()
        recipient = str(args["recipient"]).strip()
        message = str(args["message"]).strip()
        if not message:
            raise ValueError("Message cannot be empty.")

        if platform == "telegram":
            token = vault.get_secret("telegram") or os.getenv("TELEGRAM_BOT_TOKEN")
            if not token:
                raise RuntimeError("Telegram bot token not set (`pulse vault set telegram`).")
            url = f"https://api.telegram.org/bot{token}/sendMessage"
            resp = await http_client.post(
                url,
                json={"chat_id": recipient, "text": message},
                timeout=httpx.Timeout(10.0),
            )
            resp.raise_for_status()
            return f"Sent Telegram message to chat '{recipient}'."

        if platform == "whatsapp":
            return await asyncio.to_thread(_send_whatsapp_desktop_sync, recipient, message)

        raise ValueError(
            f"Unsupported messaging platform '{platform}'. Use 'whatsapp' or 'telegram'."
        )

    def always_confirm_send(args: dict[str, Any]) -> PolicyDecision:
        platform = str(args.get("platform", ""))
        recipient = str(args.get("recipient", ""))
        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=True,  # ALWAYS confirm before sending external messages!
            reason=f"send {platform} message to '{recipient}'",
        )

    registry.register(
        ToolSpec(
            name="send_message",
            description=(
                "Send a WhatsApp or Telegram message "
                "(ALWAYS drafts and asks user confirmation first)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "platform": {
                        "type": "string",
                        "enum": ["whatsapp", "telegram"],
                        "description": "Messaging platform.",
                    },
                    "recipient": {
                        "type": "string",
                        "description": "Contact name, phone with country code, or chat ID.",
                    },
                    "message": {"type": "string", "description": "Exact message text to send."},
                },
                "required": ["platform", "recipient", "message"],
            },
            handler=handle_send_message,
            classifier=always_confirm_send,
        )
    )
