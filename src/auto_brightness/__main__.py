"""Explicit Windows monitoring, one-shot diagnostics and a hardware-free demo."""
import argparse
import json
import sys
from threading import Event
from uuid import uuid4

from .app import Session
from .contracts import Capture, Frame, Interval, Profile, State
from .controller import BrightnessController
from .hardware.display import HardwareAdapter, SimulatedDisplay
from .hardware.polling import BrightnessPoller, WindowsReader
from .hardware.probe import probe_windows
from .learning.attribution import Evidence
from .learning.curves import PersonalPredictor
from .metering.service import FrameMeter
from .storage import SQLiteStore


def emit(**fields):
    print(json.dumps(fields, ensure_ascii=False), flush=True)


def demo():
    """Replay first calibration, learning, then automatic control on a fake panel."""
    class Camera:
        t = 0

        def capture(self, profile, mode):
            value = 102 if not self.t else 153
            self.t += 2000
            return Capture(tuple(Frame(2, 2, "BGR8", bytes([value])*12, self.t+i)
                                 for i in range(3)))

    p = Profile("demo", "panel", "rgb")
    b = SimulatedDisplay("s", "panel", 35, tuple(range(101)))
    h = HardwareAdapter(b)
    c = BrightnessController(h, "s", p)
    db = SQLiteStore(":memory:")
    try:
        app = Session(c, db, FrameMeter(Camera()), PersonalPredictor(),
                      lambda: (b.current, b.revision))
        app.begin()
        anchor = app.save(Interval(35, 35))
        b.observe(2100, 44, 44, Evidence(manual=True))
        b.confirm(3600, 44)
        event, = h.watch_brightness(lambda: False)
        feedback = app.handle(event, b.revision)
        held = c.manual_hold
        c.resume()
        state = State(Interval(5, 95), b.levels, enabled=True)
        for t in (6000, 8000):
            b.advance(t)
            app.infer(state)
        return dict(simulated=True, calibrated=anchor.inserted, learned=feedback.inserted,
                    previous=db.previous(event.event_id).interval.lower,
                    manual_hold=held, reached=b.current)
    finally:
        db.close()


def monitor(poller, stop, count=0, interval=1.0, output=emit):
    """Only report transitions. A missing panel invalidates the previous baseline."""
    previous = None
    n = 0
    while not stop.is_set():
        event = poller.poll_once(stop.is_set)
        if stop.is_set():
            break
        current = poller.current, poller.revision, poller.error
        if current != previous or event:
            output(level=poller.current, revision=poller.revision, error=poller.error,
                   source=event.source.value if event else None)
        previous = current
        n += 1
        if n == count or stop.wait(interval):
            break
    return 0 if poller.current is not None else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description="Auto Brightness | Windows")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("status", help="Read-only inventory (default)")
    commands.add_parser("demo", help="In-memory simulated learning and control")
    commands.add_parser("test-panel", help="Change brightness by one point and restore")
    watch = commands.add_parser("watch", help="Monitor brightness until Ctrl+C")
    watch.add_argument("--count", type=int, default=0, help="Poll limit, 0 for continuous")
    args = parser.parse_args(argv)
    if getattr(args, "count", 0) < 0:
        parser.error("count must be nonnegative")
    if args.command == "demo":
        emit(**demo())
        return 0
    if args.command == "test-panel":
        from .panel_test import passed, test_panel
        try:
            report = test_panel()
        except OSError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        emit(**report)
        return 0 if passed(report) else 1
    devices = probe_windows()
    if args.command != "watch":
        emit(cameras=len(devices.cameras), panels=len(devices.panels),
             levels=[p.current for p in devices.panels], errors=devices.errors)
        return 0 if devices.panels else 1
    if len(devices.panels) != 1:
        emit(error="EXPECTED_ONE_PANEL")
        return 1
    with WindowsReader() as read:
        poller = BrightnessPoller(uuid4().hex, devices.panels[0].key, read=read)
        try:
            return monitor(poller, Event(), args.count)
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
