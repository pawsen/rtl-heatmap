#!/usr/bin/env python3
# coding: utf-8
"""
rtl_power CSV(.gz) -> interactive matplotlib heatmap with click-to-inspect (x,y)->(freq,time,db)

Usage:
  python rtl-heatmap.py INPUT.csv OUTPUT.png
  python rtl-heatmap.py INPUT.csv.gz  # (no output -> just interactive)
  python rtl-heatmap.py INPUT.csv --show

Click inside the plot to print:
  pixel (x,y), frequency (Hz), timestamp, and dB value at that point.

Notes:
- Expects rtl_power CSV format: time,date,low,high,step,??,??,db,db,db...
  (This matches the common rtl_power output where bins start at column index 6.)
- If your rtl_power variant differs, adjust DATA_START_COL below.
"""

import argparse
import datetime
import gzip
import math
import sys
from typing import List, Tuple, Optional, Dict

import numpy as np
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

DATA_START_COL = 6  # rtl_power bins typically start at column 7 (0-based index 6)


# -----------------------------
# Parsing helpers
# -----------------------------
def frange(start: float, stop: float, step: float):
    i = 0
    # inclusive stop (matches original script behavior)
    while (i * step + start <= stop + 1e-12):
        yield i * step + start
        i += 1


def floatify(zs: List[str]) -> List[float]:
    zs2 = []
    previous = 0.0
    for z in zs:
        try:
            z = float(z)
        except ValueError:
            z = previous
        if math.isinf(z) or math.isnan(z):
            z = previous
        zs2.append(z)
        previous = z
    return zs2


def freq_parse(s: str) -> float:
    suffix = 1.0
    sl = s.lower()
    if sl.endswith("k"):
        suffix = 1e3
        s = s[:-1]
    elif sl.endswith("m"):
        suffix = 1e6
        s = s[:-1]
    elif sl.endswith("g"):
        suffix = 1e9
        s = s[:-1]
    return float(s) * suffix


def duration_parse(s: str) -> float:
    sl = s.lower()
    if sl.endswith("d"):
        return float(s[:-1]) * 24 * 3600
    if sl.endswith("h"):
        return float(s[:-1]) * 3600
    if sl.endswith("m"):
        return float(s[:-1]) * 60
    if sl.endswith("s"):
        return float(s[:-1])
    return float(s)


def date_parse(s: str) -> datetime.datetime:
    if "-" not in s:
        return datetime.datetime.fromtimestamp(int(s))
    return datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")


def open_lines(path: str):
    if path.endswith(".gz"):
        with gzip.open(path, "rb") as f:
            for b in f:
                yield b.decode("utf-8", errors="replace")
    else:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                yield line


def slice_columns(columns: List[float], low_freq: Optional[float], high_freq: Optional[float]) -> Tuple[int, int]:
    """Return inclusive (start_col, stop_col) into `columns` based on low/high limits."""
    if not columns:
        return 0, -1
    start_col = 0
    stop_col = len(columns) - 1
    col_min, col_max = columns[0], columns[-1]

    if low_freq is not None and col_min <= low_freq <= col_max:
        start_col = sum(f < low_freq for f in columns)
    if high_freq is not None and col_min <= high_freq <= col_max:
        stop_col = sum(f <= high_freq for f in columns) - 1

    start_col = max(0, min(start_col, len(columns) - 1))
    stop_col = max(-1, min(stop_col, len(columns) - 1))
    if stop_col < start_col:
        return 0, -1
    return start_col, stop_col


# -----------------------------
# Data loading
# -----------------------------
def build_parser():
    p = argparse.ArgumentParser(description="Interactive rtl_power heatmap (matplotlib)")
    p.add_argument("input_path", metavar="INPUT", type=str, help="Input rtl_power CSV (.csv or .csv.gz)")
    p.add_argument("output_path", metavar="OUTPUT", nargs="?", default=None,
                   help="Optional output image path (png/pdf/etc). If omitted, no save.")
    p.add_argument("--show", action="store_true", help="Force interactive display (default if no OUTPUT).")
    p.add_argument("--offset", dest="offset_freq", default="0", help="Frequency offset (e.g. 125M, -125M)")
    p.add_argument("--low", dest="low_freq", default=None, help="Min frequency for subrange (e.g. 88M)")
    p.add_argument("--high", dest="high_freq", default=None, help="Max frequency for subrange (e.g. 108M)")
    p.add_argument("--begin", dest="begin_time", default=None, help='Start time ("YYYY-MM-DD HH:MM:SS" or epoch)')
    p.add_argument("--end", dest="end_time", default=None, help='Stop time ("YYYY-MM-DD HH:MM:SS" or epoch)')
    p.add_argument("--db", dest="db_limit", nargs=2, default=None, help="Min/max dB for color scaling")
    p.add_argument("--ytick", dest="time_tick", default=None, help="Y tick every N seconds/minutes/hours/days (e.g. 60s, 5m)")
    p.add_argument("--cmap", default="viridis", help="Matplotlib colormap (default: viridis)")
    return p


def parse_args():
    args = build_parser().parse_args()

    # Allow negative frequencies passed like --offset -125M (argparse eats it sometimes)
    # If user wrote --offset -125M it is ok; we parse as freq (including sign).
    args.offset_freq = freq_parse(str(args.offset_freq))

    if args.low_freq is not None:
        args.low_freq = freq_parse(args.low_freq)
    if args.high_freq is not None:
        args.high_freq = freq_parse(args.high_freq)

    if args.begin_time is not None:
        args.begin_time = date_parse(args.begin_time)
    if args.end_time is not None:
        args.end_time = date_parse(args.end_time)

    if args.time_tick is not None:
        secs = duration_parse(args.time_tick)
        args.time_tick = datetime.timedelta(seconds=secs)

    if args.db_limit is not None:
        args.db_limit = (float(args.db_limit[0]), float(args.db_limit[1]))

    return args


def load_rtl_power(args) -> Tuple[np.ndarray, np.ndarray, List[datetime.datetime]]:
    """
    Returns:
      Z: (T, F) float array of dB
      freqs: (F,) float array of Hz
      times: list of datetime
    """
    times: List[datetime.datetime] = []
    rows_by_time: Dict[datetime.datetime, Dict[float, float]] = {}

    all_freqs: set = set()
    min_z = +1e9
    max_z = -1e9

    # First pass: discover time list + frequency grid + global db range (if needed)
    for line in open_lines(args.input_path):
        parts = [s.strip() for s in line.strip().split(",") if s.strip() != ""]
        if len(parts) < DATA_START_COL + 1:
            continue

        low = int(parts[2]) + args.offset_freq
        high = int(parts[3]) + args.offset_freq
        step = float(parts[4])

        # time parsing (rtl_power often has date + time in first two columns; sometimes epoch in first)
        t_str = parts[0] + " " + parts[1]
        if "-" not in parts[0]:
            t_str = parts[0]
        t = date_parse(t_str)

        if args.begin_time is not None and t < args.begin_time:
            continue
        if args.end_time is not None and t > args.end_time:
            break

        if args.low_freq is not None and high < args.low_freq:
            continue
        if args.high_freq is not None and args.high_freq < low:
            continue

        columns = list(frange(low, high, step))
        start_col, stop_col = slice_columns(columns, args.low_freq, args.high_freq)
        if stop_col < 0:
            continue

        zs = parts[DATA_START_COL + start_col: DATA_START_COL + stop_col + 1]
        if not zs:
            continue
        zf = floatify(zs)

        # normalized slice frequency vector for this line
        slice_freqs = columns[start_col:stop_col + 1]
        if len(slice_freqs) != len(zf):
            # defensively trim to shortest
            n = min(len(slice_freqs), len(zf))
            slice_freqs = slice_freqs[:n]
            zf = zf[:n]

        if t not in rows_by_time:
            rows_by_time[t] = {}
            times.append(t)

        for f, z in zip(slice_freqs, zf):
            rows_by_time[t][f] = z
            all_freqs.add(f)
            if args.db_limit is None:
                min_z = min(min_z, z)
                max_z = max(max_z, z)

    times.sort()
    freqs = np.array(sorted(all_freqs), dtype=float)

    if freqs.size == 0 or len(times) == 0:
        raise SystemExit("No data after applying filters. Check input format and your --low/--high/--begin/--end.")

    # Second pass: build dense array (missing bins -> NaN)
    Z = np.full((len(times), freqs.size), np.nan, dtype=float)
    freq_index = {f: i for i, f in enumerate(freqs)}

    for yi, t in enumerate(times):
        row = rows_by_time.get(t, {})
        for f, z in row.items():
            xi = freq_index.get(f)
            if xi is not None:
                Z[yi, xi] = z

    # If db_limit unspecified, set from observed values (ignoring NaNs)
    if args.db_limit is None:
        if not np.isfinite(Z).any():
            args.db_limit = (0.0, 1.0)
        else:
            args.db_limit = (float(np.nanmin(Z)), float(np.nanmax(Z)))

    return Z, freqs, times


# -----------------------------
# Plotting + interactive click
# -----------------------------
def plot_interactive(args, Z: np.ndarray, freqs: np.ndarray, times: List[datetime.datetime]):
    # Convert times to matplotlib date numbers
    t_nums = mdates.date2num(times)

    # Extent maps pixel centers to data coordinates.
    # imshow expects extent = [xmin, xmax, ymin, ymax]
    extent = [freqs[0], freqs[-1], t_nums[0], t_nums[-1]]

    fig, ax = plt.subplots()
    im = ax.imshow(
        Z,
        aspect="auto",
        origin="lower",
        extent=extent,
        interpolation="nearest",
        cmap=args.cmap,
        vmin=args.db_limit[0],
        vmax=args.db_limit[1],
    )

    cbar = fig.colorbar(im, ax=ax)
    cbar.set_label("dB")

    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("Time")
    ax.yaxis_date()
    ax.yaxis.set_major_formatter(mdates.DateFormatter("%Y-%m-%d\n%H:%M:%S"))

    if args.time_tick:
        ax.yaxis.set_major_locator(mdates.SecondLocator(interval=max(1, int(args.time_tick.total_seconds()))))

    # Add a marker + annotation updated on click
    marker, = ax.plot([], [], marker="o", markersize=5, linestyle="None")
    annot = ax.annotate(
        "",
        xy=(0, 0),
        xytext=(10, 10),
        textcoords="offset points",
        bbox=dict(boxstyle="round", fc="w", alpha=0.85),
        arrowprops=dict(arrowstyle="->"),
    )
    annot.set_visible(False)

    def nearest_index(arr: np.ndarray, value: float) -> int:
        # arr sorted
        i = int(np.clip(np.searchsorted(arr, value), 0, len(arr) - 1))
        if i > 0 and abs(arr[i - 1] - value) < abs(arr[i] - value):
            return i - 1
        return i

    def onclick(event):
        if event.inaxes != ax:
            return
        if event.xdata is None or event.ydata is None:
            return

        fx = float(event.xdata)
        ty = float(event.ydata)

        xi = nearest_index(freqs, fx)
        yi = nearest_index(t_nums, ty)

        f_hz = freqs[xi]
        t_dt = mdates.num2date(t_nums[yi]).replace(tzinfo=None)
        z = Z[yi, xi]

        # Print to stdout for easy copy/paste
        print(f"x={xi} y={yi}  freq={f_hz:.0f} Hz  time={t_dt}  db={z:.2f}")

        # Update marker/annotation
        marker.set_data([f_hz], [t_nums[yi]])
        annot.xy = (f_hz, t_nums[yi])
        annot.set_text(f"{f_hz/1e6:.6f} MHz\n{t_dt}\n{z:.2f} dB")
        annot.set_visible(True)
        fig.canvas.draw_idle()

    fig.canvas.mpl_connect("button_press_event", onclick)
    ax.set_title("rtl_power heatmap (click to inspect)")

    return fig, ax


def main():
    args = parse_args()

    Z, freqs, times = load_rtl_power(args)

    fig, ax = plot_interactive(args, Z, freqs, times)

    # Save if output_path provided
    if args.output_path:
        fig.savefig(args.output_path, dpi=200, bbox_inches="tight")

    # Show interactive if requested or no output path
    if args.show or not args.output_path:
        plt.show()


if __name__ == "__main__":
    main()

