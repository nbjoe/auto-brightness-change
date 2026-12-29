"""Opt-in local inventory. PnP presence does not establish capture or write access."""
import json
import subprocess
import sys
from dataclasses import dataclass

from ..contracts import Capabilities

_ALIAS = r"""
$ErrorActionPreference = 'Stop'
function Get-DeviceAlias([string]$value) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($value.ToUpperInvariant())
        [BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-', '').Substring(0, 24)
    } finally { $hash.Dispose() }
}
"""

_QUERY = _ALIAS + r"""
$result = @{ cameras = @(); panels = @(); errors = @() }
try {
    $devices = Get-CimInstance Win32_PnPEntity -Filter "PNPClass='Camera' OR PNPClass='Image'"
    foreach ($d in $devices) {
        if ($d.Present -and $d.DeviceID) {
            $result.cameras += 'cam-' + (Get-DeviceAlias $d.DeviceID)
        }
    }
} catch { $result.errors += 'PNP_UNAVAILABLE' }
$methods = @()
try {
    $methods = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods |
        Where-Object Active | Select-Object -ExpandProperty InstanceName)
} catch { $result.errors += 'METHODS_UNAVAILABLE' }
try {
    foreach ($m in (Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness)) {
        if ($m.Active -and $m.InstanceName) {
            $result.panels += @{
                key = 'panel-' + (Get-DeviceAlias $m.InstanceName)
                current = $m.CurrentBrightness
                levels = @($m.Level)
                declared = $methods -contains $m.InstanceName
            }
        }
    }
} catch { $result.errors += 'BRIGHTNESS_UNAVAILABLE' }
ConvertTo-Json -InputObject $result -Depth 5 -Compress
"""


@dataclass(frozen=True)
class Panel:
    key: str
    current: int | None
    levels: tuple[int, ...]
    declared: bool  # Active method instance only. No test write performed.


@dataclass(frozen=True)
class Inventory:
    cameras: tuple[str, ...] = ()
    panels: tuple[Panel, ...] = ()
    errors: tuple[str, ...] = ()

    def capabilities(self) -> Capabilities:
        return Capabilities(tuple(p.key for p in self.panels), self.cameras, None)


def probe_windows() -> Inventory:
    if sys.platform != "win32":
        return Inventory(errors=("UNSUPPORTED_PLATFORM",))
    try:
        raw = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _QUERY],
            capture_output=True, check=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        data = json.loads(raw.stdout)
        panels = tuple(Panel(p["key"], p["current"], tuple(sorted(set(p["levels"]))),
                             p["declared"]) for p in data["panels"])
        return Inventory(tuple(sorted(data["cameras"])), panels, tuple(data["errors"]))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError):
        return Inventory(errors=("PROBE_FAILED",))
