# -*- coding: utf-8 -*-
"""Core utilities for key bitmask decoding, rate correction, and signal smoothing."""

import math
from dataclasses import dataclass
import numpy as np
from osrparse import Mod
from scipy.interpolate import CubicSpline
from scipy.stats import mode

MAX_SHOWTIME = 160
KPS_INTERVAL = 1000
CHECK_INTERVAL = 2
DPI = 300
INTERVAL_CRITERIA = 100
ERROR_CRITERIA = 20

_MIN_LOCAL_MAX_X = 5
_EMPTY_MODE_RETURN = ([], [])


@dataclass(frozen=True)
class AnalyzerSettings:
    """User-adjustable analysis and graph-output parameters."""

    max_showtime: int = MAX_SHOWTIME
    kps_interval: int = KPS_INTERVAL
    check_interval: int = CHECK_INTERVAL
    dpi: int = DPI
    interval_criteria: int = INTERVAL_CRITERIA
    error_criteria: int = ERROR_CRITERIA
    min_local_max_x: int = _MIN_LOCAL_MAX_X

    def __post_init__(self):
        bounds = {
            "max_showtime": (1, 10000),
            "kps_interval": (1, 60000),
            "check_interval": (1, 1000),
            "dpi": (50, 1200),
            "interval_criteria": (0, 10000),
            "error_criteria": (0, 100),
            "min_local_max_x": (0, 10000),
        }
        for name, (minimum, maximum) in bounds.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{name} must be an integer")
            if not minimum <= value <= maximum:
                raise ValueError(f"{name} must be between {minimum} and {maximum}")


DEFAULT_SETTINGS = AnalyzerSettings()


def resolve_settings(settings=None):
    """Return validated settings, using current defaults when none are supplied."""
    if settings is None:
        return DEFAULT_SETTINGS
    if not isinstance(settings, AnalyzerSettings):
        raise TypeError("settings must be an AnalyzerSettings instance")
    return settings


def find_ind_key(x=0, keyc=18):
    """Decode an integer mania key bitmask into a binary array of length `keyc`."""
    if keyc <= 0:
        return np.empty(0, dtype=int)
    mask = int(x)
    positions = np.arange(keyc, dtype=np.uint64)
    return ((np.uint64(mask) >> positions) & 1).astype(int)


def find_tot_key(info):
    """Determine the number of key lanes used in an osu!mania replay."""
    used_mask = 0
    for idx, event in enumerate(info.replay_data):
        keys_val = int(event.keys)
        if (event.time_delta == 0 and keys_val == 0) or idx < 3:
            continue
        used_mask |= keys_val

    return min(18, used_mask.bit_length())


def dt_ht_finder(info):
    """Return the time-scale corrector (2/3 for DT/NC, 4/3 for HT, else 1)."""
    mods = Mod(int(info.mods))
    if (Mod.DoubleTime in mods) or (Mod.Nightcore in mods):
        return 2 / 3
    if Mod.HalfTime in mods:
        return 4 / 3
    return 1


def _safe_mode_scalar(values):
    """Return the modal value from a 1D sequence across SciPy versions."""
    result = mode(values, keepdims=False)
    return float(np.atleast_1d(result.mode)[0])


def tot_smoother_function(x_results, y_results, keyc, corrector, settings=None):
    """Detect periodic press-time peaks and smooth distributions via cubic spline."""
    settings = resolve_settings(settings)
    if keyc <= 0 or not x_results:
        return _EMPTY_MODE_RETURN

    grid_count = math.ceil((settings.max_showtime + settings.check_interval) / corrector)
    wholeset = set(np.linspace(0, grid_count, grid_count) * corrector)
    for xs in x_results:
        wholeset |= set(xs)
    wholelist = sorted(wholeset)
    wholedict = dict.fromkeys(wholelist, 0.0)

    for i in range(min(keyc, len(x_results), len(y_results))):
        for x_val, y_val in zip(x_results[i], y_results[i]):
            wholedict[x_val] += y_val

    x_list = list(wholedict.keys())
    y_list = list(wholedict.values())

    max_check_idx = min(len(x_list) - 1, math.ceil(settings.max_showtime / corrector))
    local_maximum = []
    for i in range(1, max_check_idx + 1):
        window = y_list[
            max(0, i - settings.check_interval):(i + settings.check_interval + 1)
        ]
        if window and max(window) == y_list[i] and y_list[i] != 0:
            local_maximum.append(x_list[i])

    if len(local_maximum) < 2:
        return small_smoother_function(x_results, y_results, keyc, corrector, settings)

    local_diff = [local_maximum[i + 1] - local_maximum[i] for i in range(len(local_maximum) - 1)]
    local_diff = [local_maximum[0]] + local_diff
    total_mode = _safe_mode_scalar(local_diff)
    if total_mode <= 0:
        return small_smoother_function(x_results, y_results, keyc, corrector, settings)

    real_local_maximum = []
    before_i = 0
    period_error = 0.0

    if local_maximum[0] > total_mode:
        real_local_maximum.append(local_maximum[0])
        base_diff = [0.0, 0.0]
        used_checker = True
    else:
        base_diff = [local_maximum[0], local_maximum[0]]
        used_checker = False

    for i in range(1, len(local_maximum)):
        base_diff[1] += local_diff[i]
        if base_diff[1] <= total_mode:
            base_diff[0] = base_diff[1]
            used_checker = False
            before_i = i
        elif used_checker:
            real_local_maximum.append(local_maximum[i])
            if local_maximum[i] <= settings.interval_criteria:
                period_error += base_diff[1] / total_mode
            base_diff = [0.0, 0.0]
        elif base_diff[0] < total_mode - corrector * 2 and base_diff[1] < total_mode + corrector * 3:
            real_local_maximum.append(local_maximum[i])
            base_diff = [0.0, 0.0]
            used_checker = True
        elif base_diff[0] > total_mode - corrector * 3 and base_diff[1] > total_mode + corrector * 2:
            real_local_maximum.append(local_maximum[before_i])
            if local_diff[i] > total_mode:
                real_local_maximum.append(local_maximum[i])
                if (
                    local_maximum[i] <= settings.interval_criteria
                    and local_diff[i] > total_mode + corrector * 2
                ):
                    period_error += base_diff[1] / total_mode
                base_diff = [0.0, 0.0]
                used_checker = True
            else:
                base_diff = [local_diff[i], local_diff[i]]
                before_i = i
        elif y_list[x_list.index(local_maximum[before_i])] >= y_list[x_list.index(local_maximum[i])]:
            real_local_maximum.append(local_maximum[before_i])
            if local_diff[i] > total_mode:
                real_local_maximum.append(local_maximum[i])
                if (
                    local_maximum[i] <= settings.interval_criteria
                    and local_diff[i] > total_mode + corrector * 2
                ):
                    period_error += base_diff[1] / total_mode
                base_diff = [0.0, 0.0]
                used_checker = True
            else:
                base_diff = [local_diff[i], local_diff[i]]
                before_i = i
        else:
            real_local_maximum.append(local_maximum[i])
            base_diff = [0.0, 0.0]
            used_checker = True

    if period_error > settings.error_criteria or total_mode <= corrector * 2:
        anne_finder = 0
        real_local_maximum = (
            np.array([0, 1, 2, 3, 4, 5, 15, 35, 55, 75, 95, 115, 135, 155, 175, 195, 215, 235, 255, 275])
            * corrector
        ).tolist()
        negative_peak = np.array([5, 25, 45, 65, 85, 105, 125, 145, 165, 185, 205, 225, 245, 265]) * corrector
        positive_peak = np.array([15, 35, 55, 75, 95, 115, 135, 155, 175, 195, 215, 235, 255, 275]) * corrector

        x_arr = np.asarray(x_list)
        for target in negative_peak:
            idx = int(np.argmin(np.abs(x_arr - target)))
            if y_list[idx] <= 5:
                anne_finder += 1
        for target in positive_peak:
            idx = int(np.argmin(np.abs(x_arr - target)))
            if y_list[idx] > 5:
                anne_finder += 1
        if anne_finder <= 15:
            return small_smoother_function(x_results, y_results, keyc, corrector, settings)
    else:
        real_local_maximum = [
            x for x in real_local_maximum if x > settings.min_local_max_x
        ]
        if 0 not in real_local_maximum:
            real_local_maximum = (np.array([0, 1, 2, 3, 4, 5]) * corrector).tolist() + real_local_maximum

        last_period = 0
        while True:
            dummy_period = real_local_maximum[last_period] + total_mode
            diffs = [abs(val - dummy_period) for val in real_local_maximum]
            last_period = int(np.argmin(diffs))
            min_diff = diffs[last_period]

            put_period = len(real_local_maximum)
            for i, val in enumerate(real_local_maximum):
                if val > dummy_period:
                    put_period = i
                    break

            if min_diff > 2 * corrector and dummy_period <= settings.max_showtime:
                real_local_maximum.insert(put_period, dummy_period)
            if dummy_period > settings.max_showtime:
                break

        end_period = x_list[-1]
        for val in x_list:
            if val >= settings.max_showtime:
                end_period = val
                break
        if end_period not in real_local_maximum:
            real_local_maximum.append(end_period)

    real_local_maximum = sorted(set(real_local_maximum))
    if len(real_local_maximum) < 2:
        return small_smoother_function(x_results, y_results, keyc, corrector, settings)

    smooth_x_list = [np.array(real_local_maximum, dtype=float) for _ in range(keyc)]
    smooth_y_list = [np.zeros(len(real_local_maximum), dtype=float) for _ in range(keyc)]
    sample_count = 10 * (settings.max_showtime + 1) + 1
    real_smooth_x_list = [
        np.linspace(0, settings.max_showtime + 1, sample_count) for _ in range(keyc)
    ]
    real_smooth_y_list = [np.zeros(sample_count, dtype=float) for _ in range(keyc)]
    interval_x_list = [
        (real_local_maximum[i] + real_local_maximum[i + 1]) / 2
        for i in range(len(real_local_maximum) - 1)
    ]

    for i in range(min(keyc, len(x_results))):
        contain_x = 0
        for j in range(len(x_results[i])):
            x_val = x_results[i][j]
            y_val = y_results[i][j]
            while contain_x < len(interval_x_list) and x_val > interval_x_list[contain_x]:
                contain_x += 1

            if contain_x < len(interval_x_list) and x_val == interval_x_list[contain_x]:
                smooth_y_list[i][contain_x] += y_val / 2
                smooth_y_list[i][contain_x + 1] += y_val / 2
            else:
                smooth_y_list[i][contain_x] += y_val

        spline_func = CubicSpline(smooth_x_list[i], smooth_y_list[i])
        real_smooth_y_list[i] = spline_func(real_smooth_x_list[i]) / total_mode

    return real_smooth_x_list, real_smooth_y_list


def small_smoother_function(x_results, y_results, keyc, corrector, settings=None):
    """Apply a 3-point weighted moving average [1, 2, 1] / 4 to each key curve."""
    settings = resolve_settings(settings)
    tot_smooth_y_list = []
    tot_smooth_x_list = []
    target_len = math.ceil(settings.max_showtime / corrector)
    for idx in range(len(y_results)):
        x_arr = np.asarray(x_results[idx], dtype=float)
        y_arr = np.asarray(y_results[idx], dtype=float)
        usable_len = min(target_len, len(x_arr), len(y_arr))
        if usable_len == 0:
            tot_smooth_x_list.append(np.array([], dtype=float))
            tot_smooth_y_list.append(np.array([], dtype=float))
            continue

        padded_y = np.concatenate(([0.0], y_arr[:usable_len], [0.0]))
        smooth_y = np.convolve(padded_y, np.array([1.0, 2.0, 1.0]) / 4.0, mode="valid")
        tot_smooth_x_list.append(x_arr[:usable_len])
        tot_smooth_y_list.append(smooth_y)
    return tot_smooth_x_list, tot_smooth_y_list


def gradiant_finder(x_list, y_list):
    """Return the numerical gradient of `y_list`."""
    return x_list, np.gradient(y_list)


def kth_smallest(arr, K):
    """Find the K-th smallest value (1-indexed) in `arr`."""
    if K <= 0 or len(arr) == 0:
        raise ValueError("K should be over 0 and arr should not be empty")
    ordinal_msg = ("st", "nd", "rd")[K - 1] if 1 <= K <= 3 else "th"
    if len(arr) < K:
        raise IndexError(f"There's no {K}{ordinal_msg} value in array")
    values = np.asarray(arr)
    return float(np.partition(values, K - 1)[K - 1])


def graph_fft(x_list, y_list):
    """Compute the 1D discrete Fourier transform of `y_list`."""
    return x_list, np.fft.fft(y_list)


def small_filter(x_list, y_list, criteria=0.4, settings=None):
    """Return a binary mask of positive values in `y_list`."""
    settings = resolve_settings(settings)
    if len(y_list) > 0:
        sample = list(y_list[:settings.max_showtime])
        k_val = max(1, min(len(sample), int(settings.max_showtime * criteria)))
        _ = kth_smallest(sample, k_val)
    outy_list = [int(val > 0) for val in y_list]
    return x_list, outy_list
