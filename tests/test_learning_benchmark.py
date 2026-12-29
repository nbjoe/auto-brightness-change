"""Manual microbenchmark: PYTHONPATH=src python tests/test_learning_benchmark.py."""
from random import Random
from statistics import median, quantiles
from struct import pack
from timeit import repeat

from auto_brightness.contracts import Frame
from auto_brightness.metering.service import frame_stats


def benchmark():
    rng = Random(42)
    width, height = 320, 240
    n = width * height
    frames = (
        Frame(width, height, "BGR8", rng.randbytes(n * 3), 0),
        Frame(width, height, "GRAY8", rng.randbytes(n), 0),
        Frame(width, height, "GRAY16", pack(f"<{n}H", *[rng.getrandbits(12)
                                                       for _ in range(n)]), 0, 12),
    )
    for frame in frames:
        frame_stats(frame)
        times = [1000*t for t in repeat(lambda: frame_stats(frame), number=1, repeat=50)]
        p95 = quantiles(times, n=100, method="inclusive")[94]
        print(f"{frame.format}/{frame.valid_bits} {width}x{height} n=50 "
              f"median={median(times):.2f} ms P95={p95:.2f} ms")


if __name__ == "__main__":
    benchmark()
