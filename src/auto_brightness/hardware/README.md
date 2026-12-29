# Windows read-only hardware

## Brightness

From a worker on the serial controller queue, select an active Panel from
`probe_windows().panels` by its configured key. Do not persist the current
brightness or use enumeration order as identity. Use the same session ID and
monotonic millisecond clock as the controller.

```python
from auto_brightness.hardware.polling import BrightnessPoller, WindowsReader

with WindowsReader() as read:
    poller = BrightnessPoller(session_id, panel.key, read=read,
                              on_change=controller.takeover)
    while not stop.is_set():
        event = poller.poll_once(stop.is_set)
        if event is not None:
            controller.observe(event)  # No sampling for UNKNOWN.
        if stop.wait(1.0):
            break
```

The first good read synchronizes the baseline. Check `poller.current is not None`
before scheduling work. Check `poller.revision` before and after asynchronous work
and discard results on a mismatch. A changed read or a lost baseline invalidates
the revision immediately. Recovery synchronizes silently. Create a fresh session
on wake or display replacement. A change between polls can go undetected.

Alternatively use `BrightnessPoller(...).watch_brightness(stop.is_set)` to manage
the reader automatically. Close the iterator on early exit. In a dedicated
listener thread, enqueue takeover and stable events for the controller in order.
Use one owner and one polling loop. The default interval is one second after each
read. A fresh confirming poll at least 1500 ms after the last change emits one
event unless brightness returned to its starting value. No WMI write is available.

## Explicit local camera check

Only after the user selects temporary DirectShow indices and consents to camera
activation, run from the checkout in PowerShell. Replace N with the RGB candidate
index. Append `--ir-index M` for a different IR candidate. Device LEDs may light.

```powershell
$env:PYTHONPATH = 'src'
python -m auto_brightness.hardware.camera_check --open-camera --rgb-index N
```

Optional OpenCV with DirectShow is imported only when opening a stream. The
worker reads one warmup and three sample frames per requested device sequentially.
The soft limit is three seconds per stream and the parent stops the worker after
nine seconds. JSON contains diagnostic summaries only. No property setter is
called. Check status per channel even if the command exited successfully.

Stable control readbacks do not establish manual exposure. A grayscale layout
does not establish IR identity or effective precision. A converted BGR stream
does not qualify as native grayscale. The CLI has no verification provider and
cannot produce training data. The diagnostic command does not calibrate devices.

`CheckedCamera(..., verify=provider)` accepts a trusted provider on the same
open device. It must bind the actual sensor to the configured profile key,
validate the expected format and prior response tests, and independently check
manual RGB exposure, exposure value and gain or validated IR bit depth.
Return None on uncertainty. The adapter requires matching evidence throughout
the sequence. No native proof provider ships in this stage. Without one,
`capture` returns None before opening a device. Invalid IR reuses the same RGB
sequence. FrameMeter still checks stability and pairing skew. Direct in-process
calls have cooperative timeouts only. Use process isolation for blocking drivers.

## WinRT short capture

From the checkout on Windows, set the import path and explicitly request a
diagnostic. The LEDs may light. Close other camera clients before running.

```powershell
$env:PYTHONPATH = 'src'
python -m auto_brightness.hardware.winrt --open-camera
```

Append `--rgb-only` for RGB alone or `--lock-exposure` to test the temporary
legacy exposure lock. Without the lock flag, diagnostics leave controls alone.
The command chooses the first paired source group, falling back to a color
group. It requests three samples from concurrently started readers. The JSON
reports dimensions, QPC timestamps, normalized raw Y and L8 means, control
readbacks, local configuration aliases and cleanup status. These means are
diagnostic only and do not implement the learning algorithm. No converter is
required to run the command. Check that three L8 frames and an ir_key are
present before concluding that the second stream worked.

Include `hardware/winrt_capture.ps1` beside `hardware/winrt.py` in the package.
Use Windows PowerShell 5.1 with local script execution allowed. Run on a serial
worker. Do not interrupt restoration by forcibly killing PowerShell. A blocked
driver can delay return. The numeric diagnostic never requests binary output.

`WinRTCamera().capture(profile, mode)` attempts the temporary lock. Use the
profile keys from a matching locked diagnostic. The native script reads the
optional filter-level KS gain property without setting it. An unavailable
property, missing manual flag, changing control, mismatched RGB key or uncertain
cleanup blocks capture. On rejection inspect `camera.error` and `camera.report`.
No cached frames are retained. For verified streams, tightly packed pixels pass
through an anonymous memory pipe to the lazy metering.native converters.
Unusable IR falls back to the same RGB sequence. Pass captures through FrameMeter
for scene stability and skew checks. The hardware check alone does not establish
optical response, IR repeatability or suitability for training.
