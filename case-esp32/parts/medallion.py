"""The original twenty-segment Dodeca mark as printable recessed linework."""

import math
import re
from pathlib import Path

from .mesh import at_z, attach, combine, finish, loft, twelve


def mark_faces(scale):
    """Walk directed edges to recover the six pentagons and the outside boundary."""
    svg = (Path(__file__).resolve().parents[1] / "dodeca.svg").read_text()
    neighbors = {}
    paths = re.findall(r"M([.0-9]+) ([.0-9]+)L([.0-9]+) ([.0-9]+)", svg)
    if len(paths) != 20:
        raise ValueError("Expected the original 20-stroke Dodeca mark")
    for path in paths:
        x1, y1, x2, y2 = map(float, path)
        a = ((x1 - 56) * scale, (56 - y1) * scale)
        b = ((x2 - 56) * scale, (56 - y2) * scale)
        neighbors.setdefault(a, []).append(b)
        neighbors.setdefault(b, []).append(a)
    for (x, y), adjacent in neighbors.items():
        adjacent.sort(key=lambda v: math.atan2(v[1] - y, v[0] - x))
    visited = set()
    islands = []
    for start, adjacent in neighbors.items():
        for v in adjacent:
            u = start
            face = []
            while (u, v) not in visited:
                visited.add((u, v))
                face.append(u)
                u, v = v, neighbors[v][neighbors[v].index(u) - 1]
            if not face:
                continue
            if len(face) == 10:
                outer = face[::-1]
            elif len(face) == 5:
                islands.append(face)
            else:
                raise ValueError("Unexpected Dodeca edge topology")
    assert len(islands) == 6
    return outer, islands


def outline_offset(poly, delta):
    """Parallel offset of a convex CCW contour. Round exposed outer joins."""

    def normal(a, b):
        angle = math.atan2(b[1] - a[1], b[0] - a[0]) + math.pi / 2
        return angle

    result = []
    for i, (x, y) in enumerate(poly):
        a = normal(poly[i - 1], poly[i])
        b = normal(poly[i], poly[(i + 1) % len(poly)])
        turn = (b - a + math.pi) % (2 * math.pi) - math.pi
        for j in range(6):
            ang = a + turn * j / 5
            result.append((x + delta * math.cos(ang), y + delta * math.sin(ang)))
    return result


def inset(poly, distance):
    """Clip against all shifted edges so acute faces can disappear without inversion."""
    result = poly
    for a, b in zip(poly, poly[1:] + poly[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]

        def side(p):
            return dx * (p[1] - a[1]) - dy * (p[0] - a[0]) - distance * math.hypot(dx, dy)

        clipped = []
        for p, q in zip(result, result[1:] + result[:1]):
            u, v = side(p), side(q)
            if u >= 0:
                clipped.append(p)
            if (u < 0) != (v < 0):
                t = u / (u - v)
                clipped.append((p[0] + t * (q[0] - p[0]), p[1] + t * (q[1] - p[1])))
        result = clipped
    return result


def build(model):
    c, d = model.case, model.dimensions
    r, h = d.coin, d.height
    bottom = h - c.medallion_thickness
    ribs = (1, 5, 7, 11)
    swell = c.clearance + c.rib_preload
    rows = [
        (bottom, 0.24, 0),
        (bottom + 0.24, 0, 0),
        (h - 0.9, 0, 0),
        (h - 0.6, 0, swell),
        (h - 0.4, 0, swell),
        (h - 0.16, 0, 0),
        (h - 0.08, 0.025, 0),
        (h, 0.14, 0),
    ]
    coin = loft(
        model.parts[2].name,
        [twelve(r - off, (r - off) * 0.215, z, ribs=ribs, swell=gain) for z, off, gain in rows],
    )
    outer, islands = mark_faces(0.015 * r)
    width = max(c.engraving_width, 0.048 * r)
    floor = h - c.engraving_depth
    outline = outline_offset(outer, -width / 2)
    combine(coin, loft("Mark recess", [at_z(outline, z) for z in (floor, h + 0.15)]))
    for poly in islands:
        # A positive island must accept at least one ~0.4 mm extrusion.
        if len(inset(poly, width / 2 + 0.19)) < 3:
            continue
        face = inset(poly, width / 2)
        attach(coin, loft("Pentagon", [at_z(face, z) for z in (floor - 0.1, h)]))
    return finish(coin)
