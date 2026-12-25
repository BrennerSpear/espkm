"""Obsidian cover designed to print on its broad top land without a suspended roof."""

from math import cos, pi, sin

from .mesh import attach, combine, finish, loft, notch, round_bore, slab, twelve
from .retention import pockets


def thin_wall(shell, model):
    """Hollow two rear facets from inside. Leave a continuous, concentric RF skin."""
    c, b, d = model.case, model.board, model.dimensions
    rf, r = b.antenna, d.apothem
    x, y = rf.center
    high = d.height - c.shoulder_radius * sin(pi / 4) - c.top_bevel
    top_of_lip = c.floor + c.lip_height
    # A 45° transition restores the stock wall at the seam as the inverted shell prints.
    bottom = top_of_lip - (c.wall - c.rf_skin)
    contours = [
        (bottom - 0.1, c.wall + 0.1),
        (top_of_lip, c.rf_skin),
        (high, c.rf_skin),
    ]
    cutter = loft("Inside RF relief", [twelve(r - off, d.corner - off, z) for z, off in contours])
    window = slab(x, -r, rf.wall_span, 2 * (r + y + rf.length / 2), bottom - 0.5, high + 0.5)
    combine(cutter, window, "INTERSECT")
    combine(shell, cutter)


def build(model):
    c, b, d = model.case, model.board, model.dimensions
    r, h, f = d.apothem, d.height, d.corner
    profile = []

    def skin(inset, z):
        profile.append(twelve(r - inset, f - inset, z, offsets=d.facet_offsets))

    # Tangential lower turn meeting the tray, then an extended 45-degree crown.
    rad = c.seam_inset / (1 - cos(pi / 4))
    for i in range(9):
        a = (8 - i) * pi / 32
        skin(rad * (1 - cos(a)), c.floor + rad * (sin(pi / 4) - sin(a)))
    shoulder_z = h - c.shoulder_radius * sin(pi / 4) - c.top_bevel
    for i in range(13):
        a = i * pi / 48
        skin(c.shoulder_radius * (1 - cos(a)), shoulder_z + c.shoulder_radius * sin(a))
    skin(c.shoulder_radius * (1 - cos(pi / 4)) + c.top_bevel, h)

    # The printable 45-degree seat bears directly against the chamfer on the inlay.
    seat = d.coin + c.clearance
    blind = model.button_access.boot == model.button_access.reset == "open-case"
    depth = c.seat_back.depth if blind else c.roof
    ledges = len(model.bridge_radii)
    cone_depth = depth - ledges * c.layer
    for ring, z in [
        (seat + 0.1, h),
        (seat, h - 0.1),
        (seat, h - d.seat_start),
        (d.throat + ledges * c.layer, h - cone_depth),
    ]:
        profile.append(twelve(ring, ring * 0.215, z))
    outside = profile
    profile = []
    if blind:
        # A recessed bridge seals the pocket even when the logo is removed. Its
        # underside can sag slightly while printing without touching the inlay.
        back = depth + c.seat_back.thickness
        radius = d.throat + 0.5
        for ring, z in [(radius, h - back), (radius + back - c.roof, h - c.roof)]:
            profile.append(twelve(ring, ring * 0.215, z))
    skin(c.wall, h - c.roof)
    skin(c.wall, c.floor + 0.16)
    skin(c.wall - 0.16, c.floor)
    shell = loft(model.parts[1].name, profile + outside, loop=not blind)

    # Every new ledge bridges six small corners of the preceding opening.
    # Alternating the flats leaves no floating islands on the inverted print.
    for i, radius in enumerate(model.bridge_radii):
        angles = [j * pi / 3 + (i % 2) * pi / 6 for j in range(6)]
        z0 = h - cone_depth - (i + 1) * c.layer
        rings = [[(radius * cos(a), radius * sin(a), z) for a in angles] for z in (z0, h + 0.1)]
        combine(shell, loft("Recessed bridge", rings))

    combine(
        shell,
        notch(
            b.usb.x,
            min(d.usb_face_y - 0.2, d.inner - 2),
            r + 1,
            c.floor - 2,
            d.aperture_top,
            2 * d.aperture_half,
            c.plug.radius,
        ),
    )
    rf = b.antenna
    x, y = rf.center
    if model.antenna_bay:
        bay = model.antenna_bay
        pockets(shell, model)
        # A little corner relief, entirely internal, lets the loaded tray
        # slide into the shell without abrading the edges of the antenna.
        combine(shell, slab(*bay.center, *bay.bed_mm, c.floor - 0.5, bay.fpc_top_z + 0.35, 0.35))
        for side in (-1, 1):
            depth = 1.3
            y_stop = d.pcb_y - b.pcb.length / 2 - c.clearance - depth / 2
            attach(
                shell,
                slab(
                    side * d.rear_stop_x,
                    y_stop,
                    1.8,
                    depth,
                    d.pcb_bottom + 0.2,
                    h - back + 0.3,
                    0.22,
                ),
            )
    else:
        # Mill from below, leaving an uninterrupted thin, nonmetallic outer skin.
        combine(shell, slab(x, y, rf.width, rf.length, h - c.roof - 0.3, h - c.rf_skin, 0.35))
        if hasattr(rf, "wall_span"):
            thin_wall(shell, model)

    for switch in ("boot", "reset"):
        if getattr(model.button_access, switch) == "probe hole":
            x, y = getattr(b.buttons, switch)
            a = b.probe_diameter / 2
            combine(
                shell, round_bore(x, y, [(h - c.roof - 0.3, a), (h - 0.16, a), (h + 0.2, a + 0.36)])
            )
    # Four stops only over the bare castellated borders constrain lift during unplugging.
    for side in (-1, 1):
        for end in (-1, 1):
            x = side * (b.pcb.width / 2 - b.keepout.edge_land + 0.59)
            y = d.pcb_y + end * d.keeper_y
            attach(shell, slab(x, y, 1.18, 2.3, d.keeper_z, h - c.roof + 0.2, 0.36))
    return finish(shell)
