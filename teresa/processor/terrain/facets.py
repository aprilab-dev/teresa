"""Range-Doppler simulation and projected-area quadrature on two grids."""

import math

import numba as nb
import numpy as np
from scipy.interpolate import RectBivariateSpline

from .orbit import xyz_llh


def geo(g, a, b, n, hc, dy, dx, dh):
    """Six fields for a grid of real terrain facets displaced along the local up vector."""
    y = 1.0 + (dy + 0.5) * n - 0.5
    x = 1.0 + (dx + 0.5) * n - 0.5
    pt = g.ground(y, x, hc)
    lat, lon, _, up = xyz_llh(pt)
    obs = pt + dh * up
    # compute range/time changes from true static ground target
    rg, tg, gp = g.slave_range(obs, g.image_time(y, x))
    rb, tb, _ = b.slave_range(obs, b.first + (y - 1) * b.dt)
    y2, x2 = y, x
    for _ in range(4):
        corr = g.coordinate_correction(y2, x2)
        y2 = (tg - g.first - np.sum(corr * g.cal_t, axis=-1)) / g.dt + 1
        x2 = (rg - g.r0 - np.sum(corr * g.cal_r, axis=-1)) / g.dr + 1
    flat_x = g.ground(y2, x2, 0.0)
    db = rb - b.slave_range(flat_x, tb)[0]
    if a is None:
        dr = db
        wavelength = g.wavelength
    else:
        ra, ta, _ = a.slave_range(obs, a.first + (y - 1) * a.dt)
        da = ra - a.slave_range(flat_x, ta)[0]
        dr = db - da
        wavelength = a.wavelength
    top = 4 * np.pi / wavelength * dr
    look = (gp - obs) / rg[..., None]
    theta = np.arccos(np.sum(look * up, axis=-1))
    return np.stack([lat, lon, (y2 - y) / n, (x2 - x) / n, top, theta], -1)


def inter(Y, X, poly):
    return [
        [RectBivariateSpline(Y, X, poly[:, :, k, c]) for c in range(1 if k < 2 else 5)]
        for k in range(6)
    ]


@nb.njit(fastmath=True)
def ev(C, j, v):
    return (((C[j, 4] * v + C[j, 3]) * v + C[j, 2]) * v + C[j, 1]) * v + C[j, 0]


@nb.njit(fastmath=True)
def accum(co, dem, mu, sc, ys, x0, ups, dx, out):
    """Area-weighted integration onto the matching grid (first moment, fold, height)."""
    H, W, _ = out.shape
    nc = co.shape[1]
    h = np.empty(nc)
    x = np.empty(nc)
    y = np.empty(nc)
    theta = np.empty(nc)
    phase = np.empty(nc)
    for r, az in enumerate(ys):
        for j in range(nc):
            C = co[r, j]
            u = C[0, 0]
            v = C[1, 0]
            iy = int(u)
            ix = int(v)
            fx = v - ix
            fy = u - iy
            hh = (1 - fy) * ((1 - fx) * dem[iy, ix] + fx * dem[iy, ix + 1]) + fy * (
                (1 - fx) * dem[iy + 1, ix] + fx * dem[iy + 1, ix + 1]
            )
            h[j] = hh
            b = (hh - mu) / sc
            y[j] = az + ev(C, 2, b)
            x[j] = x0 + j / ups + ev(C, 3, b)
            phase[j] = ev(C, 4, b)
            theta[j] = ev(C, 5, b)
        # projected illuminated area under constant gamma0. Remove local back-facing facets.
        for j in range(1, nc - 1):
            yy = y[j]
            xx = x[j]
            if yy <= -1 or yy >= H or xx <= -1 or xx >= W:
                continue
            i = math.floor(yy)
            k = math.floor(xx)
            grad = (h[j + 1] - h[j - 1]) * math.sin(theta[j]) * ups / (2 * dx)
            area = max(0, 1 + math.tan(theta[j]) * grad)
            fold = 1.0 if x[j + 1] < x[j - 1] else 0.0
            re = math.cos(phase[j])
            im = math.sin(phase[j])
            for u in range(i, i + 2):
                if u < 0 or u >= H:
                    continue
                for v in range(k, k + 2):
                    if v < 0 or v >= W:
                        continue
                    w = area * (1.0 - abs(u - yy)) * (1.0 - abs(v - xx))
                    out[u, v, 0] += w
                    out[u, v, 1] += w * re
                    out[u, v, 2] += w * im
                    out[u, v, 3] += w * fold
                    out[u, v, 4] += w * h[j]


@nb.njit(fastmath=True, parallel=True)
def fac(
    co, dem, p, mu, sc, dx, ny, nx, ry, rx, match_h, match_w, yo, xo, x0, ds, ups, guard
):
    """Rasterize each output row strip with a guard band to avoid seams."""
    out = np.zeros((ny, nx, 4), np.float32)
    lanes = min(ny, nb.get_num_threads())
    for n in nb.prange(lanes):
        lower = ny * n // lanes
        upper = ny * (n + 1) // lanes
        nc = (co.shape[1] - 1) * ds * ups
        h = np.empty(nc)
        x = np.empty(nc)
        y = np.empty(nc)
        th = np.empty(nc)
        phi = np.empty(nc)
        for az in range(lower - guard, upper + guard):
            yy = 2 * (az + yo + 0.5) / (match_h * ry) - 1
            for j in range(nc):
                idx = j // (ds * ups)
                f = j / (ds * ups) - idx
                cc = co[az + guard, idx]
                cn = co[az + guard, idx + 1]
                u = (1 - f) * cc[0, 0] + f * cn[0, 0]
                v = (1 - f) * cc[1, 0] + f * cn[1, 0]
                iy = int(u)
                ix = int(v)
                fu = u - iy
                fv = v - ix
                a = (1 - fu) * ((1 - fv) * dem[iy, ix] + fv * dem[iy, ix + 1]) + fu * (
                    (1 - fv) * dem[iy + 1, ix] + fv * dem[iy + 1, ix + 1]
                )
                h[j] = a
                g = (a - mu) / sc
                xraw = x0 + j / ups + rx * ((1 - f) * ev(cc, 3, g) + f * ev(cn, 3, g))
                yraw = az + ry * ((1 - f) * ev(cc, 2, g) + f * ev(cn, 2, g))
                xnorm = 2 * (xraw + xo + 0.5) / (match_w * rx) - 1
                x[j] = xraw - rx * (p[3] + p[4] * xnorm + p[5] * yy)
                y[j] = yraw - ry * (p[0] + p[1] * xnorm + p[2] * yy)
                th[j] = (1 - f) * ev(cc, 5, g) + f * ev(cn, 5, g)
                phi[j] = (1 - f) * ev(cc, 4, g) + f * ev(cn, 4, g)
            for j in range(1, nc - 1):
                xj = x[j]
                yj = y[j]
                if yj <= lower - 1 or yj >= upper or xj <= -1 or xj >= nx:
                    continue
                ystart = math.floor(yj)
                xstart = math.floor(xj)
                grad = (h[j + 1] - h[j - 1]) * math.sin(th[j]) * ups / (2 * dx)
                area = max(0.0, 1 + math.tan(th[j]) * grad) / ups
                re = math.cos(phi[j])
                im = math.sin(phi[j])
                fold = 1.0 if x[j + 1] < x[j - 1] else 0.0
                for a in range(ystart, ystart + 2):
                    if a < lower or a >= upper:
                        continue
                    for b in range(xstart, xstart + 2):
                        if b < 0 or b >= nx:
                            continue
                        w = area * (1.0 - abs(a - yj)) * (1.0 - abs(b - xj))
                        out[a, b, 0] += w
                        out[a, b, 1] += w * re
                        out[a, b, 2] += w * im
                        out[a, b, 3] += w * fold
    return out
