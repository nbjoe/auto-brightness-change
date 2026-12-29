"""WinRT short capture and opt-in numeric diagnostics. No device access on import."""
import argparse
import json
import subprocess
from pathlib import Path
from time import monotonic_ns

from ..contracts import Capture, Mode, Profile
from .camera import _valid


def _run(dual: bool, lock: bool, transfer: bool) -> bytes:
    script = Path(__file__).with_name("winrt_capture.ps1")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File", str(script), "-OpenCamera"]
    if not dual:
        args.append("-RgbOnly")
    if lock:
        args.append("-LockExposure")
    if transfer:
        args.append("-Transfer")
    # Never forcibly terminate a worker with an outstanding exposure restore.
    result = subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, check=True,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return result.stdout


def _confirmed(report: dict) -> bool:
    return (all(report.get(k) is True for k in ("manual", "fixed_gain", "restored", "released"))
            and type(report.get("gain")) is int
            and type(report.get("exposure")) in (int, float))


def _convert(report: dict, payload: bytes, now: int, want_ir: bool) -> Capture | None:
    from ..metering.native import l8_to_gray, nv12_to_bgr

    rgb, ir = [], []
    offset = 0
    for frame in report["frames"]:
        fmt, w, h, stamp = (frame[k] for k in ("format", "width", "height", "ms"))
        if (fmt not in ("NV12", "L8") or type(w) is not int or type(h) is not int
                or not 0 < w <= 4096 or not 0 < h <= 2160 or type(stamp) is not int):
            return None
        age = report["end_ms"] - stamp
        if type(age) is not int or not 0 <= age <= min(now, 10_000):
            return None
        if fmt == "NV12" and (w % 2 or h % 2):
            return None
        size = w * h * 3 // 2 if fmt == "NV12" else w * h
        data = payload[offset:offset + size]
        if len(data) != size:
            return None
        offset += size
        if fmt == "NV12":
            rgb.append(nv12_to_bgr(w, h, data, now - age))
        elif want_ir:
            try:
                ir.append(l8_to_gray(w, h, data, now - age))
            except ValueError:
                want_ir = False
    if offset != len(payload) or len(rgb) != 3 or not _valid(tuple(rgb), True):
        return None
    if all(f.data == rgb[0].data for f in rgb[1:]):
        return None
    if not want_ir or len(ir) != 3 or not _valid(tuple(ir), False):
        ir = []
    return Capture(tuple(rgb), tuple(ir))


class WinRTCamera:
    """Call on a serial worker. The device keys must match the diagnostic report."""

    def __init__(self, *, run=_run, clock=lambda: monotonic_ns() // 1_000_000):
        self.run = run
        self.clock = clock
        self.report = {}
        self.error = None

    def _acquire(self, dual, lock, transfer):
        self.report = {}
        self.error = None
        try:
            header, _, payload = self.run(dual, lock, transfer).partition(b"\n")
            report = json.loads(header.decode("utf-8-sig"))
            if not isinstance(report, dict) or not isinstance(report.get("frames"), list):
                raise ValueError
            self.report = report
        except (OSError, subprocess.SubprocessError, ValueError):
            self.error = "WINRT_FAILURE"
            return None
        if report.get("restored") is not True or report.get("released") is not True:
            self.error = "RESTORE_OR_RELEASE_UNCONFIRMED"
            return None
        return payload

    def diagnose(self, *, dual=True, lock=False):
        """Return numeric summaries only. No converter or raw pipe needed."""
        self._acquire(dual, lock, False)
        return {**self.report, "error": self.error}

    def capture(self, profile: Profile, mode: Mode) -> Capture | None:
        dual = mode == Mode.DUAL and bool(profile.ir_key)
        payload = self._acquire(dual, True, True)
        if payload is None:
            return None
        if not _confirmed(self.report):
            self.error = "EXPOSURE_OR_GAIN_UNVERIFIED"
            return None
        if not profile.rgb_key or self.report.get("rgb_key") != profile.rgb_key:
            self.error = "RGB_PROFILE_MISMATCH"
            return None
        try:
            sample = _convert(self.report, payload, self.clock(),
                              dual and self.report.get("ir_key") == profile.ir_key)
        except ImportError:
            self.error = "NATIVE_CONVERTER_UNAVAILABLE"
            return None
        except (ValueError, KeyError, TypeError, OverflowError):
            sample = None
        if sample is None:
            self.error = "INVALID_SEQUENCE"
        elif mode == Mode.DUAL and not sample.ir:
            return Capture(sample.rgb, reasons=("IR_UNAVAILABLE",))
        return sample


def main(argv=None):
    parser = argparse.ArgumentParser(description="WinRT local camera check. LEDs may light.")
    parser.add_argument("--open-camera", required=True, action="store_true")
    parser.add_argument("--rgb-only", action="store_true")
    parser.add_argument("--lock-exposure", action="store_true",
                        help="Temporarily disable automatic exposure and restore it on exit.")
    args = parser.parse_args(argv)
    report = WinRTCamera().diagnose(dual=not args.rgb_only, lock=args.lock_exposure)
    print(json.dumps(report, allow_nan=False))
    return 2 if report["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
