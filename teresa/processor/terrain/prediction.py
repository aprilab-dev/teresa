"""Lookup table and simulation. The interferogram is never opened here."""

import numpy as np

from .facets import accum, geo, inter
from .inputs import amplitude
from .matching import refine_patches, solve, warp


def surface_grid(g, a, b, cfg, shape, nw):
    H, W = shape
    lat0, lon0, dy, dx = nw
    n = cfg["match_looks"]
    hc, hs = cfg["height_center"], cfg["height_scale"]
    ext = int(hs / (n * g.dr) + 30)
    Y = np.linspace(-16, H + 16, 43)
    X = np.linspace(-ext, W + ext, 67)

    def sample(y, x, v):
        z = geo(g, a, b, n, hc, y, x, v * hs)
        z[..., 0] = (lat0 - z[..., 0]) * (1.0 / dy)
        z[..., 1] = (z[..., 1] - lon0) * (1.0 / dx)
        return z

    yy, xx = np.meshgrid(Y, X, indexing="ij")
    V = np.linspace(-1, 1, 5)
    values = np.stack([sample(yy, xx, v) for v in V])
    poly = np.einsum(
        "ij,j...->...i", np.linalg.inv(np.vander(V, 5, increasing=True)), values
    )
    S = inter(Y, X, poly)
    rng = np.random.default_rng(7812)
    y, x, v = rng.uniform([0.0, 0.0, -0.9], [H, W, 0.9], size=(2100, 3)).T
    actual = sample(y, x, v[:, None])
    pred = np.stack(
        [sum(t.ev(y, x) * v**k for k, t in enumerate(row)) for row in S], -1
    )
    err = np.max(abs(pred - actual), axis=0)
    if not np.isfinite(err).all() or max(err[2:4]) > 0.05 or err[4] > 0.05:
        raise ValueError(f"Coarse geometry failed interpolation check {err}")
    return dict(Y=Y, X=X, poly=poly, shape=shape, dr=g.dr, interp_error=err)


def coefficients(grid, ys, xs, dem):
    if (
        min(ys) < grid["Y"][0]
        or max(ys) > grid["Y"][-1]
        or min(xs) < grid["X"][0]
        or max(xs) > grid["X"][-1]
    ):
        raise ValueError(
            "Extrapolation requested, check range padding or matching grid"
        )
    S = inter(grid["Y"], grid["X"], grid["poly"])
    out = np.zeros((len(ys), len(xs), 6, 5), "f8")
    for i, row in enumerate(S):
        for k, f in enumerate(row):
            out[:, :, i, k] = f(ys, xs)
    for i, n in enumerate(dem.shape):
        b = out[:, :, i, 0]
        if not np.isfinite(b).all() or b.min() < 0 or b.max() >= n - 1:
            raise ValueError("DEM does not cover the geometry search margin")
    return out


def coarse(grid, cfg, dem):
    H, W = grid["shape"]
    up = 5
    sy = 2
    ys = np.arange(-8, H + 8, 1.0 / sy)
    xs = np.arange(grid["X"][0], grid["X"][-1], 1.0 / up)
    out = np.zeros((H, W, 5), "f4")
    for i in range(0, len(ys), 24):
        y = ys[i : i + 24]
        c = coefficients(grid, y, xs, dem)
        accum(
            c,
            dem,
            float(cfg["height_center"]),
            float(cfg["height_scale"]),
            y,
            float(xs[0]),
            up,
            float(grid["dr"] * cfg["match_looks"]),
            out,
        )
    for i in range(1, 5):
        out[:, :, i] /= np.maximum(out[:, :, 0], 1.0e-9)
    out[:, :, 0] /= up * sy
    return out


def align(g, a, b, cfg, nw, dem):
    n = cfg["match_looks"]
    obs = amplitude(cfg["master_iq"], (g.rows, g.cols), n)
    table = surface_grid(g, a, b, cfg, obs.shape, nw)
    simulation = coarse(table, cfg, dem)
    rows = refine_patches(obs, simulation[:, :, 0])
    fit, _ = solve(rows, mode=cfg.get("model", "auto"))
    rms = (
        [g.orbit_fit_rms, b.orbit_fit_rms]
        if a is None
        else [g.orbit_fit_rms, a.orbit_fit_rms, b.orbit_fit_rms]
    )
    fit.update(
        match_looks=n,
        shape=list(obs.shape),
        lookup_max_error=table["interp_error"].tolist(),
        rms_orbit_fit_m=rms,
    )
    if (
        fit["med_after"] > 1.5
        or fit["p90"] > 3.0
        or (fit["med_after"] >= fit["med_before"] and fit["med_after"] > 0.25)
    ):
        raise ValueError(
            "留出窗口误差偏大或没有改善。请检查主景方向、轨道与 DEM。"
        )
    z = warp(simulation[:, :, 1] + 1j * simulation[:, :, 2], fit["p"])
    coarse_factor = z / np.maximum(abs(z), 1.0e-12)
    return table, fit, coarse_factor
