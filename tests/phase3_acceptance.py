"""Combine phase three implementations without modifying any checkout."""
from pathlib import Path
import sys
import unittest

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / "src"))
import auto_brightness.hardware as hardware
import auto_brightness.metering as metering


def include(tree, package, module):
    if Path(package.__file__).with_name(module).exists():
        return []
    folder = root / tree / "src" / "auto_brightness" / package.__name__.split(".")[-1]
    if not (folder / module).exists():
        raise RuntimeError(f"Missing {module} in {tree}")
    package.__path__.insert(0, str(folder))
    return [p for p in (root / tree / "tests").glob("test_*.py")
            if not (root / "tests" / p.name).exists()]


if __name__ == "__main__":
    extra = include("hardware", hardware, "winrt.py")
    extra += include("learning", metering, "native.py")
    from phase2_acceptance import Pipeline
    from auto_brightness.metering.native import l8_to_gray, nv12_to_bgr
    from auto_brightness.contracts import Capture, Mode, Profile
    from auto_brightness.metering.service import FrameMeter
    from unittest.mock import Mock

    class NativePipeline(unittest.TestCase):
        def test_paired_native_bursts(self):
            camera = Mock()
            rgb = tuple(nv12_to_bgr(4, 4, bytes([128])*24, i) for i in range(3))
            ir = tuple(l8_to_gray(4, 4, bytes([64])*16, i+10) for i in range(3))
            camera.capture.return_value = Capture(rgb, ir)
            r = FrameMeter(camera).measure_dual(Profile("p", "d", "rgb", "ir"))
            self.assertEqual((r.mode, r.skew_ms), (Mode.DUAL, 10))
            self.assertAlmostEqual(r.ir, 64/255)
            camera.capture.assert_called_once()

    suite = unittest.TestSuite()
    for case in (Pipeline, NativePipeline):
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(case))
    suite.addTests(unittest.TestLoader().discover(str(root / "tests")))
    for path in extra:
        suite.addTests(unittest.TestLoader().discover(str(path.parent), pattern=path.name))
    raise SystemExit(not unittest.TextTestRunner().run(suite).wasSuccessful())
