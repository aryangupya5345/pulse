"""Native Windows system control: volume, brightness, media, theme, lock, radios, power."""

from __future__ import annotations

import asyncio
import ctypes
import subprocess
import time
from typing import Any, ClassVar

from pulse.security.policy import ActionTier, PolicyDecision, PolicyEngine
from pulse.tools.registry import ToolRegistry, ToolSpec

_SENSITIVE_ACTIONS = frozenset(
    {
        "sleep",
        "restart",
        "shutdown",
        "wifi_on",
        "wifi_off",
        "bluetooth_on",
        "bluetooth_off",
    }
)

_ALL_ACTIONS = (
    "volume_get",
    "volume_set",
    "volume_up",
    "volume_down",
    "volume_mute",
    "volume_unmute",
    "volume_toggle_mute",
    "brightness_get",
    "brightness_set",
    "brightness_up",
    "brightness_down",
    "media_play_pause",
    "media_next",
    "media_prev",
    "media_stop",
    "theme_get",
    "theme_dark",
    "theme_light",
    "lock",
    "sleep",
    "restart",
    "shutdown",
    "cancel_shutdown",
    "wifi_status",
    "wifi_on",
    "wifi_off",
    "bluetooth_status",
    "bluetooth_on",
    "bluetooth_off",
)

_MEDIA_VKS: dict[str, int] = {
    "media_play_pause": 0xB3,
    "media_next": 0xB0,
    "media_prev": 0xB1,
    "media_stop": 0xB2,
}

_PERSONALIZE_KEY = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def clamp_percent(value: int | float) -> int:
    """Clamp percentage values strictly to [0, 100]."""
    return max(0, min(100, round(float(value))))


def classify_system_control(action: str) -> PolicyDecision:
    """Classify system_control actions: instant for safe settings, confirm for power/radios."""
    act = action.strip().lower()
    if act not in _ALL_ACTIONS:
        return PolicyDecision(
            tier=ActionTier.TIER_3_BLOCKED,
            allowed=False,
            requires_approval=False,
            reason=f"Unknown system_control action '{act}'.",
        )
    if act in _SENSITIVE_ACTIONS:
        return PolicyDecision(
            tier=ActionTier.TIER_2_SYSTEM_MUTATE,
            allowed=True,
            requires_approval=True,
            reason=f"system action '{act}' requires confirmation",
        )
    if act.endswith("_get") or act.endswith("_status"):
        return PolicyDecision(
            tier=ActionTier.TIER_0_READ,
            allowed=True,
            requires_approval=False,
            reason="read-only system setting check",
        )
    return PolicyDecision(
        tier=ActionTier.TIER_1_WORKSPACE_WRITE,
        allowed=True,
        requires_approval=False,
        reason=f"instant safe system control '{act}'",
    )


def _with_audio_endpoint(fn: Any) -> Any:
    """Initialize COM on worker thread and invoke fn(IAudioEndpointVolume)."""
    from ctypes import POINTER, c_float, c_int, c_uint, c_void_p

    import comtypes

    ct: Any = comtypes
    guid_cls: Any = ct.GUID
    commethod: Any = ct.COMMETHOD
    hresult: Any = ct.HRESULT
    iunknown: Any = ct.IUnknown
    clsctx_all: Any = ct.CLSCTX_ALL

    class IMMDevice(iunknown):  # type: ignore[misc]
        _iid_ = guid_cls("{D666063F-1587-4E43-81F1-B948E807363F}")
        _methods_: ClassVar[list[Any]] = [
            commethod(
                [],
                hresult,
                "Activate",
                (["in"], POINTER(guid_cls), "iid"),
                (["in"], c_uint, "dwClsCtx"),
                (["in"], c_void_p, "pActivationParams"),
                (["out"], POINTER(POINTER(iunknown)), "ppInterface"),
            )
        ]

    class IMMDeviceEnumerator(iunknown):  # type: ignore[misc]
        _iid_ = guid_cls("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        _methods_: ClassVar[list[Any]] = [
            commethod(
                [],
                hresult,
                "EnumAudioEndpoints",
                (["in"], c_int, "dataFlow"),
                (["in"], c_uint, "dwStateMask"),
                (["out"], POINTER(c_void_p), "ppDevices"),
            ),
            commethod(
                [],
                hresult,
                "GetDefaultAudioEndpoint",
                (["in"], c_int, "dataFlow"),
                (["in"], c_int, "role"),
                (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint"),
            ),
        ]

    class IAudioEndpointVolume(iunknown):  # type: ignore[misc]
        _iid_ = guid_cls("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        _methods_: ClassVar[list[Any]] = [
            commethod([], hresult, "RegisterControlChangeNotify", (["in"], c_void_p, "p")),
            commethod([], hresult, "UnregisterControlChangeNotify", (["in"], c_void_p, "p")),
            commethod([], hresult, "GetChannelCount", (["out"], POINTER(c_uint), "n")),
            commethod(
                [],
                hresult,
                "SetMasterVolumeLevel",
                (["in"], c_float, "f"),
                (["in"], POINTER(guid_cls), "g"),
            ),
            commethod(
                [],
                hresult,
                "SetMasterVolumeLevelScalar",
                (["in"], c_float, "f"),
                (["in"], POINTER(guid_cls), "g"),
            ),
            commethod([], hresult, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "f")),
            commethod([], hresult, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "f")),
            commethod(
                [],
                hresult,
                "SetChannelVolumeLevel",
                (["in"], c_uint, "ch"),
                (["in"], c_float, "f"),
                (["in"], POINTER(guid_cls), "g"),
            ),
            commethod(
                [],
                hresult,
                "SetChannelVolumeLevelScalar",
                (["in"], c_uint, "ch"),
                (["in"], c_float, "f"),
                (["in"], POINTER(guid_cls), "g"),
            ),
            commethod(
                [],
                hresult,
                "GetChannelVolumeLevel",
                (["in"], c_uint, "ch"),
                (["out"], POINTER(c_float), "f"),
            ),
            commethod(
                [],
                hresult,
                "GetChannelVolumeLevelScalar",
                (["in"], c_uint, "ch"),
                (["out"], POINTER(c_float), "f"),
            ),
            commethod(
                [],
                hresult,
                "SetMute",
                (["in"], c_int, "b"),
                (["in"], POINTER(guid_cls), "g"),
            ),
            commethod([], hresult, "GetMute", (["out"], POINTER(c_int), "b")),
        ]

    ct.CoInitialize()
    try:
        enum: Any = ct.CoCreateInstance(
            guid_cls("{BCDE0395-E52F-467C-8E3D-C4579291692E}"),
            IMMDeviceEnumerator,
            clsctx_all,
        )
        dev: Any = enum.GetDefaultAudioEndpoint(0, 1)
        unk: Any = dev.Activate(IAudioEndpointVolume._iid_, clsctx_all, None)
        vol: Any = unk.QueryInterface(IAudioEndpointVolume)
        return fn(vol)
    finally:
        ct.CoUninitialize()


def _handle_volume_sync(action: str, value: int | None) -> str:
    def run(vol: Any) -> str:
        current = round(float(vol.GetMasterVolumeLevelScalar()) * 100)
        muted = bool(vol.GetMute())
        if action == "volume_get":
            return f"Volume: {current}%" + (" (muted)." if muted else ".")
        if action == "volume_mute":
            vol.SetMute(1, None)
            return f"Muted (was {current}%)."
        if action == "volume_unmute":
            vol.SetMute(0, None)
            return f"Unmuted ({current}%)."
        if action == "volume_toggle_mute":
            new_mute = 0 if muted else 1
            vol.SetMute(new_mute, None)
            return "Unmuted." if new_mute == 0 else "Muted."

        if action == "volume_set":
            target = clamp_percent(value if value is not None else current)
        elif action == "volume_up":
            step = value if value is not None else 10
            target = clamp_percent(current + abs(step))
        else:
            step = value if value is not None else 10
            target = clamp_percent(current - abs(step))

        vol.SetMasterVolumeLevelScalar(target / 100.0, None)
        if target > 0 and muted:
            vol.SetMute(0, None)
        return f"Volume set to {target}%."

    return str(_with_audio_endpoint(run))


def _get_brightness_sync() -> int:
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness "
            "| Select-Object -First 1).CurrentBrightness",
        ],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    out = proc.stdout.strip()
    if proc.returncode != 0 or not out.isdigit():
        raise RuntimeError(f"Brightness read failed: {(proc.stderr or out).strip()[:160]}")
    return int(out)


def _set_brightness_sync(level: int) -> int:
    clamped = clamp_percent(level)
    cmd = (
        f"$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
        f"| Select-Object -First 1; "
        f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
        f"-Arguments @{{Timeout=1; Brightness={clamped}}} | Out-Null"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True,
        text=True,
        timeout=8,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Brightness update failed: {proc.stderr.strip()[:160]}")
    return clamped


def _handle_brightness_sync(action: str, value: int | None) -> str:
    current = _get_brightness_sync()
    if action == "brightness_get":
        return f"Brightness: {current}%."
    if action == "brightness_set":
        target = clamp_percent(value if value is not None else current)
    elif action == "brightness_up":
        target = clamp_percent(current + abs(value if value is not None else 10))
    else:
        target = clamp_percent(current - abs(value if value is not None else 10))
    actual = _set_brightness_sync(target)
    return f"Brightness set to {actual}%."


def _press_media_key_sync(action: str) -> str:
    vk = _MEDIA_VKS[action]
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk, 0, 0x0002, 0)
    labels = {
        "media_play_pause": "Toggled play/pause.",
        "media_next": "Skipped to next track.",
        "media_prev": "Went to previous track.",
        "media_stop": "Stopped media.",
    }
    return labels[action]


def _handle_theme_sync(action: str) -> str:
    import winreg

    if action == "theme_get":
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY) as key:
            apps = winreg.QueryValueEx(key, "AppsUseLightTheme")[0]
            sys_t = winreg.QueryValueEx(key, "SystemUsesLightTheme")[0]
        return f"Theme: apps={'light' if apps else 'dark'}, system={'light' if sys_t else 'dark'}."

    light_val = 1 if action == "theme_light" else 0
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, _PERSONALIZE_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, light_val)
        winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, light_val)

    # Broadcast WM_SETTINGCHANGE so taskbar and open apps update immediately.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "ImmersiveColorSet", 0x0002, 1000, None)
    return "Switched to light mode." if light_val else "Switched to dark mode."


def _handle_radio_sync(kind: str, target_state: str | None) -> str:
    import os

    script = r"""
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Devices.Radios.Radio, Windows.System.Devices, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]
function AwaitOp($op, $type) {
    $m = $asTask.MakeGenericMethod($type)
    $t = $m.Invoke($null, @($op))
    $t.Wait(-1) | Out-Null
    return $t.Result
}
$radios = AwaitOp ([Windows.Devices.Radios.Radio]::GetRadiosAsync()) `
    ([System.Collections.Generic.IReadOnlyList[Windows.Devices.Radios.Radio]])
$r = $radios |
    Where-Object { $_.Kind.ToString() -eq $env:PULSE_RADIO_KIND } |
    Select-Object -First 1
if ($null -eq $r) {
    Write-Output "ERROR: Radio not found"
    exit 1
}
if ([string]::IsNullOrEmpty($env:PULSE_RADIO_STATE)) {
    Write-Output ("STATE:" + $r.State.ToString())
    exit 0
}
$access = AwaitOp ([Windows.Devices.Radios.Radio]::RequestAccessAsync()) `
    ([Windows.Devices.Radios.RadioAccessStatus])
if ($access -ne [Windows.Devices.Radios.RadioAccessStatus]::Allowed) {
    Write-Output ("ERROR: Access " + $access.ToString())
    exit 1
}
$desired = [Windows.Devices.Radios.RadioState]::$($env:PULSE_RADIO_STATE)
$res = AwaitOp ($r.SetStateAsync($desired)) ([Windows.Devices.Radios.RadioAccessStatus])
if ($res -ne [Windows.Devices.Radios.RadioAccessStatus]::Allowed) {
    Write-Output ("ERROR: SetState " + $res.ToString())
    exit 1
}
Write-Output ("DONE:" + $desired.ToString())
"""
    env = dict(os.environ)
    env["PULSE_RADIO_KIND"] = kind
    env["PULSE_RADIO_STATE"] = target_state or ""
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=12,
        check=False,
    )
    out = proc.stdout.strip()
    if proc.returncode != 0 or out.startswith("ERROR:"):
        settings_uri = "ms-settings:network-wifi" if kind == "WiFi" else "ms-settings:bluetooth"
        raise RuntimeError(
            f"{kind} control failed ({out or proc.stderr.strip()[:120]}). "
            f"You can open {settings_uri} via app_open."
        )
    if out.startswith("STATE:"):
        return f"{kind} is {out[6:].lower()}."
    if out.startswith("DONE:"):
        return f"{kind} turned {out[5:].lower()}."
    return f"{kind}: {out}"


def _execute_system_control_sync(action: str, value: int | None) -> str:
    if action.startswith("volume_"):
        return _handle_volume_sync(action, value)
    if action.startswith("brightness_"):
        return _handle_brightness_sync(action, value)
    if action in _MEDIA_VKS:
        return _press_media_key_sync(action)
    if action.startswith("theme_"):
        return _handle_theme_sync(action)
    if action == "lock":
        ctypes.WinDLL("user32", use_last_error=True).LockWorkStation()
        return "Screen locked."
    if action == "sleep":
        ctypes.WinDLL("powrprof", use_last_error=True).SetSuspendState(0, 0, 0)
        return "Going to sleep."
    if action == "restart":
        subprocess.run(["shutdown", "/r", "/t", "5"], check=False)
        return "Restarting in 5 seconds. Say cancel shutdown to abort."
    if action == "shutdown":
        subprocess.run(["shutdown", "/s", "/t", "5"], check=False)
        return "Shutting down in 5 seconds. Say cancel shutdown to abort."
    if action == "cancel_shutdown":
        subprocess.run(["shutdown", "/a"], check=False)
        return "Cancelled scheduled shutdown/restart."
    if action == "wifi_status":
        return _handle_radio_sync("WiFi", None)
    if action == "wifi_on":
        return _handle_radio_sync("WiFi", "On")
    if action == "wifi_off":
        return _handle_radio_sync("WiFi", "Off")
    if action == "bluetooth_status":
        return _handle_radio_sync("Bluetooth", None)
    if action == "bluetooth_on":
        return _handle_radio_sync("Bluetooth", "On")
    if action == "bluetooth_off":
        return _handle_radio_sync("Bluetooth", "Off")
    raise ValueError(f"Unsupported system_control action: {action}")


def register_system_control_tools(registry: ToolRegistry, _policy: PolicyEngine) -> None:
    """Register the native Windows system_control tool."""

    async def handle_system_control(args: dict[str, Any]) -> str:
        action = str(args["action"]).strip().lower()
        raw_val = args.get("value")
        val = int(raw_val) if raw_val is not None else None
        return await asyncio.to_thread(_execute_system_control_sync, action, val)

    def classifier(args: dict[str, Any]) -> PolicyDecision:
        return classify_system_control(str(args.get("action", "")))

    registry.register(
        ToolSpec(
            name="system_control",
            description=(
                "Control Windows settings natively: volume, mute, brightness, media keys, "
                "dark/light theme, lock screen (instant), plus Wi-Fi/Bluetooth toggles and "
                "sleep/restart/shutdown (asks confirmation)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": list(_ALL_ACTIONS),
                        "description": "System control action to perform.",
                    },
                    "value": {
                        "type": "integer",
                        "description": (
                            "Optional percentage (0-100) for *_set, or step amount for *_up/*_down."
                        ),
                    },
                },
                "required": ["action"],
            },
            handler=handle_system_control,
            classifier=classifier,
        )
    )
