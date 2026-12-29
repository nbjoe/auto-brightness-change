"""Read-only Windows brightness polling. One owner per session, on a worker thread.

Use poll_once(cancel) on the serial controller queue, or watch_brightness(cancel)
on a dedicated worker. on_change must enqueue takeover before the stable event.
After wake, replace the instance with a new session. No reader runs on import.
"""
import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from math import isfinite
from queue import Empty, Queue
from threading import Thread
from time import monotonic, monotonic_ns, sleep

from ..contracts import Adjustment
from ..learning.attribution import Evidence
from .display import HardwareAdapter
from .probe import _ALIAS
from .watcher import Watcher

Cancel = Callable[[], bool]
Reader = Callable[[str, Cancel], int | None]

# Never interpolate a display key into shell code or return raw instance paths.
_BRIGHTNESS = _ALIAS + r"""
while ([Console]::ReadLine() -eq 'read') {
$panels = @{}
foreach ($m in (Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightness)) {
    if ($m.Active -and $m.InstanceName) {
        $panels.Add(('panel-' + (Get-DeviceAlias $m.InstanceName)), $m.CurrentBrightness)
    }
}
[Console]::WriteLine((ConvertTo-Json -InputObject $panels -Compress))
}
"""


def monotonic_ms() -> int:
    return monotonic_ns() // 1_000_000


class WindowsReader:
    """Use as a context manager to reuse one CIM process across serial reads."""

    def __init__(self):
        self._proc = None
        self._thread = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        proc, self._proc = self._proc, None
        if proc is not None:
            with proc:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                if self._thread:
                    self._thread.join()

    def _start(self):
        proc = self._proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _BRIGHTNESS],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._lines = Queue()

        def receive():
            try:
                for line in proc.stdout:
                    self._lines.put(line)
            finally:
                self._lines.put(None)

        self._thread = Thread(target=receive, daemon=True)
        self._thread.start()

    def __call__(self, display_key: str, cancel: Cancel) -> int | None:
        if sys.platform != "win32" or cancel():
            return None
        deadline = monotonic() + 5
        complete = False
        try:
            if self._proc is None:
                self._start()
            self._proc.stdin.write(b"read\n")
            self._proc.stdin.flush()
            while not cancel() and monotonic() < deadline:
                try:
                    data = self._lines.get(timeout=.05)
                except Empty:
                    continue
                if not data:
                    return None
                values = json.loads(data)
                complete = True
                return values.get(display_key) if isinstance(values, dict) else None
            return None
        finally:
            # A late reply from an abandoned request must never become a baseline.
            if not complete:
                self.close()


def read_brightness(display_key: str, cancel: Cancel) -> int | None:
    with WindowsReader() as reader:
        return reader(display_key, cancel)


class BrightnessPoller(HardwareAdapter):
    """No write backend. current=None means no synchronized panel.

    read(key, cancel) returns an integer percentage or None. evidence is for
    independent evidence only. A poll alone never identifies a human operator.
    """

    def __init__(self, session_id: str, display_key: str, *,
                 read: Reader = read_brightness, clock: Callable[[], int] = monotonic_ms,
                 interval: float = 1.0, wait: Callable[[float], None] = sleep,
                 on_change: Callable[[], None] | None = None,
                 evidence: Callable[[int, int], Evidence] | None = None):
        super().__init__()
        if not session_id or not display_key or not isfinite(interval) or interval <= 0:
            raise ValueError("Invalid polling configuration")
        self.session_id, self.display_key = session_id, display_key
        self.read, self.clock, self.interval, self.wait = read, clock, interval, wait
        self.on_change, self.evidence = on_change, evidence
        self._watcher: Watcher | None = None
        self.revision = 0
        self.error: str | None = None

    @property
    def current(self) -> int | None:
        return self._watcher.current if self._watcher else None

    def _invalidate(self) -> None:
        self.revision += 1
        if self.on_change:
            self.on_change()

    def poll_once(self, cancel: Cancel) -> Adjustment | None:
        if cancel():
            return None
        try:
            value = self.read(self.display_key, cancel)
        except (OSError, ValueError, subprocess.SubprocessError):
            value = None
        if cancel():
            return None
        if type(value) is not int or not 0 <= value <= 100:
            self.error = "BRIGHTNESS_UNAVAILABLE"
            if self._watcher:
                self._watcher = None
                self._invalidate()
            return None
        self.error = None
        now = self.clock()
        w = self._watcher
        if w is None:
            self._watcher = Watcher(self.session_id, self.display_key, value)
            self._watcher.advance(now)
        elif value != w.current:
            evidence = self.evidence(w.current, value) if self.evidence else Evidence()
            w.observe(now, value, value, evidence, poll=True)
            self._invalidate()
        else:
            w.confirm(now, value)
            if w.ready:
                return w.ready.popleft()
        return None

    def watch_brightness(self, cancel: Cancel) -> Iterator[Adjustment]:
        if self.read is read_brightness:
            with WindowsReader() as reader:
                self.read = reader
                try:
                    yield from self._watch(cancel)
                finally:
                    self.read = read_brightness
        else:
            yield from self._watch(cancel)

    def _watch(self, cancel: Cancel) -> Iterator[Adjustment]:
        while not cancel():
            event = self.poll_once(cancel)
            if event and not cancel():
                yield event
            remaining = self.interval
            while remaining > 0 and not cancel():
                delay = min(.05, remaining)
                self.wait(delay)
                remaining -= delay
