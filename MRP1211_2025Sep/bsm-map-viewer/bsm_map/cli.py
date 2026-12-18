"""Command line: decode BSM trajectories and draw them on a map."""

import argparse
import csv
import html
import struct
import sys
from collections import OrderedDict
from pathlib import Path

from .j2735_bsm import decode_bsm
from .readers import read_any
from .render import PALETTE, load_osm_ways, render_html

CSV_FIELDS = ["track", "source", "index", "timestamp", "temp_id", "msg_count", "sec_mark", "lat", "lon",
              "elevation_m", "speed_mps", "heading_deg", "accuracy_semi_major_m", "width_cm", "length_cm",
              "part_ii", "bytes", "hex"]


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="python3 -m bsm_map",
        description="Decode J2735 BSMs from PCAP/PCAPNG or hex text files and draw them on an HTML map.")
    p.add_argument("inputs", nargs="+", type=Path, help="pcap/pcapng files or text files with BSM hex (one per line, CSV, ...)")
    p.add_argument("-o", "--out", type=Path, default=Path("bsm_map.html"), help="output HTML (default: bsm_map.html)")
    p.add_argument("--title", default="BSM trajectories", help="map title")
    p.add_argument("--csv", type=Path, help="also write every decoded BSM to this CSV")
    p.add_argument("--split", choices=["file", "id", "file+id"], default="file+id",
                   help="one track per file, per vehicle temporary ID, or per file and ID (default)")
    p.add_argument("--time-column", help="for CSV inputs: column holding the timestamp (epoch s or ms)")
    p.add_argument("--marker", action="append", default=[], metavar="NAME=LAT,LON", help="add a labelled pin (repeatable)")
    p.add_argument("--osm-ways", action="append", default=[], type=Path, metavar="FILE",
                   help="draw street centerlines from Overpass JSON saved with 'out geom;' (repeatable)")
    p.add_argument("--point-every", type=int, default=10, help="clickable point every N BSMs (default 10)")
    p.add_argument("--thin", type=int, default=1, help="draw only every Nth BSM, for very large inputs (default 1)")
    return p.parse_args(argv)


def parse_marker(text: str) -> dict:
    try:
        name, coords = text.rsplit("=", 1)
        lat, lon = (float(v) for v in coords.split(","))
    except ValueError:
        raise ValueError(f"bad --marker '{text}', expected NAME=LAT,LON") from None
    return {"label": html.escape(name), "lat": lat, "lon": lon}


def file_labels(paths) -> dict:
    """Short unique label per input: the file name, plus parent folders only where names collide
    (OBU logs are often all called rxa.pcap)."""
    parts = {p: Path(p).resolve().parts for p in paths}
    depth = {p: 1 for p in paths}
    while True:
        labels = {p: "/".join(parts[p][-depth[p]:]) for p in paths}
        clash = [p for p in paths if list(labels.values()).count(labels[p]) > 1 and depth[p] < len(parts[p])]
        if not clash:
            return labels
        for p in clash:
            depth[p] += 1


def main(argv=None) -> int:
    a = parse_args(argv)
    try:
        markers = [parse_marker(m) for m in a.marker]
        ways = load_osm_ways(a.osm_ways)
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    tracks, rows, errors, no_position = OrderedDict(), [], 0, 0
    names = file_labels(a.inputs)
    for path in a.inputs:
        if not path.is_file():
            print(f"error: {path} is not a file", file=sys.stderr)
            return 2
        try:
            records = read_any(path, a.time_column)
        except (ValueError, OSError, struct.error) as e:
            print(f"error: {path}: {e}", file=sys.stderr)
            return 2
        if not records:
            print(f"warning: no BSMs found in {path}", file=sys.stderr)
        for rec in records:
            try:
                b = decode_bsm(rec["raw"])
            except ValueError:
                errors += 1
                continue
            key = {"file": names[path], "id": f"id {b['temp_id']}", "file+id": f"{names[path]} (id {b['temp_id']})"}[a.split]
            rows.append({"track": key, "source": rec["source"], "index": rec["index"], "timestamp": rec["timestamp"],
                         **{k: b[k] for k in CSV_FIELDS if k in b}, "hex": rec["raw"].hex()})
            if b["lat"] is None or b["lon"] is None:
                no_position += 1
                continue
            tracks.setdefault(key, []).append({"lat": b["lat"], "lon": b["lon"], "i": rec["index"], "t": rec["timestamp"],
                                               "v": b["speed_mps"], "h": b["heading_deg"], "c": b["msg_count"], "s": b["sec_mark"]})

    if not tracks:
        print("error: no decodable BSMs with a position", file=sys.stderr)
        return 1
    out_tracks = []
    w = max(len("track"), *(len(k) for k in tracks))
    print(f"{'track':{w}s} {'BSMs':>7s} {'duration':>9s} {'speed':>7s} {'heading':>7s} {'max m/s':>7s}")
    for n, (label, pts) in enumerate(tracks.items()):
        spd = [p["v"] for p in pts if p["v"] is not None]
        hdg = [p["h"] for p in pts if p["h"] is not None]
        ts = [p["t"] for p in pts if p["t"] is not None]
        dur = f"{ts[-1] - ts[0]:.0f}s" if len(ts) > 1 else "-"
        print(f"{label:{w}s} {len(pts):7d} {dur:>9s} {len(spd) / len(pts):7.0%} {len(hdg) / len(pts):7.0%} "
              f"{max(spd) if spd else float('nan'):7.1f}")
        out_tracks.append({"label": html.escape(label), "color": PALETTE[n % len(PALETTE)], "points": pts[::max(1, a.thin)]})
    if errors or no_position:
        print(f"note: {errors} hex tokens failed to decode; {no_position} BSMs had no position and were not drawn")

    render_html(out_tracks, a.out, a.title, markers, ways, a.point_every, gap_s=5.0 * max(1, a.thin))
    print(f"map written: {a.out}")
    if a.csv:
        a.csv.parent.mkdir(parents=True, exist_ok=True)
        with a.csv.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
            w.writeheader()
            w.writerows(rows)
        print(f"decoded CSV written: {a.csv} ({len(rows)} BSMs)")
    return 0
