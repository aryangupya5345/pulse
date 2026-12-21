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
    """Open WhatsApp Desktop chat reliably using zero-clipboard Unicode typing."""
    import uiautomation as auto

    from pulse.tools.ui_automation import _send_unicode_keys

    digits = "".join(ch for ch in recipient if ch.isdigit())
    if len(digits) >= 8:
        encoded = urllib.parse.quote(message)
        os.startfile(f"whatsapp://send?phone={digits}&text={encoded}")
        with auto.UIAutomationInitializerInThread():
            win = auto.WindowControl(searchDepth=1, SubName="WhatsApp")
            if win.Exists(8, 0.4):
                win.SetFocus()
                time.sleep(0.8)
                auto.SendKeys("{Enter}")
                return (
                    f"Sent WhatsApp draft to {recipient}. "
                    "Use screen_verify to confirm it appeared in the chat."
                )
        return (
            f"Opened WhatsApp draft for {recipient} "
            "(window still loading; inspect with screen_inspect)."
        )

    os.startfile("whatsapp:")
    with auto.UIAutomationInitializerInThread():
        win = auto.WindowControl(searchDepth=1, SubName="WhatsApp")
        if not win.Exists(8, 0.4):
            raise RuntimeError(
                "WhatsApp Desktop window not found. Use screen_inspect or open WhatsApp Web."
            )
        win.SetFocus()
        time.sleep(1.0)
        auto.SendKeys("{Ctrl}f", waitTime=0.35)
        time.sleep(0.25)
        _send_unicode_keys(recipient, press_enter=False)
        time.sleep(1.1)
        # Select first search result cleanly instead of pressing Enter inside the search box.
        auto.SendKeys("{Down}", waitTime=0.2)
        auto.SendKeys("{Enter}", waitTime=0.6)
        time.sleep(0.45)
        _send_unicode_keys(message, press_enter=True)
        return (
            f"Typed & submitted WhatsApp message to '{recipient}'. "
            "Call screen_verify to confirm it actually appeared in the chat."
        )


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
