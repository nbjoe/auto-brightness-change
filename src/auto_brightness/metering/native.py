"""Packed top-down native buffers for metering. No device access.

Assume BT.709 limited-range NV12 (Y 16..235, interleaved CbCr 16..240
centered at 128), one chroma pair per 2x2 block. L8 uses all eight bits.
The adapter must remove row padding and plane gaps before calling.
Sample pixel centers on a grid of at most 320 on the long edge. This is
nearest-neighbor metering, without antialiasing or chroma interpolation.
"""
from ..contracts import Frame

try:
    import numpy as _np
except ImportError:
    _np = None


def _layout(width: int, height: int, data: bytes, t_ms: int, *, nv12: bool):
    if (type(width) is not int or type(height) is not int or min(width, height) < 1
            or type(t_ms) is not int or t_ms < 0):
        raise ValueError("Invalid dimensions or timestamp")
    if nv12 and (width % 2 or height % 2):
        raise ValueError("NV12 requires even dimensions")
    size = width * height
    if not isinstance(data, bytes) or len(data) != (size + size//2 if nv12 else size):
        raise ValueError("Expected tightly packed bytes")
    longest = max(width, height)

    def axis(length):
        count = max(1, (length * min(320, longest) + longest//2) // longest)
        return [(2*i+1)*length // (2*count) for i in range(count)]

    return axis(width), axis(height)


def _channels(y, u, v):
    # Q16 inverse matrix for Kr=.2126, Kb=.0722. Round before clipping.
    base = 76309 * (y-16) + 32768
    u, v = u-128, v-128
    return ((base + 138438*u) >> 16,
            (base - 13975*u - 34925*v) >> 16,
            (base + 117489*v) >> 16)


def nv12_to_bgr(width: int, height: int, data: bytes, t_ms: int) -> Frame:
    """Convert packed limited-range NV12 to sampled full-range BGR8."""
    xs, ys = _layout(width, height, data, t_ms, nv12=True)
    start = width * height
    if _np is not None:
        # Index before widening. Only sampled pixels need signed arithmetic.
        src = _np.frombuffer(data, dtype=_np.uint8)
        x = _np.asarray(xs)
        y = _np.asarray(ys)[:, None]
        uv = start + (y//2)*width + (x//2)*2
        channels = _channels(*(src[i].astype(_np.int32) for i in (y*width+x, uv, uv+1)))
        packed = _np.stack(channels, axis=-1).clip(0, 255).astype(_np.uint8).tobytes()
    else:
        buf = bytearray()
        for row in ys:
            uv_row = start + (row//2)*width
            for col in xs:
                uv = uv_row + (col//2)*2
                for c in _channels(data[row*width+col], data[uv], data[uv+1]):
                    buf.append(0 if c < 0 else 255 if c > 255 else c)
        packed = bytes(buf)
    return Frame(len(xs), len(ys), "BGR8", packed, t_ms)


def l8_to_gray(width: int, height: int, data: bytes, t_ms: int) -> Frame:
    """Preserve full-range L8 intensities, including zero IR."""
    xs, ys = _layout(width, height, data, t_ms, nv12=False)
    if len(xs) != width or len(ys) != height:
        data = bytes(data[row*width+col] for row in ys for col in xs)
    return Frame(len(xs), len(ys), "GRAY8", data, t_ms)
