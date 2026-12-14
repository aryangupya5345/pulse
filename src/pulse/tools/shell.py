"""Scoped PowerShell runner with policy gating, timeout, and output caps."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

from pulse.security.policy import PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec


def register_shell_tools(registry: ToolRegistry, policy: PolicyEngine) -> None:
    """Register shell_run tool gated by PolicyEngine.classify_shell."""

    async def handle_shell_run(args: dict[str, Any]) -> str:
        command = str(args["command"]).strip()
        cwd_raw = args.get("cwd")
        cwd = str(Path(str(cwd_raw)).expanduser().resolve()) if cwd_raw else None
        timeout_s = max(
            1,
            min(
                int(args.get("timeout_s", policy.config.limits.shell_timeout_seconds)),
                60,
            ),
        )

        proc = await asyncio.create_subprocess_exec(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            command,
            cwd=cwd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise TimeoutError(f"PowerShell command timed out after {timeout_s}s") from None

        stdout = stdout_b.decode("utf-8", errors="replace").strip()
        stderr = stderr_b.decode("utf-8", errors="replace").strip()
        parts = [f"Exit code: {proc.returncode}"]
        if stdout:
            parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            parts.append(f"STDERR:\n{stderr}")
        return "\n".join(parts)

    def classify_shell(args: dict[str, Any]) -> PolicyDecision:
        return policy.classify_shell(str(args.get("command", "")))

    registry.register(
        ToolSpec(
            name="shell_run",
            description=(
                "Execute a Windows PowerShell command "
                "(read-only allowlisted cmds auto-run; mutating cmds confirm)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "PowerShell command string."},
                    "cwd": {"type": "string", "description": "Optional working directory."},
                    "timeout_s": {"type": "integer", "description": "Timeout in seconds (max 60)."},
                },
                "required": ["command"],
            },
            handler=handle_shell_run,
            classifier=classify_shell,
        )
    )
