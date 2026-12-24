"""The fit takes two real amplitudes. No interferometric phases enter this module."""

import numpy as np
from scipy.ndimage import map_coordinates, uniform_filter
from scipy.signal import fftconvolve


def texture(a):
    b = a - uniform_filter(a, 43)
    return np.clip(
        b / (0.06 + np.sqrt(np.maximum(0.0, uniform_filter(b * b, 51)))), -2.5, 2.5
    )


def peak_correction(values):
    a, b, c = values
    return np.clip(0.5 * (a - c) / (a + c - 2 * b + 1.0e-12), -0.5, 0.5)


def refine_patches(master, sim_power, divisions=12, search=(12, 16)):
    if master.ndim != 2 or sim_power.shape != master.shape:
        raise ValueError("Unequal matching grid shapes")
    if np.iscomplexobj(master) or np.iscomplexobj(sim_power):
        raise ValueError("Real amplitude/power only")
    H, W = master.shape
    a = texture(np.log(np.maximum(master, 0.01)))
    b = texture(np.log(np.maximum(sim_power, 0.04)) * 0.5)
    radius = min(115, min(H, W) // (2 * divisions) - 4)
    my, mx = search
    if radius <= max(my, mx) + 1:
        raise ValueError("Matching grid too small for search window")
    rows = []
    for iy in range(divisions):
        for ix in range(divisions):
            y, x = int(H * (iy + 0.5) / divisions), int(W * (ix + 0.5) / divisions)
            sl = np.s_[y - radius : y + radius, x - radius : x + radius]
            A, B = a[sl], b[sl]
            cc = fftconvolve(B, A[::-1, ::-1], mode="same") / max(
                0.01, np.linalg.norm(A) * np.linalg.norm(B)
            )
            c = cc[radius - my : radius + my + 1, radius - mx : radius + mx + 1]
            j, k = np.unravel_index(c.argmax(), c.shape)
            v = (
                j
                - my
                + (peak_correction(c[j - 1 : j + 2, k]) if 0 < j < 2 * my else 0.0)
            )
            u = (
                k
                - mx
                + (peak_correction(c[j, k - 1 : k + 2]) if 0 < k < 2 * mx else 0.0)
            )
            if j == 0 or k == 0 or j == 2 * my or k == 2 * mx:
                # Saturated at the search boundary. Keep this record for diagnostics.
                c[j, k] = 0.0
            rows.append(
                [
                    2 * (y + 0.5) / H - 1,
                    2 * (x + 0.5) / W - 1,
                    v,
                    u,
                    c[j, k],
                    (iy + 2 * ix) % 4 == 2,
                    c[my, mx],
                ]
            )
    return np.asarray(rows)


def solve(rows, threshold=0.16, mode="auto"):
    hot = rows[:, 4] > threshold
    train = hot & (rows[:, 5] == 0)
    check = hot & (rows[:, 5] == 1)
    X = np.stack((np.ones(len(rows)), rows[:, 1], rows[:, 0]), axis=-1)
    if train.sum() < 6 or check.sum() < 4 or np.linalg.matrix_rank(X[train]) < 3:
        raise ValueError(
            "可靠的幅度匹配点太少或集中在一条线上。请核对 DEM、轨道、主景和成像范围。"
        )
    # Do not infer a spatial trend from a few points grouped along a ridge.
    # Selection consults training coordinates only, never the measured IFG.
    sectors = np.unique(
        (rows[train, 0] >= 0).astype(int) * 2 + (rows[train, 1] >= 0)
    ).size
    cond = float(np.linalg.cond(X[train]))
    if mode not in ("auto", "affine", "translation"):
        raise ValueError("MODEL 仅可选 auto、affine、translation")
    affine = mode == "affine" or (
        mode == "auto" and train.sum() >= 16 and sectors == 4 and cond <= 5
    )
    if not affine:
        X = X[:, :1]
    base = rows[:, 4] ** 2 * train
    w = base.copy()
    for _ in range(16):
        p = np.linalg.solve(X.T @ (w[:, None] * X), X.T @ (w[:, None] * rows[:, 2:4]))
        fit = X @ p
        error = np.linalg.norm(fit - rows[:, 2:4], axis=1)
        w = base / np.sqrt(1 + (error / 0.4) ** 2)
    before = np.linalg.norm(rows[check, 2:4], axis=1)
    if not affine:
        p = np.vstack((p, np.zeros((2, 2))))
    stats = dict(
        model="affine" if affine else "translation",
        condition=cond,
        training_quadrants=int(sectors),
        train=int(train.sum()),
        held=int(check.sum()),
        threshold=threshold,
        med_before=float(np.median(before)),
        med_after=float(np.median(error[check])),
        p90=float(np.percentile(error[check], 90)),
        p=p.T.ravel().tolist(),
    )
    return stats, np.c_[rows, fit, error]


def coordinates(p, shape):
    H, W = shape
    y, x = np.ogrid[:H, :W]
    X = 2 * (x + 0.5) / W - 1
    Y = 2 * (y + 0.5) / H - 1
    return [y + p[0] + p[1] * X + p[2] * Y, x + p[3] + p[4] * X + p[5] * Y]


def warp(a, p):
    """Pullback convention: sample simulation at observation + offset."""
    return map_coordinates(
        a, coordinates(p, a.shape), order=1, mode="nearest", prefilter=False
    )
