"""Range-Doppler/DEM geometry for a DORIS interferogram, in ECEF metres."""

from datetime import datetime


import numpy as np

C = 299792458.0
A = 6378137.0
E2 = 6.6943799901413165e-3


def llh_xyz(lat, lon, h):
    lat = np.deg2rad(lat)
    lon = np.deg2rad(lon)
    n = A / np.sqrt(1 - E2 * np.sin(lat) ** 2)
    return np.stack(
        (
            (n + h) * np.cos(lat) * np.cos(lon),
            (n + h) * np.cos(lat) * np.sin(lon),
            (n * (1 - E2) + h) * np.sin(lat),
        ),
        axis=-1,
    )


def xyz_llh(x):
    lon = np.arctan2(x[..., 1], x[..., 0])
    p = np.hypot(x[..., 0], x[..., 1])
    lat = np.arctan2(x[..., 2], p * (1 - E2))
    for _ in range(6):
        n = A / np.sqrt(1 - E2 * np.sin(lat) ** 2)
        lat = np.arctan2(x[..., 2] + E2 * n * np.sin(lat), p)
    h = p / np.cos(lat) - n
    up = np.stack(
        (np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)), axis=-1
    )
    return np.rad2deg(lat), np.rad2deg(lon), h, up


class Scene:
    def __init__(self, d):
        self.cal_t = np.zeros(3)
        self.cal_r = np.zeros(3)

        def dt(s):
            return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)

        epoch = dt(d["first_line_utc"]).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        def sec(s):
            return (dt(s) - epoch).total_seconds()

        self.first = sec(d["first_line_utc"])
        self.dt = float(d["azimuth_time_interval_s"])
        self.rows = int(d["rows"])
        self.cols = int(d["cols"])
        self.r0 = float(d["slant_range_time_s"]) * C / 2
        self.dr = C / (2 * float(d["range_sampling_rate_hz"]))
        self.wavelength = C / float(d["radar_frequency_hz"])
        t = np.array([sec(n["time"]) for n in d["orbits"]])
        x = np.array([n["position_ecef_m"] for n in d["orbits"]], dtype=float)
        self.tc = t.mean()
        self.ts = (t.max() - t.min()) / 2
        self.coef = np.polynomial.polynomial.polyfit((t - self.tc) / self.ts, x, 5)
        self.velcoef = self.coef[1:] * np.arange(1, 6)[:, None] / self.ts
        self.acccoef = self.velcoef[1:] * np.arange(1, 5)[:, None] / self.ts
        self.orbit_fit_rms = float(np.sqrt(np.mean((self.orbit(t) - x) ** 2)))
        self.lat = np.full((2, 2), float(d["seed_lat"]))
        self.lon = np.full((2, 2), float(d["seed_lon"]))

    def orbit(self, t, derivative=0):
        coef = (self.coef, self.velcoef, self.acccoef)[derivative]
        return np.moveaxis(
            np.polynomial.polynomial.polyval((t - self.tc) / self.ts, coef), 0, -1
        )

    def coordinate_correction(self, line, pixel):
        return np.stack(
            (
                np.ones(np.broadcast_shapes(np.shape(line), np.shape(pixel))),
                np.broadcast_to(
                    (line - 1) / (self.rows - 1),
                    np.broadcast_shapes(np.shape(line), np.shape(pixel)),
                ),
                np.broadcast_to(
                    (pixel - 1) / (self.cols - 1),
                    np.broadcast_shapes(np.shape(line), np.shape(pixel)),
                ),
            ),
            axis=-1,
        )

    def image_time(self, line, pixel):
        return (
            self.first
            + (line - 1) * self.dt
            + np.sum(self.coordinate_correction(line, pixel) * self.cal_t, axis=-1)
        )

    def initial(self, line, pixel, height):
        fy = (line - 1) / (self.rows - 1)
        fx = (pixel - 1) / (self.cols - 1)
        weights = [(1 - fy) * (1 - fx), (1 - fy) * fx, fy * (1 - fx), fy * fx]
        lat = sum(w * v for w, v in zip(weights, self.lat.ravel()))
        lon = sum(w * v for w, v in zip(weights, self.lon.ravel()))
        return llh_xyz(lat, lon, height)

    def ground(self, line, pixel, height, initial=None):
        line, pixel, height = np.broadcast_arrays(
            np.asarray(line), np.asarray(pixel), np.asarray(height)
        )
        t = self.image_time(line, pixel)
        s = self.orbit(t)
        v = self.orbit(t, 1)
        vh = v / np.linalg.norm(v, axis=-1)[..., None]
        radius = (
            self.r0
            + (pixel - 1) * self.dr
            + np.sum(self.coordinate_correction(line, pixel) * self.cal_r, axis=-1)
        )
        x = self.initial(line, pixel, height) if initial is None else initial.copy()
        for _ in range(12):
            delta = x - s
            rr = np.linalg.norm(delta, axis=-1)
            lat, lon, h, up = xyz_llh(x)
            f = np.stack(
                (np.sum(vh * delta, axis=-1), rr - radius, h - height), axis=-1
            )
            jac = np.stack((vh, delta / rr[..., None], up), axis=-2)
            step = np.linalg.solve(jac, f[..., None])[..., 0]
            x -= step
            if np.max(np.abs(step)) < 1e-4:
                break
        if np.max(np.abs(step)) > 0.01:
            raise RuntimeError("Range-Doppler iteration did not converge")
        return x

    def slave_range(self, x, tguess):
        t = np.broadcast_to(tguess, x.shape[:-1]).copy()
        for _ in range(8):
            s = self.orbit(t)
            v = self.orbit(t, 1)
            acc = self.orbit(t, 2)
            d = x - s
            f = np.sum(v * d, axis=-1)
            fp = np.sum(acc * d - v * v, axis=-1)
            step = f / fp
            t -= step
            if np.max(np.abs(step)) < 1e-10:
                break
        s = self.orbit(t)
        return np.linalg.norm(x - s, axis=-1), t, s
