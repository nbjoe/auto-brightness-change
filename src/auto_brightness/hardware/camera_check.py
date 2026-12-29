"""Opt-in local DirectShow checks. No image display, persistence, or parameter writes.

Run python -m auto_brightness.hardware.camera_check --open-camera --rgb-index N
and optionally --ir-index M. Indices are temporary candidates, not profile IDs.
Only independently verified, profile-bound streams may produce a Capture.
"""
import argparse
import json
import multiprocessing
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from math import isfinite

from ..contracts import Capture, Frame, Mode, Profile
from .camera import _valid
from .polling import monotonic_ms


@dataclass(frozen=True)
class Controls:
    auto: float | None
    exposure: float | None
    gain: float | None


@dataclass(frozen=True)
class Report:
    status: str
    layout: str | None = None
    width: int | None = None
    height: int | None = None
    controls: Controls | None = None
    unchanged: bool | None = None
    verified: bool = False


@dataclass(frozen=True)
class Proof:
    """Trusted native provider must check identity, profile and current control mode.

    For RGB, check manual mode independently of OpenCV, expected exposure/gain
    and prior response validation. For IR, check sensor identity, repeatability
    and effective bit depth. Returning None denies use.
    """
    key: str
    width: int
    height: int
    valid_bits: int
    exposure: float | None = None
    gain: float | None = None
    manual_exposure: bool = False
    response_validated: bool = False


@contextmanager
def directshow(index: int):
    try:
        import cv2
    except (ImportError, OSError) as exc:
        raise OSError("OPENCV_UNAVAILABLE") from exc
    device = None
    try:
        device = cv2.VideoCapture(index, cv2.CAP_DSHOW)
        if not device.isOpened():
            raise OSError("CAMERA_UNAVAILABLE")

        def controls():
            def get(prop):
                value = device.get(prop)
                return value if isfinite(value) else None
            return Controls(get(cv2.CAP_PROP_AUTO_EXPOSURE), get(cv2.CAP_PROP_EXPOSURE),
                            get(cv2.CAP_PROP_GAIN))

        def read():
            ok, pixels = device.read()
            if not ok or pixels is None:
                raise OSError("FRAME_UNAVAILABLE")
            return pixels

        yield device, controls, read
    except cv2.error as exc:
        raise OSError("CAMERA_IO") from exc
    finally:
        if device is not None:
            device.release()


def _layout(image) -> str:
    if image.dtype.name == "uint8":
        if len(image.shape) == 3 and image.shape[2] == 3:
            return "BGR8"
        if len(image.shape) == 2:
            return "GRAY8"
    if len(image.shape) == 2 and image.dtype.str == "<u2":
        return "GRAY16"
    return "UNSUPPORTED"


class CheckedCamera:
    """A single acquisition attempt per channel. Default mode is diagnostic only."""

    def __init__(self, rgb_index: int, ir_index: int | None = None, *,
                 verify: Callable[[object, str, bool], Proof | None] | None = None,
                 opener=directshow, clock=monotonic_ms, cancel=lambda: False):
        if any(type(i) is not int or not 0 <= i < 100 for i in (rgb_index, ir_index)
               if i is not None) or rgb_index is None or rgb_index == ir_index:
            raise ValueError("Expected distinct DirectShow indices from 0 to 99")
        self.rgb_index, self.ir_index = rgb_index, ir_index
        self.opener, self.verify, self.clock, self.cancel = opener, verify, clock, cancel
        self.reports: dict[str, Report] = {}

    def _sample(self, index: int, key: str, rgb: bool):
        frames = []
        deadline = self.clock() + 3000
        if self.cancel():
            return Report("CANCELLED"), ()
        with self.opener(index) as (device, controls, read):
            readings = []
            proofs = []
            for index_in_sequence in range(4):  # discard one warmup, keep three
                if self.cancel() or self.clock() >= deadline:
                    return Report("CANCELLED_OR_TIMEOUT"), ()
                if self.verify:
                    proofs.append(self.verify(device, key, rgb))
                if rgb:
                    readings.append(controls())
                image = read()
                stamp = self.clock()
                if self.cancel() or stamp >= deadline:
                    return Report("CANCELLED_OR_TIMEOUT"), ()
                layout = _layout(image)
                h, w = image.shape[:2]
                if layout not in (("BGR8",) if rgb else ("GRAY8", "GRAY16")):
                    return Report("UNSUPPORTED_LAYOUT", layout, w, h), ()
                if index_in_sequence > 0:
                    bits = 16 if layout == "GRAY16" else 8
                    if proofs and proofs[0]:
                        bits = proofs[0].valid_bits
                    frames.append(Frame(w, h, layout, image.tobytes(), stamp, bits))
            if self.verify:
                proofs.append(self.verify(device, key, rgb))
            if rgb:
                readings.append(controls())

        control = readings[-1] if rgb else None
        stable = len(set(readings)) == 1 if rgb else None
        proof = proofs[0] if proofs else None
        valid = bool(proof and proof.response_validated and proof.key == key
                     and (proof.width, proof.height) == (w, h)
                     and all(p == proof for p in proofs))
        if rgb:
            # A constant get() result (especially zero) cannot prove manual exposure.
            valid = bool(valid and proof.manual_exposure and stable and control.exposure is not None
                         and control.gain is not None and proof.exposure == control.exposure
                         and proof.gain == control.gain)
        if valid and layout == "GRAY16":
            valid = all(value < (1 << proof.valid_bits) for frame in frames
                        for value in memoryview(frame.data).cast("H"))
        if not _valid(tuple(frames), rgb) or (rgb and len({f.data for f in frames}) == 1):
            return Report("INVALID_SEQUENCE", layout, w, h, control, stable), ()
        status = "VERIFIED" if valid else ("EXPOSURE_UNVERIFIED" if rgb else "IR_UNVERIFIED")
        report = Report(status, layout, w, h, control, stable, valid)
        return report, tuple(frames) if valid else ()

    def _attempt(self, index, key, rgb):
        try:
            report, frames = self._sample(index, key, rgb)
        except (ValueError, OSError) as error:
            code = str(error)
            report = Report(code if code in {"OPENCV_UNAVAILABLE", "CAMERA_UNAVAILABLE",
                                              "FRAME_UNAVAILABLE", "CAMERA_IO"} else "INVALID_STREAM")
            frames = ()
        self.reports["rgb" if rgb else "ir"] = report
        return frames

    def diagnose(self):
        self.reports.clear()
        self._attempt(self.rgb_index, "", True)
        if self.ir_index is not None and not self.cancel():
            self._attempt(self.ir_index, "", False)
        return {name: asdict(report) for name, report in self.reports.items()}

    def capture(self, profile: Profile, mode: Mode) -> Capture | None:
        self.reports.clear()
        if not self.verify or not profile.rgb_key:
            self.reports["rgb"] = Report("EXPOSURE_UNVERIFIED")
            return None
        rgb = self._attempt(self.rgb_index, profile.rgb_key, True)
        if not rgb or self.cancel():
            return None
        if mode == Mode.RGB:
            return Capture(rgb)
        ir = ()
        if profile.ir_key and self.ir_index is not None:
            ir = self._attempt(self.ir_index, profile.ir_key, False)
        if self.cancel():
            return None
        return Capture(rgb, ir, () if ir else ("IR_UNAVAILABLE",))


def _worker(pipe, rgb, ir):
    with pipe:
        pipe.send(CheckedCamera(rgb, ir).diagnose())


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local read-only check. Camera LEDs may light.")
    parser.add_argument("--open-camera", required=True, action="store_true")
    parser.add_argument("--rgb-index", required=True, type=int)
    parser.add_argument("--ir-index", type=int)
    args = parser.parse_args(argv)
    try:
        CheckedCamera(args.rgb_index, args.ir_index)
    except ValueError as exc:
        parser.error(str(exc))
    # A driver may block inside open/read/release. Only summaries cross the pipe.
    ctx = multiprocessing.get_context("spawn")
    receiver, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_worker, args=(sender, args.rgb_index, args.ir_index))
    with receiver, sender:
        process.start()
        sender.close()
        try:
            process.join(9)
            if process.is_alive():
                print('{"status":"DRIVER_TIMEOUT"}')
                return 2
            if process.exitcode or not receiver.poll():
                print('{"status":"CHECK_FAILED"}')
                return 2
            print(json.dumps(receiver.recv(), allow_nan=False))
            return 0
        finally:
            if process.is_alive():
                process.kill()
                process.join()
            process.close()


if __name__ == "__main__":
    raise SystemExit(main())
