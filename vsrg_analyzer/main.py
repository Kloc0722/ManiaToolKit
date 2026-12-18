# -*- coding: utf-8 -*-
"""
osu!mania replay (.osr) analyzer and graph generator.

Created on Wed Jun 23 00:32:44 2021
@author: Transcendence
"""

import argparse
import csv
import math
from pathlib import Path
import numpy as np
import osrparse

try:
    from .base import (
        resolve_settings,
        dt_ht_finder,
        find_ind_key,
        find_tot_key,
        tot_smoother_function,
    )
    from .graph import (
        kps_press_draw,
        kps_press_split_draw,
        press_draw,
        realtime_press_draw,
        realtime_press_scatter_draw,
        replay_comparison_draw,
        zero_press_draw,
    )
except ImportError:
    from base import (
        resolve_settings,
        dt_ht_finder,
        find_ind_key,
        find_tot_key,
        tot_smoother_function,
    )
    from graph import (
        kps_press_draw,
        kps_press_split_draw,
        press_draw,
        realtime_press_draw,
        realtime_press_scatter_draw,
        replay_comparison_draw,
        zero_press_draw,
    )


VALID_MODES = tuple(range(7))
VALID_REALTIME_STYLES = ("classic", "scatter", "both")
VALID_KPS_STYLES = ("classic", "split", "both")
SUMMARY_FIELDS = (
    "replay_file",
    "player",
    "mods",
    "beatmap_hash",
    "lane",
    "press_count",
    "press_median_ms",
    "press_p90_ms",
    "press_mean_abs_dev_ms",
    "release_count",
    "release_median_ms",
    "peak_kps",
)


def _iter_valid_frames(info):
    """Yield replay frames after skipping initial calibration and empty zero frames."""
    for idx, event in enumerate(info.replay_data):
        if (event.time_delta == 0 and int(event.keys) == 0) or idx < 3:
            continue
        yield event


def _collect_durations(info, keyc, release_mode=False, track_playtime=False):
    """Collect per-key press (or release) durations, optionally with timestamps."""
    playtime = 0
    onset = np.zeros(keyc, dtype=int)
    timeset = np.zeros(keyc, dtype=float)
    pressset = [[] for _ in range(keyc)]
    whattimeset = [[] for _ in range(keyc)]

    for event in _iter_valid_frames(info):
        playtime += event.time_delta
        pressed = find_ind_key(event.keys, keyc)
        r_onset = (1 - pressed) if release_mode else pressed
        timeset += onset * event.time_delta

        for lane, state in enumerate(r_onset):
            trigger = (onset[lane] == 0 and state != 0) if release_mode else (onset[lane] != 0 and state == 0)
            if trigger:
                pressset[lane].append(int(timeset[lane]))
                timeset[lane] = 0
                if track_playtime:
                    whattimeset[lane].append(int(playtime))
        onset = r_onset

    return pressset, whattimeset


def press_analyze(info, keyc, mode_1, settings=None):
    """Analyze per-key press (mode 0) or release (mode 1) duration histograms."""
    settings = resolve_settings(settings)
    corrector = dt_ht_finder(info)
    if keyc <= 0:
        return [], [], corrector

    pressset, _ = _collect_durations(info, keyc, release_mode=(mode_1 == 1), track_playtime=False)
    min_bins = math.ceil(
        (settings.max_showtime + settings.check_interval) / corrector
    )

    basetime = []
    presstime = []
    for lane_durations in pressset:
        maxpress = max(lane_durations) if lane_durations else 0
        span = max(min_bins, maxpress)
        x_arr = np.linspace(0, span, span + 1) * corrector
        durations = np.asarray(
            [dur for dur in lane_durations if 0 <= dur <= span],
            dtype=int,
        )
        y_arr = np.bincount(durations, minlength=span + 1).astype(float)
        basetime.append(x_arr)
        presstime.append(y_arr)

    return basetime, presstime, corrector


def realtime_press_analyze(info, keyc, mode_1):
    """Analyze per-key press (mode 2) or release (mode 3) durations over play time."""
    corrector = dt_ht_finder(info)
    if keyc <= 0:
        return [], [], corrector, 0.0

    pressset, whattimeset = _collect_durations(
        info, keyc, release_mode=(mode_1 == 3), track_playtime=True
    )

    maxtime = 0.0
    time_arrays = []
    press_arrays = []
    for lane_times, lane_durations in zip(whattimeset, pressset):
        if lane_times:
            t_arr = np.array(lane_times, dtype=float) / 1000.0 * corrector
            p_arr = np.array(lane_durations, dtype=float) * corrector
            maxtime = max(maxtime, float(np.max(t_arr)))
        else:
            t_arr = np.array([], dtype=float)
            p_arr = np.array([], dtype=float)
        time_arrays.append(t_arr)
        press_arrays.append(p_arr)

    return time_arrays, press_arrays, corrector, maxtime


def kps_analyze(info, keyc, mode_1, settings=None):
    """Compute per-key rolling KPS over the configured real-time window."""
    settings = resolve_settings(settings)
    corrector = dt_ht_finder(info)
    if keyc <= 0:
        return np.array([0.0]), [], corrector, 0.0

    playtime = 0
    whattimeset = [[] for _ in range(keyc)]
    onset = np.zeros(keyc, dtype=int)
    maxtime_ms = 0
    mintime_ms = 0

    for idx, event in enumerate(info.replay_data):
        if event.time_delta == 0 or idx < 3:
            continue
        playtime += event.time_delta
        r_onset = find_ind_key(event.keys, keyc)
        for lane, state in enumerate(r_onset):
            if onset[lane] == 0 and state != 0:
                t_ms = int(playtime)
                whattimeset[lane].append(t_ms)
                maxtime_ms = max(maxtime_ms, t_ms)
                mintime_ms = min(mintime_ms, t_ms)
        onset = r_onset

    # Convert the configured real-time window to replay-time milliseconds.
    window_ms = max(1, round(settings.kps_interval / corrector))
    total_len = abs(mintime_ms) + maxtime_ms + window_ms + 1
    timeset_sec = (np.linspace(mintime_ms, maxtime_ms + window_ms, total_len) / 1000.0) * corrector

    kpsset = []
    for lane_times in whattimeset:
        diff = np.zeros(total_len + 1, dtype=float)
        for t_ms in lane_times:
            start = t_ms + abs(mintime_ms)
            end = min(total_len, start + window_ms)
            diff[start] += 1.0
            diff[end] -= 1.0
        kpsset.append(np.cumsum(diff[:-1]))

    maxtime_sec = float(timeset_sec[-1]) if len(timeset_sec) > 0 else 0.0
    return timeset_sec, kpsset, corrector, maxtime_sec


def zero_finder(info, keyc, mode_1):
    """Detect frames with time_delta == 0 across the replay (x-axis in seconds)."""
    playtime_ms = 0.0
    timeset_sec = []
    zeroset = []
    corrector = dt_ht_finder(info)

    for idx, event in enumerate(info.replay_data):
        if idx < 3:
            continue
        if event.time_delta == 0:
            timeset_sec.append(playtime_ms / 1000.0)
            zeroset.append(1)
        else:
            playtime_ms += event.time_delta * corrector
            timeset_sec.append(playtime_ms / 1000.0)
            zeroset.append(0)

    maxtime_sec = timeset_sec[-1] if timeset_sec else 0.0
    return timeset_sec, zeroset, corrector, maxtime_sec


def summarize_replay(replay_path, settings=None):
    """Return one performance-summary row per detected lane and its beatmap hash."""
    settings = resolve_settings(settings)
    info = osrparse.Replay.from_path(replay_path)
    keyc = find_tot_key(info)
    if keyc <= 0:
        return [], str(info.beatmap_hash)

    corrector = dt_ht_finder(info)
    press_durations, _ = _collect_durations(info, keyc)
    release_intervals, _ = _collect_durations(info, keyc, release_mode=True)
    _, kps_by_lane, _, _ = kps_analyze(info, keyc, 4, settings)

    rows = []
    for lane in range(keyc):
        presses = np.asarray(press_durations[lane], dtype=float) * corrector
        releases = np.asarray(release_intervals[lane], dtype=float) * corrector
        kps = np.asarray(kps_by_lane[lane], dtype=float)
        press_median = float(np.median(presses)) if presses.size else None
        rows.append(
            {
                "replay_file": Path(replay_path).name,
                "player": info.username or "",
                "mods": int(info.mods),
                "beatmap_hash": str(info.beatmap_hash),
                "lane": lane + 1,
                "press_count": int(presses.size),
                "press_median_ms": round(press_median, 3) if press_median is not None else "",
                "press_p90_ms": round(float(np.percentile(presses, 90)), 3) if presses.size else "",
                "press_mean_abs_dev_ms": (
                    round(float(np.mean(np.abs(presses - np.mean(presses)))), 3)
                    if presses.size
                    else ""
                ),
                "release_count": int(releases.size),
                "release_median_ms": (
                    round(float(np.median(releases)), 3) if releases.size else ""
                ),
                "peak_kps": round(float(np.max(kps)), 3) if kps.size else "",
            }
        )
    return rows, str(info.beatmap_hash)


def write_summary_csv(rows, output_path):
    """Write per-lane replay summary rows to a UTF-8 CSV file."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=SUMMARY_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return output_path


def compare_replays(replay_paths, output_dir=None, cancel_event=None, settings=None):
    """Create a lane-by-lane median press-duration comparison for one beatmap."""
    settings = resolve_settings(settings)
    if len(replay_paths) < 2:
        raise ValueError("Select at least two replay files to compare")

    replay_series = []
    beatmap_hash = None
    for replay_path in replay_paths:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Replay comparison was cancelled")
        rows, replay_hash = summarize_replay(replay_path, settings)
        if beatmap_hash is None:
            beatmap_hash = replay_hash
        elif replay_hash != beatmap_hash:
            raise ValueError("Replay comparison requires files from the same beatmap")
        if not rows:
            raise ValueError(f"Replay contains no detected lanes: {replay_path}")

        replay_series.append(
            {
                "file": Path(replay_path).stem,
                "player": rows[0]["player"] or Path(replay_path).stem,
                "mods": rows[0]["mods"],
                "lane_medians": [
                    row["press_median_ms"] if row["press_median_ms"] != "" else None
                    for row in rows
                ],
                "sample_counts": [row["press_count"] for row in rows],
            }
        )

    return replay_comparison_draw(replay_series, beatmap_hash, output_dir, settings)


def presssaver(
    mapdir,
    mode_1=0,
    was=None,
    output_dir=None,
    realtime_style="both",
    kps_style="both",
    settings=None,
):
    """Analyze a single .osr replay file according to `mode_1` and save the graph."""
    settings = resolve_settings(settings)
    if mode_1 not in VALID_MODES:
        raise ValueError(f"Invalid mode {mode_1}; expected one of {VALID_MODES}")
    if realtime_style not in VALID_REALTIME_STYLES:
        raise ValueError(
            f"Invalid realtime_style {realtime_style!r}; expected one of {VALID_REALTIME_STYLES}"
        )
    if kps_style not in VALID_KPS_STYLES:
        raise ValueError(
            f"Invalid kps_style {kps_style!r}; expected one of {VALID_KPS_STYLES}"
        )

    info = osrparse.Replay.from_path(mapdir)
    keyc = find_tot_key(info)
    totf = ""

    if mode_1 < 2:
        x_results, y_results, corrector = press_analyze(
            info, keyc, mode_1, settings
        )
        return press_draw(
            mapdir,
            keyc,
            info,
            corrector,
            x_results,
            y_results,
            mode_1,
            totf,
            output_dir=output_dir,
            settings=settings,
        )
    if mode_1 < 4:
        x_results, y_results, corrector, maxtime = realtime_press_analyze(
            info, keyc, mode_1
        )
        classic_path = None
        scatter_path = None
        if realtime_style in ("classic", "both"):
            classic_path = realtime_press_draw(
                mapdir,
                keyc,
                info,
                corrector,
                x_results,
                y_results,
                maxtime,
                mode_1,
                totf,
                output_dir=output_dir,
                settings=settings,
            )
        if realtime_style in ("scatter", "both"):
            scatter_path = realtime_press_scatter_draw(
                mapdir,
                keyc,
                info,
                corrector,
                x_results,
                y_results,
                maxtime,
                mode_1,
                totf,
                output_dir=output_dir,
                settings=settings,
            )
        return scatter_path if realtime_style == "scatter" else classic_path
    if mode_1 == 4:
        x_results, y_results, corrector, maxtime = kps_analyze(
            info, keyc, mode_1, settings
        )
        classic_path = None
        split_path = None
        if kps_style in ("classic", "both"):
            classic_path = kps_press_draw(
                mapdir,
                keyc,
                info,
                corrector,
                x_results,
                y_results,
                maxtime,
                mode_1,
                totf,
                output_dir=output_dir,
                settings=settings,
            )
        if kps_style in ("split", "both"):
            split_path = kps_press_split_draw(
                mapdir,
                keyc,
                info,
                corrector,
                x_results,
                y_results,
                maxtime,
                mode_1,
                totf,
                output_dir=output_dir,
                settings=settings,
            )
        return split_path if kps_style == "split" else classic_path
    if mode_1 == 5:
        x_results, y_results, corrector, maxtime = zero_finder(info, keyc, mode_1)
        return zero_press_draw(
            mapdir,
            keyc,
            info,
            corrector,
            x_results,
            y_results,
            maxtime,
            mode_1,
            totf,
            output_dir=output_dir,
            settings=settings,
        )

    x_results, y_results, corrector = press_analyze(info, keyc, 0, settings)
    x2, y2 = tot_smoother_function(x_results, y_results, keyc, corrector, settings)
    return press_draw(
        mapdir,
        keyc,
        info,
        corrector,
        x2,
        y2,
        mode_1,
        totf,
        output_dir=output_dir,
        settings=settings,
    )


def _parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Analyze osu!mania .osr replays and generate graphs.")
    parser.add_argument(
        "--input-dir",
        default="./osr files",
        help="Directory containing .osr replay files (default: ./osr files)",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Optional output directory (default: './graph results <mode>')",
    )
    parser.add_argument(
        "--mode",
        choices=[*(str(mode) for mode in VALID_MODES), "all"],
        default="0",
        help="Analysis mode 0-6, or 'all' to run all modes (default: 0)",
    )
    parser.add_argument(
        "--realtime-style",
        choices=VALID_REALTIME_STYLES,
        default="both",
        help="Chart style for modes 2 and 3: classic, scatter, or both (default: both)",
    )
    parser.add_argument(
        "--kps-style",
        choices=VALID_KPS_STYLES,
        default="both",
        help="Chart style for mode 4: classic, split, or both (default: both)",
    )
    parser.add_argument(
        "--summary-csv",
        action="store_true",
        help="Write per-lane performance metrics to analysis_summary.csv",
    )
    parser.add_argument(
        "--compare-replays",
        action="store_true",
        help="Create a comparison chart for the input replays (they must use the same beatmap)",
    )
    return parser.parse_args(argv)


def main(argv=None):
    """CLI entry point for batch-analyzing .osr files."""
    args = _parse_args(argv)
    modes = list(VALID_MODES) if args.mode == "all" else [int(args.mode)]

    input_path = Path(args.input_dir)
    input_path.mkdir(parents=True, exist_ok=True)
    replay_files = sorted(input_path.glob("*.osr"), key=lambda path: path.name.lower())

    outputs = []
    if not replay_files:
        print(f"No .osr files found in '{input_path}'.")
        return outputs

    if args.compare_replays:
        try:
            comparison_path = compare_replays(replay_files, output_dir=args.output_dir)
            outputs.append(comparison_path)
            print(f"Created replay comparison: {comparison_path}")
        except Exception as exc:
            print(f"Failed to compare replays: {exc}")

    for replay_path in replay_files:
        for mode in modes:
            try:
                out_path = presssaver(
                    replay_path,
                    mode_1=mode,
                    output_dir=args.output_dir,
                    realtime_style=args.realtime_style,
                    kps_style=args.kps_style,
                )
                outputs.append(out_path)
            except Exception as exc:
                print(f"Failed to process '{replay_path}' in mode {mode}: {exc}")

    if args.summary_csv:
        summary_rows = []
        for replay_path in replay_files:
            try:
                replay_rows, _ = summarize_replay(replay_path)
                summary_rows.extend(replay_rows)
            except Exception as exc:
                print(f"Failed to summarize '{replay_path}': {exc}")

        summary_dir = Path(args.output_dir) if args.output_dir else input_path
        summary_path = write_summary_csv(summary_rows, summary_dir / "analysis_summary.csv")
        outputs.append(summary_path)
        print(f"Created summary CSV: {summary_path}")
    return outputs


if __name__ == "__main__":
    main()
