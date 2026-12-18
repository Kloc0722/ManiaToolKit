# -*- coding: utf-8 -*-
"""Matplotlib visualization helpers for osu!mania replay analysis."""

import re
from pathlib import Path
import matplotlib

matplotlib.use("Agg")

from matplotlib import colors
from matplotlib import pyplot as plt
from osrparse import Mod

try:
    from .base import resolve_settings
except ImportError:
    from base import resolve_settings


def _sanitize_filename(name):
    """Replace characters invalid in Windows filenames with safe alternatives."""
    cleaned = re.sub(r'[<>:"/\\|?*]', "_", str(name))
    return cleaned.strip().rstrip(".") or "unknown"


def _format_mods(raw_mods):
    """Format an osrparse Mod bitmask as newline-separated mod names."""
    mods = Mod(int(raw_mods))
    if mods == Mod.NoMod:
        return "NoMod"
    names = [flag.name for flag in Mod if flag.value and (flag in mods) and flag.name]
    return "\n".join(names) if names else str(int(mods))


def _format_accuracy(info):
    """Format osu!mania judgment counts into a multi-line summary string."""
    return (
        f"320={info.count_geki}, 300={info.count_300}\n"
        f"200={info.count_katu}, 100={info.count_100}\n"
        f"50={info.count_50}, 0={info.count_miss}"
    )


def _key_colors(keyc, value=1.0):
    """Generate distinct hex colors around the HSV hue wheel for `keyc` lanes."""
    if keyc <= 0:
        return []
    palette = []
    for i in range(keyc):
        rgb = colors.hsv_to_rgb((i / keyc, 1, value)) * 255
        palette.append(f"#{int(rgb[0]):02x}{int(rgb[1]):02x}{int(rgb[2]):02x}")
    return palette


def _build_output_path(
    mapdir, info, mode_1, output_dir=None, include_player_meta=False, suffix=""
):
    """Build and ensure the output PNG path for a replay graph."""
    target_dir = Path(output_dir) if output_dir is not None else Path(f"graph results {mode_1}")
    target_dir.mkdir(parents=True, exist_ok=True)
    stem = _sanitize_filename(Path(mapdir).stem.replace(".", ","))
    if include_player_meta:
        user = _sanitize_filename(info.username or "player")
        ts = _sanitize_filename(str(info.timestamp).replace(":", ";").replace(".", ";"))
        filename = f"{user}_{ts}_{stem}{suffix}.png"
    else:
        filename = f"{stem}{suffix}.png"
    return target_dir / filename


def _finalize_and_save(
    fig, ax, mapdir, info, mode_1, totf, output_path, show_legend=True, settings=None
):
    """Apply shared formatting, annotations, layout, save PNG, and close figure."""
    settings = resolve_settings(settings)
    ax.grid(True)
    ax.tick_params(labelsize=15)
    if show_legend and ax.get_legend_handles_labels()[0]:
        ax.legend(fontsize=10, ncol=2, fancybox=True, framealpha=0.7)

    ax.set_title(f"{info.username},{info.timestamp}", fontsize=13)
    subtitle = Path(mapdir).stem + (f"\n{totf}" if totf else "")
    fig.suptitle(subtitle, fontsize=6, ha="left", x=0.03, y=0.98)
    fig.tight_layout()
    fig.savefig(output_path, dpi=settings.dpi)
    plt.close(fig)


def press_draw(
    mapdir,
    keyc,
    info,
    corrector,
    x_results,
    y_results,
    mode_1,
    totf="",
    output_dir=None,
    settings=None,
):
    """Plot press or release duration count distributions per key."""
    settings = resolve_settings(settings)
    fig, ax = plt.subplots()
    palette = _key_colors(keyc)
    for i in range(min(keyc, len(x_results), len(y_results))):
        ax.plot(x_results[i], y_results[i], label=f"key {i + 1}", color=palette[i])

    ax.set_xlim(0, settings.max_showtime)
    ax.set_xlabel("pressing time(ms)", fontsize=15)
    ax.set_ylabel("count", fontsize=15)

    mod_text = f"{_format_mods(info.mods)}\nscores={info.score}"
    acc_text = f"{_format_accuracy(info)}\nRI={corrector:0.2f}"
    ax.text(0.01, 0.02, mod_text, transform=ax.transAxes, va="bottom", ha="left", fontsize=8)
    ax.text(0.99, 0.02, acc_text, transform=ax.transAxes, va="bottom", ha="right", fontsize=8)

    output_path = _build_output_path(
        mapdir, info, mode_1, output_dir=output_dir, include_player_meta=True
    )
    _finalize_and_save(
        fig, ax, mapdir, info, mode_1, totf, output_path, show_legend=True, settings=settings
    )
    return output_path


def realtime_press_draw(
    mapdir,
    keyc,
    info,
    corrector,
    x_results,
    y_results,
    maxtime,
    mode_1,
    totf="",
    output_dir=None,
    settings=None,
):
    """Plot per-key press or release duration over play time (seconds)."""
    settings = resolve_settings(settings)
    fig, ax = plt.subplots()
    palette = _key_colors(keyc)
    for i in range(min(keyc, len(x_results), len(y_results))):
        ax.plot(x_results[i], y_results[i], label=f"key {i + 1}", color=palette[i])

    x_limit = max(float(maxtime), 1.0)
    ax.set_ylim(0, settings.max_showtime)
    ax.set_xlim(0, x_limit)
    ax.set_xlabel("play time(s)", fontsize=15)
    ax.set_ylabel("pressing time(ms)", fontsize=15)

    mod_text = f"{_format_mods(info.mods)}\nscores={info.score}"
    acc_text = f"{_format_accuracy(info)}\nRI={corrector:0.2f}"
    ax.text(0.01, 0.02, mod_text, transform=ax.transAxes, va="bottom", ha="left", fontsize=8)
    ax.text(0.99, 0.02, acc_text, transform=ax.transAxes, va="bottom", ha="right", fontsize=8)

    output_path = _build_output_path(mapdir, info, mode_1, output_dir=output_dir)
    _finalize_and_save(
        fig, ax, mapdir, info, mode_1, totf, output_path, show_legend=True, settings=settings
    )
    return output_path


def realtime_press_scatter_draw(
    mapdir,
    keyc,
    info,
    corrector,
    x_results,
    y_results,
    maxtime,
    mode_1,
    totf="",
    output_dir=None,
    settings=None,
):
    """Plot per-key press or release duration as stacked scatter subplots over play time."""
    settings = resolve_settings(settings)
    lane_count = min(keyc, len(x_results), len(y_results))
    nrows = max(1, lane_count)
    fig, axes = plt.subplots(
        nrows,
        1,
        sharex=True,
        figsize=(10, max(4.5, 1.55 * nrows + 1.3)),
        squeeze=False,
    )
    axes_list = list(axes[:, 0])
    palette = _key_colors(max(1, keyc), value=0.85)
    x_limit = max(float(maxtime), 1.0)

    for i in range(lane_count):
        ax = axes_list[i]
        ax.scatter(
            x_results[i],
            y_results[i],
            s=4,
            alpha=0.45,
            color=palette[i],
            edgecolors="none",
            rasterized=True,
        )
        ax.set_ylim(0, settings.max_showtime)
        ax.set_xlim(0, x_limit)
        ax.grid(True, alpha=0.4)
        ax.tick_params(labelsize=10)
        ax.text(
            0.01,
            0.86,
            f"key {i + 1}",
            transform=ax.transAxes,
            fontsize=9,
            fontweight="bold",
            color=palette[i],
            bbox={"facecolor": "white", "alpha": 0.75, "edgecolor": "none", "pad": 1.5},
        )

    if lane_count == 0:
        axes_list[0].set_ylim(0, settings.max_showtime)
        axes_list[0].set_xlim(0, x_limit)
        axes_list[0].grid(True, alpha=0.4)

    mods_inline = _format_mods(info.mods).replace("\n", "+")
    meta_line = (
        f"Mods: {mods_inline} | Score: {info.score} | "
        f"320={info.count_geki} 300={info.count_300} 200={info.count_katu} "
        f"100={info.count_100} 50={info.count_50} 0={info.count_miss} | RI={corrector:0.2f}"
    )
    axes_list[0].set_title(meta_line, fontsize=8, loc="left", pad=6)

    y_label = "release interval (ms)" if mode_1 == 3 else "pressing time (ms)"
    fig.supylabel(y_label, fontsize=12)
    axes_list[-1].set_xlabel("play time (s)", fontsize=12)

    subtitle = Path(mapdir).stem + (f" | {totf}" if totf else "")
    fig.suptitle(f"{info.username}, {info.timestamp}\n{subtitle}", fontsize=10, y=0.985)
    fig.tight_layout(rect=(0.02, 0.01, 0.99, 0.93))

    output_path = _build_output_path(
        mapdir, info, mode_1, output_dir=output_dir, suffix="_scatter"
    )
    fig.savefig(output_path, dpi=settings.dpi)
    plt.close(fig)
    return output_path


def kps_press_draw(
    mapdir,
    keyc,
    info,
    corrector,
    x_results,
    y_results,
    maxtime,
    mode_1,
    totf="",
    output_dir=None,
    settings=None,
):
    """Plot per-key KPS (keys per second) over play time (seconds)."""
    settings = resolve_settings(settings)
    fig, ax = plt.subplots()
    palette = _key_colors(keyc)
    for i in range(min(keyc, len(y_results))):
        ax.plot(x_results, y_results[i], label=f"key {i + 1}", color=palette[i])

    ax.set_xlim(0, max(float(maxtime), 1.0))
    ax.set_xlabel("play time(s)", fontsize=15)
    ax.set_ylabel("KPS (keys/s)", fontsize=15)

    output_path = _build_output_path(mapdir, info, mode_1, output_dir=output_dir)
    _finalize_and_save(
        fig, ax, mapdir, info, mode_1, totf, output_path, show_legend=True, settings=settings
    )
    return output_path


def kps_press_split_draw(
    mapdir,
    keyc,
    info,
    corrector,
    x_results,
    y_results,
    maxtime,
    mode_1,
    totf="",
    output_dir=None,
    settings=None,
):
    """Plot per-key KPS and total KPS as stacked subplots over play time (seconds)."""
    settings = resolve_settings(settings)
    lane_count = min(keyc, len(y_results))
    nrows = lane_count + 1 if lane_count > 0 else 1
    fig, axes = plt.subplots(
        nrows,
        1,
        sharex=True,
        figsize=(10, max(4.8, 1.35 * nrows + 1.3)),
        squeeze=False,
    )
    axes_list = list(axes[:, 0])
    palette = _key_colors(max(1, keyc), value=0.85)
    x_limit = max(float(maxtime), 1.0)

    lane_max = max((float(y.max()) for y in y_results[:lane_count] if len(y) > 0), default=1.0)
    lane_ylim = max(1.0, lane_max * 1.1)

    for i in range(lane_count):
        ax = axes_list[i]
        y_vals = y_results[i]
        ax.plot(x_results, y_vals, linewidth=0.7, color=palette[i], rasterized=True)
        ax.fill_between(x_results, y_vals, alpha=0.22, color=palette[i], rasterized=True)
        ax.set_ylim(0, lane_ylim)
        ax.set_xlim(0, x_limit)
        ax.grid(True, alpha=0.4)
        ax.tick_params(labelsize=10)
        ax.text(
            0.01,
            0.84,
            f"key {i + 1}",
            transform=ax.transAxes,
            fontsize=9,
            fontweight="bold",
            color=palette[i],
            bbox={"facecolor": "white", "alpha": 0.75, "edgecolor": "none", "pad": 1.5},
        )

    if lane_count > 0:
        total_kps = sum(y_results[i] for i in range(lane_count))
        total_ax = axes_list[-1]
        total_max = max(float(total_kps.max()) if len(total_kps) > 0 else 1.0, 1.0)
        total_ax.plot(x_results, total_kps, linewidth=0.7, color="#222222", rasterized=True)
        total_ax.fill_between(x_results, total_kps, alpha=0.18, color="#222222", rasterized=True)
        total_ax.set_ylim(0, total_max * 1.1)
        total_ax.set_xlim(0, x_limit)
        total_ax.grid(True, alpha=0.4)
        total_ax.tick_params(labelsize=10)
        total_ax.text(
            0.01,
            0.84,
            "Total KPS",
            transform=total_ax.transAxes,
            fontsize=9,
            fontweight="bold",
            color="#222222",
            bbox={"facecolor": "white", "alpha": 0.75, "edgecolor": "none", "pad": 1.5},
        )
    else:
        axes_list[0].set_xlim(0, x_limit)
        axes_list[0].grid(True, alpha=0.4)

    mods_inline = _format_mods(info.mods).replace("\n", "+")
    meta_line = (
        f"Mods: {mods_inline} | Score: {info.score} | "
        f"320={info.count_geki} 300={info.count_300} 200={info.count_katu} "
        f"100={info.count_100} 50={info.count_50} 0={info.count_miss} | RI={corrector:0.2f}"
    )
    axes_list[0].set_title(meta_line, fontsize=8, loc="left", pad=6)

    fig.supylabel("KPS (keys/s)", fontsize=12)
    axes_list[-1].set_xlabel("play time (s)", fontsize=12)

    subtitle = Path(mapdir).stem + (f" | {totf}" if totf else "")
    fig.suptitle(f"{info.username}, {info.timestamp}\n{subtitle}", fontsize=10, y=0.985)
    fig.tight_layout(rect=(0.02, 0.01, 0.99, 0.93))

    output_path = _build_output_path(
        mapdir, info, mode_1, output_dir=output_dir, suffix="_split"
    )
    fig.savefig(output_path, dpi=settings.dpi)
    plt.close(fig)
    return output_path


def zero_press_draw(
    mapdir,
    keyc,
    info,
    corrector,
    x_results,
    y_results,
    maxtime,
    mode_1,
    totf="",
    output_dir=None,
    settings=None,
):
    """Plot zero-delta frame counts and normalized summary metrics."""
    settings = resolve_settings(settings)
    fig, ax = plt.subplots()
    counts_by_time = {}
    for playtime, is_zero in zip(x_results, y_results):
        if is_zero:
            counts_by_time[playtime] = counts_by_time.get(playtime, 0) + 1

    points = sorted(counts_by_time.items())
    scatter_times = [point[0] for point in points]
    zero_counts = [point[1] for point in points]
    ax.scatter(scatter_times, zero_counts, s=12, alpha=0.7, rasterized=True)
    ax.set_xlim(0, max(float(maxtime), 1.0))
    ax.set_xlabel("play time(s)", fontsize=15)
    ax.set_ylabel("zero-delta frame count", fontsize=15)
    ax.set_ylim(0, max(zero_counts, default=1) * 1.1)

    frame_count = len(y_results)
    zero_frame_count = sum(1 for value in y_results if value == 1)
    zero_frame_ratio = zero_frame_count / frame_count * 100 if frame_count else None
    zero_frames_per_minute = (
        zero_frame_count * 60 / float(maxtime) if float(maxtime) > 0 else None
    )
    ratio_text = f"{zero_frame_ratio:.2f}%" if zero_frame_ratio is not None else "N/A"
    rate_text = (
        f"{zero_frames_per_minute:.2f}/min"
        if zero_frames_per_minute is not None
        else "N/A"
    )
    ax.text(
        0.99,
        0.98,
        (
            f"Zero-delta frames: {zero_frame_count} / {frame_count} ({ratio_text})\n"
            f"Rate: {rate_text} | Replay duration: {float(maxtime):.2f}s"
        ),
        transform=ax.transAxes,
        va="top",
        ha="right",
        fontsize=9,
        bbox={"facecolor": "white", "alpha": 0.8, "edgecolor": "none", "pad": 3},
    )

    output_path = _build_output_path(mapdir, info, mode_1, output_dir=output_dir)
    _finalize_and_save(
        fig, ax, mapdir, info, mode_1, totf, output_path, show_legend=False, settings=settings
    )
    return output_path


def replay_comparison_draw(replay_series, beatmap_hash, output_dir=None, settings=None):
    """Compare per-lane median press durations, labeling replay metadata and sample counts."""
    settings = resolve_settings(settings)
    lane_count = max(
        (len(series["lane_medians"]) for series in replay_series),
        default=0,
    )
    if lane_count == 0:
        raise ValueError("Selected replays contain no press-duration samples")

    target_dir = Path(output_dir) if output_dir is not None else Path("comparison results")
    target_dir.mkdir(parents=True, exist_ok=True)
    output_path = target_dir / f"comparison_{_sanitize_filename(beatmap_hash[:12])}.png"

    fig, ax = plt.subplots()
    lanes = list(range(1, lane_count + 1))
    labels = []
    for series in replay_series:
        mod_label = _format_mods(series["mods"]).replace("\n", "+")
        labels.append(f"{series['player']} | {mod_label}")
    duplicated_labels = {label for label in labels if labels.count(label) > 1}
    for series, label in zip(replay_series, labels):
        if label in duplicated_labels:
            label = f"{label} | {series['file']}"
        values = series["lane_medians"]
        counts = series["sample_counts"]
        line, = ax.plot(lanes[:len(values)], values, marker="o", label=label)
        for lane, value, count in zip(lanes, values, counts):
            if value is not None and count:
                ax.annotate(
                    f"n={count}",
                    (lane, value),
                    xytext=(3, 4),
                    textcoords="offset points",
                    fontsize=7,
                    color=line.get_color(),
                )

    ax.set_xticks(lanes)
    ax.set_xlabel("key lane")
    ax.set_ylabel("median pressing duration (ms)")
    ax.set_title(f"Replay comparison\nBeatmap: {beatmap_hash[:12]}")
    ax.grid(True)
    ax.legend(fontsize=8, title="Player | Mods")
    fig.tight_layout()
    fig.savefig(output_path, dpi=settings.dpi)
    plt.close(fig)
    return output_path
