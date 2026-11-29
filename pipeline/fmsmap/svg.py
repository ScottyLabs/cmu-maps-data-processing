"""Minimal SVG geometry reader for FMS drawings (M/L/A/Z paths, defs/use, text)."""
from __future__ import annotations

import math
import re

from lxml import etree

XLINK = "{http://www.w3.org/1999/xlink}href"
_TOKEN = re.compile(r"([MLAZmlazHhVv])|(-?\d*\.?\d+(?:[eE][-+]?\d+)?)")
_TRANSLATE = re.compile(r"translate\(\s*(-?[\d.eE+-]+)[ ,]+(-?[\d.eE+-]+)\s*\)")


def local(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _arc_points(x1, y1, rx, ry, phi, fa, fs, x2, y2, tol):
    """Flatten an SVG elliptical arc (endpoint parameterisation) to points."""
    if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
        return [(x2, y2)]
    rx, ry = abs(rx), abs(ry)
    ph = math.radians(phi)
    c, s = math.cos(ph), math.sin(ph)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = c * dx + s * dy, -s * dx + c * dy
    lam = x1p**2 / rx**2 + y1p**2 / ry**2
    if lam > 1:
        k = math.sqrt(lam)
        rx, ry = rx * k, ry * k
    num = rx**2 * ry**2 - rx**2 * y1p**2 - ry**2 * x1p**2
    den = rx**2 * y1p**2 + ry**2 * x1p**2
    coef = math.sqrt(max(0.0, num / den)) if den else 0.0
    if fa == fs:
        coef = -coef
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx = c * cxp - s * cyp + (x1 + x2) / 2
    cy = s * cxp + c * cyp + (y1 + y2) / 2

    def ang(ux, uy, vx, vy):
        a = math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)
        return a

    t1 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not fs and dt > 0:
        dt -= 2 * math.pi
    elif fs and dt < 0:
        dt += 2 * math.pi
    r = max(rx, ry)
    step = 2 * math.acos(max(-1.0, min(1.0, 1 - tol / r))) if r > tol else math.pi / 4
    n = max(2, min(64, int(math.ceil(abs(dt) / max(step, 1e-3)))))
    pts = []
    for i in range(1, n + 1):
        t = t1 + dt * i / n
        px, py = rx * math.cos(t), ry * math.sin(t)
        pts.append((c * px - s * py + cx, s * px + c * py + cy))
    pts[-1] = (x2, y2)
    return pts


def parse_path(d: str, tol: float = 2.0):
    """Return list of subpaths; each is (points, closed)."""
    toks = [(m.group(1), m.group(2)) for m in _TOKEN.finditer(d)]
    i, n = 0, len(toks)
    subs, cur, closed = [], [], False
    cmd = None
    x = y = 0.0

    def num():
        nonlocal i
        v = float(toks[i][1])
        i += 1
        return v

    def flush():
        nonlocal cur, closed
        if cur:
            subs.append((cur, closed))
        cur, closed = [], False

    while i < n:
        if toks[i][0]:
            cmd = toks[i][0]
            i += 1
            if cmd in "Zz":
                closed = True
                flush()
                continue
        if cmd is None or i >= n or toks[i][0]:
            continue
        rel = cmd.islower()
        c = cmd.upper()
        try:
            if c == "M":
                flush()
                nx, ny = num(), num()
                x, y = (x + nx, y + ny) if rel else (nx, ny)
                cur = [(x, y)]
                cmd = "l" if rel else "L"
            elif c == "L":
                nx, ny = num(), num()
                x, y = (x + nx, y + ny) if rel else (nx, ny)
                cur.append((x, y))
            elif c == "H":
                nx = num()
                x = x + nx if rel else nx
                cur.append((x, y))
            elif c == "V":
                ny = num()
                y = y + ny if rel else ny
                cur.append((x, y))
            elif c == "A":
                rx, ry, phi, fa, fs, nx, ny = (num() for _ in range(7))
                if rel:
                    nx, ny = x + nx, y + ny
                cur.extend(_arc_points(x, y, rx, ry, phi, int(fa), int(fs), nx, ny, tol))
                x, y = nx, ny
        except (IndexError, ValueError):
            break
    flush()
    return subs


def _translate(el):
    t = el.get("transform")
    if not t:
        return (0.0, 0.0)
    m = _TRANSLATE.search(t)
    return (float(m.group(1)), float(m.group(2))) if m else (0.0, 0.0)


class Drawing:
    """A parsed FMS SVG fragment (default drawing or a single layer)."""

    def __init__(self, path):
        self.root = etree.parse(str(path)).getroot()
        self.defs = {}
        for el in self.root.iter():
            if local(el) == "defs":
                for g in el:
                    if g.get("id"):
                        self.defs[g.get("id")] = g

    def groups(self):
        out = {}
        if local(self.root) == "g" and self.root.get("id") not in (None, "fmsWrapper"):
            out[self.root.get("id")] = self.root
        for el in self.root:
            if local(el) == "g" and el.get("id"):
                out[el.get("id")] = el
        return out

    def iter_paths(self, el, off=(0.0, 0.0), depth=0):
        """Yield (element, subpaths) with use/translate resolved."""
        for ch in el:
            lt = local(ch)
            if lt == "path" and ch.get("d"):
                subs = parse_path(ch.get("d"))
                if off != (0.0, 0.0):
                    subs = [([(px + off[0], py + off[1]) for px, py in p], c) for p, c in subs]
                yield ch, subs
            elif lt == "g":
                t = _translate(ch)
                yield from self.iter_paths(ch, (off[0] + t[0], off[1] + t[1]), depth)
            elif lt == "use" and depth < 4:
                ref = (ch.get(XLINK) or ch.get("href") or "").lstrip("#")
                t = _translate(ch)
                tx = float(ch.get("x") or 0) + t[0]
                ty = float(ch.get("y") or 0) + t[1]
                if ref in self.defs:
                    yield from self.iter_paths(self.defs[ref], (off[0] + tx, off[1] + ty), depth + 1)

    def iter_texts(self, el, off=(0.0, 0.0), font=None):
        for ch in el:
            lt = local(ch)
            if lt == "text":
                txt = "".join(ch.itertext()).strip()
                try:
                    x, y = float(ch.get("x") or 0), float(ch.get("y") or 0)
                except ValueError:
                    continue
                fs = ch.get("font-size") or font
                yield {
                    "text": txt,
                    "x": x + off[0],
                    "y": y + off[1],
                    "h": ch.get("h"),
                    "rot": float(ch.get("tRot") or 0),
                    "size": float(fs) if fs else None,
                    "anchor": ch.get("text-anchor"),
                }
            elif lt == "g":
                t = _translate(ch)
                yield from self.iter_texts(ch, (off[0] + t[0], off[1] + t[1]), ch.get("font-size") or font)
