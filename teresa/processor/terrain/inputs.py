import numpy as np
from pathlib import Path


def amplitude(path, shape, n):
    """Mean magnitude, with edge replication only in the last partial matching cell."""
    path = Path(path)
    h, w = shape
    if path.stat().st_size == h * w * 8:
        iq = np.memmap(path, "<c8", "r", shape=(h, w))
    elif path.suffix.lower() == ".npy":
        iq = np.load(path, mmap_mode="r", allow_pickle=False)
        if iq.shape != shape or not np.iscomplexobj(iq):
            raise ValueError("Master .npy must be the native 2-D complex SLC")
    else:
        if path.stat().st_size != h * w * 4:
            raise ValueError("Expected headerless interleaved little-endian I,Q int16")
        iq = np.memmap(path, "<i2", "r", shape=(h, w, 2))
    result = np.empty(((h + n - 1) // n, (w + n - 1) // n), "f4")
    for y in range(0, h, 48 * n):
        v = iq[y : y + 48 * n]
        if v.ndim == 3:
            v = v.astype("f4")
            a = np.hypot(v[:, :, 0], v[:, :, 1])
        else:
            a = np.abs(v).astype("f4")
        if not np.isfinite(a).all():
            raise ValueError("Non-finite master SLC")
        a = np.pad(a, ((0, (-len(a)) % n), (0, (-w) % n)), mode="edge")
        result[y // n : y // n + 48] = a.reshape(len(a) // n, n, -1, n).mean((1, 3))
    return result
