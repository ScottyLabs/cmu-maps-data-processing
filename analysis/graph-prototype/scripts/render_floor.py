"""Render a captured FMS floor (SVG fragments) to PNG, with an optional graph overlay.

usage: render_floor.py <floor_dir> <out.png> [--graph graph.json] [--width 2400] [--no-labels]

Drawing units: the fragments use x right, y negative upward, wrapped by FMS in a
<g transform="translate(0, H)">. We keep that convention: graph.json node positions
are in raw drawing units.
"""

import argparse
import json
import re
import subprocess
from pathlib import Path

# Layer names drift between buildings/floors (A-WALL vs A-WALL-FULL-EXTR, A-DOOR vs
# A-DOOR-FULL), so match by regex on the layer name (after the ARCH| prefix).
LAYER_STYLES = [
    (r"A-WALL", 'stroke="#222" stroke-width="5"'),
    (r"A-DOOR", 'stroke="#c80" stroke-width="3"'),
    (r"A-GLAZ", 'stroke="#39c" stroke-width="3"'),
    (r"A-FLOR-STRS|A-FLOR-EVTR", 'stroke="#888" stroke-width="2"'),
    (r"^A-SPAC-(INTR|EXTR)$", 'stroke="#f0f" stroke-width="2" stroke-dasharray="20,10"'),
    (r"^A-SPAC-IDEN-RMNO$", 'stroke="#06c" fill="#06c" font-size="90" font-family="sans-serif"'),
]


def select_layers(floor: Path) -> list[tuple[Path, str]]:
    chosen = []
    for f in sorted(floor.glob("layer-*.svg")):
        name = f.stem[len("layer-"):].replace("ARCH%7C", "")
        for pattern, style in LAYER_STYLES:
            if re.search(pattern, name):
                chosen.append((f, style))
                break
    return chosen


def fragment_body(path: Path) -> str:
    text = path.read_text()
    text = text.replace("svg:", "")  # drop the namespace prefix
    text = re.sub(r'\s+xmlns="[^"]*"', "", text)
    # Remove per-group colour/width so our layer style applies
    text = re.sub(r'\s+(stroke|stroke-width|fill)="[^"]*"', "", text)
    return text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("floor_dir")
    ap.add_argument("out")
    ap.add_argument("--graph")
    ap.add_argument("--width", type=int, default=2400)
    ap.add_argument("--no-labels", action="store_true")
    args = ap.parse_args()

    floor = Path(args.floor_dir)
    info = json.loads((floor / "svg-info.json").read_text())
    vb = info["viewBox"]
    _, _, w, h = (float(v) for v in vb.split())

    parts = []
    used = []
    # room polygons (FMS_SELECT group of default.svg): the floor plan itself on floors
    # that have no wall layer, and a useful outline on those that do
    default = (floor / "default.svg").read_text()
    m = re.search(r'<svg:g[^>]*id="FMS_SELECT"', default)
    if m:
        rest = default[m.end():]
        nxt = re.search(r'<svg:g[^>]*id="', rest)
        body = rest[: nxt.start()] if nxt else rest
        body = re.sub(r'\s+(stroke|stroke-width|fill)="[^"]*"', "", body.replace("svg:", ""))
        body = re.sub(r"<g[^>]*>|</g>", "", body)
        parts.append(f'<g stroke="#777" stroke-width="4" fill="none">{body}</g>')
        used.append("FMS_SELECT rooms")
    for f, style in select_layers(floor):
        if args.no_labels and "RMNO" in f.name:
            continue
        used.append(f.stem[len("layer-"):])
        parts.append(f"<g {style}>{fragment_body(f)}</g>")
    print("layers:", ", ".join(used))

    if args.graph:
        g = json.loads(Path(args.graph).read_text())
        nodes = g["nodes"]
        edges = []
        for a, b in g["edges"]:
            pa, pb = nodes[a], nodes[b]
            edges.append(
                f'<line x1="{pa["x"]}" y1="{pa["y"]}" x2="{pb["x"]}" y2="{pb["y"]}" stroke="#e00" stroke-width="10"/>'
            )
        dots = []
        for nid, p in nodes.items():
            colour = {"door": "#0a0", "room": "#06c", "hall": "#e00", "stair": "#808"}.get(p.get("kind", "hall"), "#e00")
            dots.append(f'<circle cx="{p["x"]}" cy="{p["y"]}" r="22" fill="{colour}" stroke="white" stroke-width="4"/>')
            dots.append(
                f'<text x="{p["x"] + 28}" y="{p["y"] - 28}" '
                f'font-size="60" fill="{colour}" font-family="sans-serif">{nid}</text>'
            )
        parts.append("<g>" + "".join(edges) + "".join(dots) + "</g>")

    # Fragment y values are negative (SVG y-down space shifted up); FMS's own wrapper
    # is <g transform="translate(0, H)">, so we do the same. No axis flip.
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">'
        f'<rect width="100%" height="100%" fill="white"/>'
        f'<g transform="translate(0,{h})" fill="none">{"".join(parts)}</g></svg>'
    )
    svg_path = Path(args.out).with_suffix(".svg")
    svg_path.write_text(svg)
    subprocess.run(["rsvg-convert", "-w", str(args.width), "-b", "white", str(svg_path), "-o", args.out], check=True)
    svg_path.unlink()
    print("rendered", args.out, f"viewBox={vb}", f"scale={args.width / w:.4f} px/unit")


if __name__ == "__main__":
    main()
