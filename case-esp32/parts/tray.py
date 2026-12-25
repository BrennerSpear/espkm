"""Phosphor underside, internal antenna bed, locating lip and XIAO supports."""

from math import cos, pi, sin

from .mesh import at_z, attach, combine, finish, loft, rectangle, slab, twelve
from .retention import clear_lip, springs


def antenna_bed(tray, lip, model):
    """One uninterrupted, flat shelf with the RF skin directly below the FPC."""
    b, c, bay = model.board, model.case, model.antenna_bay
    w, h = bay.bed_mm
    x, y = bay.center
    combine(tray, slab(x, y, w, h, bay.floor_z, c.floor + 0.4, 0.35))
    # Relieve the registration lip around the outer two antenna corners so
    # the flexible film can drop straight in, without curling it into a slot.
    combine(lip, slab(x, y, w + 0.5, h + 0.5, 0, c.floor + c.lip_height + 1))
    clear_lip(lip, model)
    springs(tray, model)
    # Two open-topped guides mark the common straight run of either lead.
    # A loose channel keeps the jacket off the seam and allows removal.
    rf = b.antenna
    lane = (rf.diameter + rf.diameter_tolerance) / 2 + c.clearance + 0.2
    for side in (-1, 1):
        attach(
            tray,
            slab(
                bay.guide_x,
                bay.loop_y + side * (lane + 0.45),
                2.3,
                0.9,
                c.floor - 0.1,
                bay.ufl[2] - 0.6,
                0.35,
            ),
        )


def build(model):
    c, b, d = model.case, model.board, model.dimensions
    half_width, half_length = b.pcb.width / 2, b.pcb.length / 2
    edge = d.apothem - c.seam_inset
    gap, level = c.clearance, c.floor
    fillet = d.corner - c.seam_inset
    # Roll the underside into the seam with a printable 45 degree lead-in.
    roll = level * 0.76
    bevel = level - roll / 2**0.5
    outer = [
        twelve(edge - bevel - roll * (1 - cos(pi / 4)), fillet - 0.8, 0, offsets=d.facet_offsets)
    ]
    for i in range(9):
        angle = (8 - i) * pi / 32
        inset = roll * (1 - cos(angle))
        outer.append(
            twelve(edge - inset, fillet - inset, level - roll * sin(angle), offsets=d.facet_offsets)
        )
    tray = loft(model.parts[0].name, outer)

    lip_r = d.inner - gap
    lip_f = d.corner - c.wall - gap
    ribs = () if model.antenna_bay else (0, 1, 5, 6, 7, 11)
    grip = gap + c.rib_preload
    profile = [
        (0, -0.16, 0),
        (0, 0.12, 0),
        (0, 0.46, grip),
        (0, c.lip_height - 0.45, grip),
        (0, c.lip_height - 0.18, 0),
        (0.18, c.lip_height, 0),
        (c.lip_width, c.lip_height, 0),
        (c.lip_width, -0.16, 0),
    ]
    lip = loft(
        "Split collar",
        [
            twelve(
                lip_r - off, lip_f - off, level + z, ribs=ribs, swell=swell, offsets=d.facet_offsets
            )
            for off, z, swell in profile
        ],
        loop=True,
    )
    # Leave an uninterrupted USB plug path, including with the board offset.
    mouth = 2 * d.aperture_half + 0.5 if not model.antenna_bay else b.pcb.width + 4.8
    combine(
        lip,
        slab(
            b.usb.x,
            d.apothem,
            mouth,
            2 * (d.apothem - half_length + 1),
            0,
            level + c.lip_height + 1,
        ),
    )
    if model.antenna_bay:
        antenna_bed(tray, lip, model)
    attach(tray, lip)

    # The PCB stands on two outer edge strips, clear of the antenna recess.
    span = d.rail_span
    land = b.keepout.edge_land
    for side in (-1, 1):
        rail_w = land + 0.65
        attach(
            tray,
            slab(
                side * (half_width - land + rail_w / 2),
                d.pcb_y,
                rail_w,
                span,
                level - 0.2,
                d.pcb_bottom,
                0.25,
            ),
        )
        x0 = half_width + gap
        guide = []
        for z, relief in ((level - 0.15, 0), (d.guide_z - 0.26, 0), (d.guide_z, 0.26)):
            section = rectangle(
                side * (x0 + 0.62 + relief / 2), d.pcb_y, 1.24 - relief, span - 1.0, 0.23
            )
            guide.append(at_z(section, z))
        attach(tray, loft("Board edge guide", guide))
        # On XIAO the lid carries the rear stops, so the FPC remains flat.
        for direction in (1,) if model.antenna_bay else (-1, 1):
            depth = min(0.94, b.usb.overhang - gap - 0.025) if direction > 0 else 1.25
            x = side * (d.front_stop_x if direction > 0 else d.rear_stop_x)
            if depth < 0.78 or (direction > 0 and abs(x - b.usb.x) < b.usb.width / 2 + 0.86):
                raise ValueError("PCB corner stops need a wider land or a longer USB overhang")
            y = d.pcb_y + direction * (half_length + gap + depth / 2)
            attach(tray, slab(x, y, 1.38, depth, level - 0.09, d.stop_z, 0.18))
    return finish(tray)
