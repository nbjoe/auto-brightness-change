# Windows PowerShell 5.1. All device access requires explicit activation.
[CmdletBinding()]
param([switch]$OpenCamera, [switch]$RgbOnly, [switch]$LockExposure, [switch]$Transfer)
if (!$OpenCamera) { throw 'Explicit -OpenCamera required' }
if ($Transfer -and ![Console]::IsOutputRedirected) { throw 'Pipe required' }
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

[ComImport, Guid("5B0D3235-4DBA-4D44-865E-8F1D0E4FD04D"),
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMemoryBufferByteAccess {
    void GetBuffer(out IntPtr data, out uint capacity);
}

public static class PackedPixels {
    public static void CopyPlane(object reference, int origin, int stride, int rows,
                                 int width, byte[] destination, int offset) {
        IntPtr data;
        uint capacity;
        ((IMemoryBufferByteAccess)reference).GetBuffer(out data, out capacity);
        if (data == IntPtr.Zero || rows <= 0 || width <= 0 || Math.Abs((long)stride) < width)
            throw new ArgumentException();
        for (int y = 0; y < rows; ++y) {
            int start = checked(origin + y * stride);
            if (start < 0 || (long)start + width > capacity) throw new ArgumentException();
            Marshal.Copy(IntPtr.Add(data, start), destination, checked(offset + y * width), width);
        }
    }
    public static double Mean(byte[] pixels, int count) {
        long total = 0;
        for (int i = 0; i < count; ++i) total += pixels[i];
        return (double)total / (255.0 * count);
    }
}
'@

function Copy-Pixels($bitmap, [int]$width, [int]$height, [bool]$rgb) {
    if ($width -lt 1 -or $height -lt 1 -or $width -gt 4096 -or $height -gt 2160) { throw 'SIZE' }
    $length = $width * $height
    if ($rgb) {
        if ($width % 2 -or $height % 2 -or $bitmap.BitmapPixelFormat -ne 'Nv12') { throw 'NV12' }
        $length += $length / 2
    } elseif ($bitmap.BitmapPixelFormat -ne 'Gray8') { throw 'GRAY8' }
    $bytes = [byte[]]::new($length)
    $buffer = $bitmap.LockBuffer('Read')
    try {
        $reference = $buffer.CreateReference()
        try {
            $plane = $buffer.GetPlaneDescription(0)
            [PackedPixels]::CopyPlane($reference,$plane.StartIndex,$plane.Stride,$height,$width,$bytes,0)
            if ($rgb) {
                $uv = $buffer.GetPlaneDescription(1)
                [PackedPixels]::CopyPlane($reference,$uv.StartIndex,$uv.Stride,($height / 2),$width,$bytes,($width * $height))
            }
        } finally { $reference.Dispose() }
    } finally { $buffer.Dispose() }
    return ,$bytes
}

function Get-AliasKey([string]$value) {
    $hash = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($value)
        return [BitConverter]::ToString($hash.ComputeHash($bytes)).Replace('-', '').Substring(0,24)
    } finally { $hash.Dispose() }
}

$groupType=[Windows.Media.Capture.Frames.MediaFrameSourceGroup, Windows.Media.Capture.Frames, ContentType=WindowsRuntime]
$method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'} | Select-Object -First 1
function Wait-Value($op,$type){$task=$method.MakeGenericMethod($type).Invoke($null,@($op)); $task.GetAwaiter().GetResult()}
$groups=Wait-Value ($groupType::FindAllAsync()) ([System.Collections.Generic.IReadOnlyList`1].MakeGenericType($groupType))
$null=[Windows.Media.Capture.MediaCapture,Windows.Media.Capture,ContentType=WindowsRuntime]
$null=[Windows.Media.Capture.MediaCaptureInitializationSettings,Windows.Media.Capture,ContentType=WindowsRuntime]
$null=[Windows.Media.Capture.Frames.MediaFrameReader,Windows.Media.Capture.Frames,ContentType=WindowsRuntime]
$null=[Windows.Media.Capture.Frames.MediaFrameReaderStartStatus,Windows.Media.Capture.Frames,ContentType=WindowsRuntime]
function Wait-Action($op){([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and !$_.IsGenericMethod} | Select-Object -First 1).Invoke($null,@($op)).GetAwaiter().GetResult() | Out-Null}

# Read-only KSPROPERTY_VIDEOPROCAMP_GAIN. A scalar without flags is insufficient.
function Get-ManualGain($controller) {
    try {
        $request = [byte[]]::new(24)
        ([guid]'C6E13360-30AC-11D0-A18C-00A0C9118956').ToByteArray().CopyTo($request,0)
        $request[16] = 9
        $request[20] = 1
        $reply = $controller.GetDevicePropertyByExtendedId($request,36)
        if ($reply.Status -ne 'Success') { return $null }
        [byte[]]$data = $reply.Value
        if ($data.Length -ne 36 -or [BitConverter]::ToUInt32($data,28) -ne 2) { return $null }
        return [BitConverter]::ToInt32($data,24)
    } catch { return $null }
}

function Read-Exposure($control) {
    $auto = $true
    $value = 0.0
    try {
        if ($control.TryGetAuto([ref]$auto) -and !$auto -and $control.TryGetValue([ref]$value)) {
            return $value
        }
    } catch {}
    return $null
}

function Get-FramePacket($reader, [bool]$rgb) {
    $frame = $reader.TryAcquireLatestFrame()
    if (!$frame) { throw 'NO_FRAME' }
    try {
        $format = [string]$frame.Format.Subtype
        if (($rgb -and $format -ne 'NV12') -or (!$rgb -and $format -ne 'L8')) { throw 'FORMAT' }
        $bitmap = $frame.VideoMediaFrame.SoftwareBitmap
        if (!$bitmap) { throw 'NO_BITMAP' }
        try {
            $w = $bitmap.PixelWidth
            $h = $bitmap.PixelHeight
            $stamp = $frame.SystemRelativeTime
            if ($null -eq $stamp) { throw 'NO_TIMESTAMP' }
            $bytes = Copy-Pixels $bitmap $w $h $rgb
            return @{
                bytes=$bytes
                info=@{format=$format; width=$w; height=$h; ms=[long]$stamp.TotalMilliseconds;
                       mean=[PackedPixels]::Mean($bytes,($w * $h))}
            }
        } finally { $bitmap.Dispose() }
    } finally { $frame.Dispose() }
}

$pair = $groups | Where-Object { $_.SourceInfos.SourceKind -contains 'Infrared' -and $_.SourceInfos.SourceKind -contains 'Color' } | Select-Object -First 1
if (!$pair) { $pair = $groups | Where-Object { $_.SourceInfos.SourceKind -contains 'Color' } | Select-Object -First 1 }
if (!$pair) { throw 'NO_RGB_GROUP' }
$settings = [Windows.Media.Capture.MediaCaptureInitializationSettings]::new()
$settings.SourceGroup = $pair
$settings.StreamingCaptureMode = 'Video'
$settings.MemoryPreference = 'Cpu'
$c = [Windows.Media.Capture.MediaCapture]::new()
$readers = @()
$streams = @{}
$ids = @{}
$packets = @()
$restore = $false
$restored = $true
$released = $true
$oldAuto = $false
$oldValue = 0.0
$manual = $false
$fixedGain = $false
try {
    Wait-Action ($c.InitializeAsync($settings))
    foreach ($entry in $c.FrameSources) {
        $info = $pair.SourceInfos | Where-Object { $_.Id -eq $entry.Key } | Select-Object -First 1
        $kind = [string]$info.SourceKind
        if ($kind -notin @('Color','Infrared') -or ($RgbOnly -and $kind -eq 'Infrared') -or $streams.ContainsKey($kind)) { continue }
        try {
            $reader = Wait-Value ($c.CreateFrameReaderAsync($entry.Value)) ([Windows.Media.Capture.Frames.MediaFrameReader])
            $readers += $reader
            $status = Wait-Value ($reader.StartAsync()) ([Windows.Media.Capture.Frames.MediaFrameReaderStartStatus])
            if ($status -eq 'Success') {
                $streams[$kind] = $reader
                $ids[$kind] = $entry.Key
            }
        } catch { if ($kind -eq 'Color') { throw } }
    }
    if (!$streams.Color) { throw 'RGB_START' }
    Start-Sleep -Milliseconds 400
    $controller = $c.VideoDeviceController
    $control = $controller.Exposure
    if ($LockExposure -and $control -and $control.TryGetAuto([ref]$oldAuto) -and $control.TryGetValue([ref]$oldValue) -and $oldAuto) {
        $restore = $true
        $restored = $false
        $null = $control.TrySetAuto($false)
    }
    Start-Sleep -Milliseconds 150
    $exposure = Read-Exposure $control
    $gain = Get-ManualGain $controller
    $manual = $null -ne $exposure
    $fixedGain = $null -ne $gain
    for ($i=0; $i -lt 3; $i++) {
        Start-Sleep -Milliseconds 100
        $packets += Get-FramePacket $streams.Color $true
        if ($streams.Infrared) {
            try { $packets += Get-FramePacket $streams.Infrared $false }
            catch { $streams.Remove('Infrared') }
        }
        $manual = $manual -and ((Read-Exposure $control) -eq $exposure)
        $fixedGain = $fixedGain -and ((Get-ManualGain $controller) -eq $gain)
    }
} finally {
    if ($restore) {
        try {
            $nowAuto = $false
            $restored = $control.TrySetAuto($true) -and $control.TryGetAuto([ref]$nowAuto) -and $nowAuto
        } catch { $restored = $false }
    }
    foreach ($reader in $readers) {
        try { Wait-Action ($reader.StopAsync()) } catch { $released = $false }
        try { $reader.Dispose() } catch { $released = $false }
    }
    try { $c.Dispose() } catch { $released = $false }
}
$rgb = $packets[0].info
$ir = @($packets | Where-Object { $_.info.format -eq 'L8' })
$irKey = $null
if ($ir.Count -eq 3) {
    $irKey = Get-AliasKey "$($ids.Infrared)|L8|$($ir[0].info.width)|$($ir[0].info.height)"
}
$summary = @{
    frames=@($packets | ForEach-Object { $_.info })
    rgb_key=Get-AliasKey "$($ids.Color)|NV12|$($rgb.width)|$($rgb.height)|$exposure|$gain"
    ir_key=$irKey
    exposure=$exposure; gain=$gain; manual=$manual; fixed_gain=$fixedGain
    restored=$restored; released=$released; lock_attempted=$restore
    end_ms=[long]([Diagnostics.Stopwatch]::GetTimestamp()*1000.0/[Diagnostics.Stopwatch]::Frequency)
}
$json = ConvertTo-Json -InputObject $summary -Compress -Depth 5
if (!$Transfer) { Write-Output $json; return }
$out = [Console]::OpenStandardOutput()
$header = [Text.Encoding]::UTF8.GetBytes($json + [char]10)
$out.Write($header,0,$header.Length)
if ($manual -and $fixedGain -and $restored -and $released) {
    foreach ($packet in $packets) { $out.Write($packet.bytes,0,$packet.bytes.Length) }
}
$out.Flush()
