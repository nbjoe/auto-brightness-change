"""Explicit single-step panel test, guarded and restored by the same process."""
import json
import subprocess
import sys


_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
function Get-ActivePanel {
    $items = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness |
        Where-Object Active)
    if ($items.Count -ne 1) { throw 'AMBIGUOUS_DISPLAY' }
    return $items[0]
}
$panel = Get-ActivePanel
function Read-Level {
    $now = Get-ActivePanel
    if ($now.InstanceName -ne $panel.InstanceName) { throw 'DISPLAY_CHANGED' }
    return [int]$now.CurrentBrightness
}
$methods = @(Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods |
    Where-Object { $_.Active -and $_.InstanceName -eq $panel.InstanceName })
if ($methods.Count -ne 1) { throw 'NO_METHOD' }
function Set-TestLevel([int]$level) {
    $reply = Invoke-CimMethod -InputObject $methods[0] -MethodName WmiSetBrightness -Arguments @{
        Timeout = [uint32]0
        Brightness = [byte]$level
    }
    if ($null -ne $reply.ReturnValue -and $reply.ReturnValue -ne 0) { throw 'WRITE_FAILED' }
}
$initial = [int]$panel.CurrentBrightness
if ($panel.Level -notcontains $initial) { throw 'UNKNOWN_LEVEL' }
$target = if ($initial -lt 95) { $initial + 1 } else { $initial - 1 }
if ($panel.Level -notcontains $target) { throw 'NO_ADJACENT_LEVEL' }
if ((Read-Level) -ne $initial) { throw 'CHANGED' }
$observed = $null
$interrupted = $false
try {
    Set-TestLevel $target
    for ($i=0; $i -lt 8; $i++) {
        Start-Sleep -Milliseconds 80
        $value = Read-Level
        if ($value -eq $target) { $observed = $value }
        elseif ($null -ne $observed -or $value -ne $initial) { $interrupted = $true; break }
    }
} finally {
    $current = Read-Level
    if (!$interrupted -and $current -eq $target) {
        Set-TestLevel $initial
        Start-Sleep -Milliseconds 300
    }
    $final = Read-Level
    ConvertTo-Json -Compress -InputObject @{
        initial=$initial; target=$target; observed=$observed; final=$final; interrupted=$interrupted
    }
}
"""


def test_panel() -> dict:
    if sys.platform != "win32":
        raise OSError("WINDOWS_ONLY")
    # Don't kill the child mid-restore on Ctrl+C.
    with subprocess.Popen(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _SCRIPT],
        creationflags=subprocess.CREATE_NO_WINDOW, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as child:
        try:
            out, error = child.communicate()
        except KeyboardInterrupt:
            child.wait()
            raise
        if child.returncode:
            reason = next((code for code in ("AMBIGUOUS_DISPLAY", "DISPLAY_CHANGED",
                "NO_METHOD", "UNKNOWN_LEVEL", "NO_ADJACENT_LEVEL", "CHANGED", "WRITE_FAILED")
                if code.encode() in error), "PANEL_TEST_FAILED_CHECK_BRIGHTNESS")
            raise OSError(reason)
        return json.loads(out)


def passed(report: dict) -> bool:
    return (not report["interrupted"] and report["observed"] == report["target"]
            and report["final"] == report["initial"])
