"""Retractable cantilevers tucked behind three of the XIAO case's flats."""

from .mesh import attach, combine, loft, slab

# Unit outward normals. No feature projects through the exterior.
SNAPS = [(1, 0), (-1, 0), (0, -1)]


def section(axis, inner, outer, width, z):
    """Rectangle aligned with one pair of tangent/normal axes."""
    a, b = axis
    return [
        (a * x - b * y, b * x + a * y, z)
        for x, y in (
            (outer, -width / 2),
            (outer, width / 2),
            (inner, width / 2),
            (inner, -width / 2),
        )
    ]


def clear_lip(lip, model):
    c, d = model.case, model.dimensions
    # Let each arm flex independently of the locating rim.
    span = c.internal_fpc.snap.width + 2 * c.internal_fpc.lip_side_relief
    for x, y in SNAPS:
        w, h = (5, span) if x else (span, 5)
        combine(lip, slab(x * d.inner, y * d.inner, w, h, 0, c.floor + c.lip_height + 0.5))


def springs(tray, model):
    c, d = model.case, model.dimensions
    snap = c.internal_fpc.snap
    peak = c.floor + snap.lift
    outside = d.inner - c.clearance
    root = outside - snap.thickness
    crest = d.inner + snap.engagement
    for axis in SNAPS:
        rows = [
            (c.floor - 0.12, outside),
            (c.floor + 0.38, outside),
            (peak - snap.tip, outside),
            (peak - 0.09, crest),
            (peak + 0.09, crest),
            (peak + snap.tip, outside - 0.15),
        ]
        attach(tray, loft("Spring", [section(axis, root, r, snap.width, z) for z, r in rows]))


def pockets(shell, model):
    c, d = model.case, model.dimensions
    snap = c.internal_fpc.snap
    peak = c.floor + snap.lift
    # The entrance and release ramps are both printable with the shell inverted.
    for axis in SNAPS:
        inside = d.inner - 0.32
        outside = d.inner + snap.engagement + c.clearance
        delta = snap.engagement + c.clearance + 0.10
        rows = [
            (peak - 0.42 - delta, d.inner - 0.10),
            (peak - 0.42, outside),
            (peak + 0.42, outside),
            (peak + 0.42 + delta, d.inner - 0.10),
        ]
        w = snap.width + 2 * c.clearance
        combine(shell, loft("Blind catch", [section(axis, inside, r, w, z) for z, r in rows]))
