"""Native-resolution partial strips on the original DORIS grid."""

import numpy as np
from scipy.ndimage import map_coordinates

from .facets import fac
from .orbit import xyz_llh
from .prediction import coefficients


def unit(z):
    return z / np.maximum(np.abs(z), 1.0e-12)


def rotate(z, model):
    return z * np.conj(model)


def single_surface(g, a, b, dem, nw, cfg, p, match_shape, y, x):
    """Only for double-weak phasors: one range-Doppler intersection, flagged."""
    frame = cfg["frame"]
    ly = frame["looks_y"]
    lx = frame["looks_x"]
    n = cfg["match_looks"]
    Y = 2 * (frame["y"] + (y + 0.5) * ly) / (match_shape[0] * n) - 1
    X = 2 * (frame["x"] + (x + 0.5) * lx) / (match_shape[1] * n) - 1
    line = frame["y"] + y * ly + (ly + 1) / 2 + n * (p[0] + p[1] * X + p[2] * Y)
    col = frame["x"] + x * lx + (lx + 1) / 2 + n * (p[3] + p[4] * X + p[5] * Y)
    hc, hs = cfg["height_center"], cfg["height_scale"]
    lo = np.full(len(x), hc - hs * 1.3)
    hi = np.full(len(x), hc + hs * 1.3)
    lat0, lon0, dy, dx = nw
    for _ in range(19):
        h = (lo + hi) / 2
        pt = g.ground(line, col, h)
        lat, lon, _, _ = xyz_llh(pt)
        hdem = map_coordinates(
            dem,
            [(lat0 - lat) / dy, (lon - lon0) / dx],
            order=1,
            mode="constant",
            cval=np.nan,
            prefilter=False,
        )
        lo, hi = np.where(hdem > h, h, lo), np.where(hdem > h, hi, h)
    flat = g.ground(line, col, 0.0)
    rb, tb, _ = b.slave_range(pt, b.first + (line - 1) * b.dt)
    db = rb - b.slave_range(flat, tb)[0]
    if a is None:
        dr = db
        wavelength = g.wavelength
    else:
        ra, ta, _ = a.slave_range(pt, a.first + (line - 1) * a.dt)
        da = ra - a.slave_range(flat, ta)[0]
        dr = db - da
        wavelength = a.wavelength
    q = np.exp(1j * 4 * np.pi / wavelength * dr)
    bad = (~np.isfinite(hdem)) | (~np.isfinite(q)) | (np.abs(hdem - h) > 1.0)
    q[bad] = 1 + 0j
    return q, bad


def project_strips(grid, cfg, dem, p, start, stop):
    """Project a strip. Grid conversions use the exact DORIS first sample and looks."""
    frame = cfg["frame"]
    ly, lx = frame["looks_y"], frame["looks_x"]
    W = frame["cols"]
    H = stop - start
    n = cfg["match_looks"]
    ry, rx = n / ly, n / lx
    cy = frame["y"] / ly + start
    cx = frame["x"] / lx
    mh, mw = grid["shape"]
    step = 8
    up = 5
    # Bound vertical radar motion from relief; allow for the fitted row bias.
    ypoly = grid["poly"][:, :, 2, :]
    yreach = np.max(np.sum(abs(ypoly), axis=-1))
    guard = max(5, int(np.ceil(ry * (sum(abs(v) for v in p[:3]) + yreach))) + 3)
    pad = (
        int(
            np.ceil(
                cfg["height_scale"] / (grid["dr"] * lx)
                + rx * (sum(abs(v) for v in p[3:]) + 2)
            )
        )
        + 5
    )
    xs = np.arange(-pad, W + pad + step, step)
    Y = (cy + np.arange(-guard, H + guard) + 0.5) / ry - 0.5
    X = (cx + xs + 0.5) / rx - 0.5
    co = coefficients(grid, Y, X, dem)
    return fac(
        co,
        dem,
        np.array(p),
        float(cfg["height_center"]),
        float(cfg["height_scale"]),
        float(grid["dr"] * lx),
        H,
        W,
        ry,
        rx,
        mh,
        mw,
        cy,
        cx,
        -pad,
        step,
        up,
        guard,
    )


def factor_block(g, a, b, cfg, dem, nw, table, p, coarse, obs, j):
    f = cfg["frame"]
    n = cfg["match_looks"]
    proj = project_strips(table, cfg, dem, p, j, j + len(obs))
    q = proj[:, :, 1] + 1j * proj[:, :, 2]
    weak = abs(q) < 0.10 * np.maximum(proj[:, :, 0], 1e-7)
    fold = proj[:, :, 3] > 0.01 * proj[:, :, 0]
    keep = obs != 0
    mask = np.where(keep, weak.astype("u1") + 2 * fold.astype("u1"), 4).astype("u1")
    iy, ix = np.nonzero(weak & keep)
    if len(iy):
        y = (f["y"] + (iy + j + 0.5) * f["looks_y"]) / n - 0.5
        x = (f["x"] + (ix + 0.5) * f["looks_x"]) / n - 0.5
        extra = map_coordinates(
            coarse, [y, x], order=1, mode="nearest", prefilter=False
        )
        fail = abs(extra) < 0.1
        q[iy, ix] = extra
        if np.any(fail):
            yy, xx = iy[fail], ix[fail]
            mask[yy, xx] |= 8
            for t in range(0, len(yy), 12000):
                k = slice(t, t + 12000)
                vals, bad = single_surface(
                    g, a, b, dem, nw, cfg, p, table["shape"], yy[k] + j, xx[k]
                )
                q[yy[k], xx[k]] = vals
                mask[yy[k][bad], xx[k][bad]] |= 16
    q = unit(q)
    q[~keep] = 0
    q[(mask & 16) != 0] = 1.0
    return q.astype("<c8"), mask
