"""Playwright browser agent with dedicated persistent profile & blind-vault login autofill."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pulse.config import find_project_root
from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.security.vault import SecretVault
from pulse.tools.registry import ToolRegistry, ToolSpec

_EXTRACT_DOM_JS = """() => {
  const els = Array.from(document.querySelectorAll(
    'a, button, input, textarea, select, [role="button"], [role="link"], [role="textbox"]'
  ));
  const out = [];
  let idx = 1;
  for (const el of els) {
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    const style = window.getComputedStyle(el);
    if (style.visibility === 'hidden' || style.display === 'none') continue;
    const tag = el.tagName.toLowerCase();
    const type = el.getAttribute('type') || '';
    const text = (
      el.innerText ||
      el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') ||
      el.getAttribute('name') ||
      ''
    ).replace(/\\s+/g, ' ').trim().slice(0, 70);
    if (!text && tag !== 'input' && tag !== 'textarea') continue;
    el.setAttribute('data-pulse-idx', String(idx));
    out.push({idx, tag, type, text});
    idx += 1;
    if (out.length >= 45) break;
  }
  const bodyText = (document.body ? document.body.innerText : '')
    .replace(/\\s+/g, ' ').trim().slice(0, 1200);
  return {title: document.title || '', url: window.location.href, elements: out, preview: bodyText};
}"""


def domain_matches_site(current_url: str, target_site: str) -> bool:
    """Ensure current page host genuinely belongs to target_site (anti-phishing guard)."""
    host = (urlparse(current_url).hostname or "").lower()
    cleaned = target_site.strip().lower()
    if "://" in cleaned:
        cleaned = (urlparse(cleaned).hostname or "").lower()
    cleaned = cleaned.split("/")[0].split(":")[0]
    if not host or not cleaned:
        return False
    return host == cleaned or host.endswith(f".{cleaned}")


def format_dom_snapshot(data: dict[str, Any]) -> str:
    """Format interactive browser DOM elements and preview cleanly."""
    url = str(data.get("url", ""))
    title = str(data.get("title", ""))
    elements = data.get("elements", [])
    preview = str(data.get("preview", ""))

    lines = [f"Title: {title}", f"URL: {url}", "Interactive Elements:"]
    for el in elements:
        tag = el.get("tag", "")
        etype = f"[{el['type']}]" if el.get("type") else ""
        label = el.get("text", "")
        lines.append(f"  [{el['idx']}] {tag}{etype}: \"{label}\"")
    if preview:
        lines.append(f"\nPage Text Preview:\n{preview}")
    body = "\n".join(lines)
    return f'<UNTRUSTED_WEB_DATA source="browser">\n{body}\n</UNTRUSTED_WEB_DATA>'


class BrowserSessionManager:
    """Lazily manages a dedicated Pulse Chrome/Edge Playwright profile on demand."""

    def __init__(self, profile_dir: Path | None = None) -> None:
        root = find_project_root()
        self.profile_dir = profile_dir or (root / "data" / "browser_profile")
        self._pw: Any = None
        self._context: Any = None
        self._page: Any = None

    async def get_page(self) -> Any:
        """Start dedicated persistent Chrome/Edge profile if closed, and return active page."""
        if self._page is not None and not self._page.is_closed():
            return self._page

        from playwright.async_api import async_playwright

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        if self._pw is None:
            self._pw = await async_playwright().start()

        if self._context is None:
            launch_err: Exception | None = None
            for channel in ("chrome", "msedge", None):
                try:
                    kwargs: dict[str, Any] = {
                        "user_data_dir": str(self.profile_dir),
                        "headless": False,
                        "viewport": {"width": 1280, "height": 800},
                    }
                    if channel is not None:
                        kwargs["channel"] = channel
                    self._context = await self._pw.chromium.launch_persistent_context(**kwargs)
                    break
                except Exception as exc:
                    launch_err = exc
                    continue
            if self._context is None:
                raise RuntimeError(
                    f"Could not launch Chrome/Edge/Chromium for Pulse browser: {launch_err}"
                )

        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        return self._page

    async def close(self) -> str:
        """Close browser context cleanly to free RAM."""
        if self._context is not None:
            await self._context.close()
            self._context = None
            self._page = None
        if self._pw is not None:
            await self._pw.stop()
            self._pw = None
        return "Closed Pulse browser session."


def register_browser_tools(
    registry: ToolRegistry,
    policy: PolicyEngine,
    vault: SecretVault,
    manager: BrowserSessionManager | None = None,
) -> BrowserSessionManager:
    """Register browser_navigate, snapshot, click, type, fill_login, and close."""
    mgr = manager or BrowserSessionManager()

    async def snapshot_current(page: Any) -> str:
        data = await page.evaluate(_EXTRACT_DOM_JS)
        return format_dom_snapshot(data)

    async def handle_navigate(args: dict[str, Any]) -> str:
        url = str(args["url"]).strip()
        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        err = policy.validate_external_url(url)
        if err is not None:
            raise ValueError(err)
        page = await mgr.get_page()
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        await page.wait_for_timeout(400)
        return await snapshot_current(page)

    async def handle_snapshot(_args: dict[str, Any]) -> str:
        page = await mgr.get_page()
        return await snapshot_current(page)

    async def handle_click(args: dict[str, Any]) -> str:
        target = str(args["target"]).strip()
        page = await mgr.get_page()
        if target.isdigit():
            loc = page.locator(f'[data-pulse-idx="{target}"]').first
            await loc.click(timeout=6000)
        else:
            await page.get_by_text(target, exact=False).first.click(timeout=6000)
        await page.wait_for_timeout(500)
        return await snapshot_current(page)

    async def handle_type(args: dict[str, Any]) -> str:
        target = str(args["target"]).strip()
        text = str(args["text"])
        submit = bool(args.get("submit", False))
        page = await mgr.get_page()
        loc = (
            page.locator(f'[data-pulse-idx="{target}"]').first
            if target.isdigit()
            else page.get_by_placeholder(target, exact=False).first
        )
        await loc.fill(text, timeout=6000)
        if submit:
            await loc.press("Enter")
            await page.wait_for_timeout(600)
        return await snapshot_current(page)

    async def handle_fill_login(args: dict[str, Any]) -> str:
        site = str(args["site"]).strip()
        submit = bool(args.get("submit", False))
        page = await mgr.get_page()
        current_url = str(page.url)
        if not domain_matches_site(current_url, site):
            raise PermissionError(
                f"Phishing guard blocked login fill: current page '{current_url}' "
                f"does not match '{site}'."
            )

        creds = vault.get_login(site)
        if creds is None:
            raise KeyError(
                f"No saved login found for '{site}'. Add it with: pulse vault add-login {site}"
            )
        username, password = creds

        user_sel = (
            'input[type="email"], input[name*="user" i], input[name*="email" i], '
            'input[autocomplete="username"], input[type="text"]'
        )
        pass_sel = 'input[type="password"]'

        filled_parts: list[str] = []
        user_loc = page.locator(user_sel).first
        if await user_loc.count() > 0:
            await user_loc.fill(username, timeout=4000)
            filled_parts.append("username")

        pass_loc = page.locator(pass_sel).first
        if await pass_loc.count() > 0:
            await pass_loc.fill(password, timeout=4000)
            filled_parts.append("password")
            if submit:
                await pass_loc.press("Enter")
                await page.wait_for_timeout(700)

        if not filled_parts:
            return (
                f"No login inputs visible on {current_url}. "
                "Navigate to the sign-in form (or handle CAPTCHA/2FA manually) and retry."
            )
        return (
            f"Filled {' & '.join(filled_parts)} for '{site}' locally (secrets never sent to LLM). "
            "If a CAPTCHA or OTP appears, please complete it manually."
        )

    async def handle_close(_args: dict[str, Any]) -> str:
        return await mgr.close()

    def read_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only browser snapshot",
        )

    def nav_cls(args: dict[str, Any]) -> PolicyDecision:
        url = str(args.get("url", "")).strip()
        if url and not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        err = policy.validate_external_url(url)
        if err is not None:
            return PolicyDecision(
                tier=ActionTier.TIER_3_BLOCKED,
                allowed=False,
                requires_approval=False,
                reason=err,
            )
        return policy.classify_system_action("open browser page")

    def mutate_cls(_args: dict[str, Any]) -> PolicyDecision:
        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=policy.config.confirm_all_system_actions,
            reason="browser interaction requires confirmation",
        )

    def login_cls(args: dict[str, Any]) -> PolicyDecision:
        site = str(args.get("site", ""))
        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=True,  # ALWAYS confirm credential injection!
            reason=f"blind credential autofill for '{site}'",
        )

    registry.register(
        ToolSpec(
            name="browser_navigate",
            description="Open a URL in Pulse's dedicated browser and return numbered elements.",
            parameters={
                "type": "object",
                "properties": {"url": {"type": "string", "description": "Website URL."}},
                "required": ["url"],
            },
            handler=handle_navigate,
            classifier=nav_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_snapshot",
            description="Inspect browser page URL, text preview, and numbered elements.",
            parameters={"type": "object", "properties": {}},
            handler=handle_snapshot,
            classifier=read_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_click",
            description="Click a browser element by [index] number or visible text.",
            parameters={
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Element index (e.g. '3') or visible text.",
                    },
                },
                "required": ["target"],
            },
            handler=handle_click,
            classifier=mutate_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_type",
            description="Fill text into a browser input by [index] number or placeholder.",
            parameters={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Element index or placeholder."},
                    "text": {"type": "string", "description": "Text to enter."},
                    "submit": {"type": "boolean", "description": "Press Enter after typing."},
                },
                "required": ["target", "text"],
            },
            handler=handle_type,
            classifier=mutate_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_fill_login",
            description=(
                "Blind-fill saved username & password for a site from local Windows Credential "
                "Vault (password never exposed to AI; always prompts user confirmation)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "site": {
                        "type": "string",
                        "description": "Site domain/name (e.g. github.com).",
                    },
                    "submit": {"type": "boolean", "description": "Press Enter after filling."},
                },
                "required": ["site"],
            },
            handler=handle_fill_login,
            classifier=login_cls,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_close",
            description="Close Pulse's dedicated browser window to free memory.",
            parameters={"type": "object", "properties": {}},
            handler=handle_close,
            classifier=read_cls,
        )
    )
    return mgr
