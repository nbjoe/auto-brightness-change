# Windows PowerShell 5.1. Opt-in paired-stream diagnostic only, no image export.
[CmdletBinding()]
param([switch]$OpenCamera, [switch]$TestExposure)
if (!$OpenCamera) { throw "Explicit -OpenCamera required" }
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$groupType=[Windows.Media.Capture.Frames.MediaFrameSourceGroup, Windows.Media.Capture.Frames, ContentType=WindowsRuntime]
$method=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'} | Select-Object -First 1
function Wait-Value($op,$type){$task=$method.MakeGenericMethod($type).Invoke($null,@($op)); $task.GetAwaiter().GetResult()}
$groups=Wait-Value ($groupType::FindAllAsync()) ([System.Collections.Generic.IReadOnlyList`1].MakeGenericType($groupType))
$null=[Windows.Media.Capture.MediaCapture,Windows.Media.Capture,ContentType=WindowsRuntime]
$null=[Windows.Media.Capture.MediaCaptureInitializationSettings,Windows.Media.Capture,ContentType=WindowsRuntime]
$null=[Windows.Media.Capture.Frames.MediaFrameReader,Windows.Media.Capture.Frames,ContentType=WindowsRuntime]
$null=[Windows.Media.Capture.Frames.MediaFrameReaderStartStatus,Windows.Media.Capture.Frames,ContentType=WindowsRuntime]
function Wait-Action($op){([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and !$_.IsGenericMethod} | Select-Object -First 1).Invoke($null,@($op)).GetAwaiter().GetResult() | Out-Null}
$pair=$groups | Where-Object { $_.SourceInfos.SourceKind -contains 'Infrared' -and $_.SourceInfos.SourceKind -contains 'Color' } | Select-Object -First 1
if (!$pair){throw "No paired group"}
$c=[Windows.Media.Capture.MediaCapture]::new()
$settings=[Windows.Media.Capture.MediaCaptureInitializationSettings]::new()
$settings.SourceGroup=$pair
$settings.StreamingCaptureMode='Video'
$settings.MemoryPreference='Cpu'
$readers=@()
$restore=$false
$oldAuto=$false
$oldValue=0.0
$nowAuto=$true
$nowValue=0.0
try{
    Wait-Action ($c.InitializeAsync($settings))
    $ex=$c.VideoDeviceController.ExposureControl
    Write-Output "Exposure supported=$($ex.Supported) auto=$($ex.Auto) duration=$($ex.Value)"
    foreach($entry in $c.FrameSources){
        $src=$entry.Value
        $info=$pair.SourceInfos | Where-Object { $_.Id -eq $entry.Key } | Select-Object -First 1
        Write-Output "Source $($info.SourceKind) format $($src.CurrentFormat.Subtype)"
        $reader=Wait-Value ($c.CreateFrameReaderAsync($src)) ([Windows.Media.Capture.Frames.MediaFrameReader])
        $readers+=$reader
        $status=Wait-Value ($reader.StartAsync()) ([Windows.Media.Capture.Frames.MediaFrameReaderStartStatus])
        Write-Output "$($info.SourceKind) start=$status"
    }
    Start-Sleep -Milliseconds 400
    $control=$c.VideoDeviceController.Exposure
    if ($control -and $control.TryGetAuto([ref]$oldAuto) -and $control.TryGetValue([ref]$oldValue)) {
        Write-Output "Original auto=$oldAuto exposure=$oldValue"
        if($TestExposure -and $oldAuto){
            $restore=$true
            Write-Output "Lock=$($control.TrySetAuto($false))"
        }
        for ($i=0; $i -lt 3; $i++) {
            Start-Sleep -Milliseconds 150
            Write-Output "readAuto=$($control.TryGetAuto([ref]$nowAuto)) auto=$nowAuto readExp=$($control.TryGetValue([ref]$nowValue)) value=$nowValue"
        }
    } else {Write-Output 'No legacy control'}
    foreach($reader in $readers){
        $frame=$reader.TryAcquireLatestFrame()
        if (!$frame){Write-Output 'NO_FRAME';continue}
        try{ Write-Output "Frame $($frame.Format.Subtype) $($frame.Format.VideoFormat.Width)x$($frame.Format.VideoFormat.Height) cpu=$($null -ne $frame.VideoMediaFrame.SoftwareBitmap)" }
        finally{$frame.Dispose()}
    }
}finally{
    if($restore){
        try{
            $reset=$control.TrySetAuto($true)
            $ok=$control.TryGetAuto([ref]$nowAuto)
            Write-Output "restore=$reset verified=$ok auto=$nowAuto"
        }catch{Write-Output 'RESTORE_ERROR'}
    }
    foreach($reader in $readers){
        try{Wait-Action ($reader.StopAsync())}catch{Write-Output 'STOP_ERROR'}
        try{$reader.Dispose()}catch{Write-Output 'DISPOSE_ERROR'}
    }
    $c.Dispose()
    Write-Output 'RELEASED'
    if ($restore -and !($reset -and $ok -and $nowAuto)) { throw 'Exposure restore unconfirmed' }
}
