"""Spot deltas with a fixed continuous yield implied by broker dividend PV."""

from dataclasses import dataclass

import numpy as np

from . import black76


@dataclass(frozen=True)
class SpotDelta:
    rate: float
    yield_: np.ndarray
    american: bool

    def delta(self, spot, strike, is_call, *, years, iv, discount=None):
        if not self.american:
            forward = spot * np.exp((self.rate - self.yield_) * years)
            return black76.delta_array(
                forward, strike, years, iv, is_call, np.exp(-self.yield_ * years)
            )
        return self._american_delta(spot, strike, is_call, years, iv)

    def _american_delta(self, spot, strike, is_call, years, iv):
        # Jarrow-Rudd equal-probability tree. Matching the one-step forward in
        # the drift keeps probabilities valid even at low IV or high carry.
        steps = 128
        dt = years / steps
        width = iv * np.sqrt(dt)
        drift = (self.rate - self.yield_) * dt - np.log(np.cosh(width))
        discount = np.exp(-self.rate * dt)
        direction = np.where(is_call, 1, -1)

        def nodes(level):
            offset = 2 * np.arange(level + 1) - level
            return spot * np.exp(level * drift + offset[:, None] * width)

        time_step = dt
        prices = nodes(steps - 1)
        # European last step smooths the expiry kink for IV and time bumps.
        forward = prices * np.exp((self.rate - self.yield_) * time_step)
        d1 = black76.d1_array(forward, strike, time_step, iv)
        d2 = d1 - width
        values = (
            discount
            * direction
            * (
                forward * black76.norm_cdf_array(direction * d1)
                - strike * black76.norm_cdf_array(direction * d2)
            )
        )
        values = np.maximum(values, direction * (prices - strike))
        for level in range(steps - 2, 0, -1):
            values = np.maximum(
                discount * (values[:-1] + values[1:]) / 2,
                direction * (nodes(level) - strike),
            )
        continuation = discount * (values[0] + values[1]) / 2
        down, up = nodes(1)
        return np.where(
            direction * (spot - strike) > continuation,
            direction,
            (values[1] - values[0]) / (up - down),
        )

    def sensitivities(self, delta, years, iv):
        iv_bump = np.minimum(0.001, iv / 2)
        time_bump = np.minimum(0.1 / 365, years / 2)
        vanna = (
            delta(years=years, iv=iv + iv_bump) - delta(years=years, iv=iv - iv_bump)
        ) / (2 * iv_bump)
        charm = (
            delta(years=years - time_bump, iv=iv)
            - delta(years=years + time_bump, iv=iv)
        ) / (2 * time_bump)
        return vanna, charm
