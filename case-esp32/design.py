"""Resolve a board drawing and print settings without requiring Blender. All lengths are mm."""

import json
import math
from pathlib import Path
from types import SimpleNamespace

from routing import bay_layout, route

HERE = Path(__file__).resolve().parent


def load(name):
    return json.loads((HERE / name).read_text())


def override(target, changes):
    """Reject misspelled settings, including ones in nested objects."""
    for key, value in changes.items():
        if key not in target:
            raise ValueError(f"Unknown board setting {key!r}")
        if isinstance(target[key], dict):
            override(target[key], value)
        else:
            target[key] = value


def namespace(data):
    return json.loads(json.dumps(data), object_hook=lambda obj: SimpleNamespace(**obj))


def projection(x, y):
    """Smallest apothem of our twelve-sided section containing (x, y)."""
    return max(x * math.cos(i * math.pi / 6) + y * math.sin(i * math.pi / 6) for i in range(12))


def bridge_radii(c, throat):
    """Plan overlapping hexagons to close the blind pocket in short, supported chords."""
    back = c.seat_back
    if back.bridge_limit <= 0:
        raise ValueError("Bridge limit must be positive")
    # The hexagons alternate by 30°. Keep one layer of air under the inlay.
    # Each chord spans at most the hexagon radius. Only the final cap spans a diameter.
    overlap = getattr(back, "overlap", 0.2)
    available = math.floor((back.depth - c.medallion_thickness) / c.layer + 1e-6) - 1
    for steps in range(available + 1):
        radius = throat + steps * c.layer
        radii = []
        for _ in range(steps):
            radii.append(round(radius + overlap, 6))
            radius = radii[-1] * math.cos(math.pi / 6)
        if radii:
            span = max(radii[0], 2 * radii[-1])
        else:
            span = 2 * throat / math.cos(math.pi / 12)
        if span <= back.bridge_limit:
            return radii
    raise ValueError("Enlarge the pocket depth or reduce medallion_ratio to meet bridge_limit")


def resolve(preset=None):
    spec = load("board_spec.json")
    chosen = preset or spec["preset"]
    board = load("board_presets.json")[chosen]
    # Measurements of one physical sample must never migrate to a different PCB.
    if chosen == spec["preset"]:
        override(board, spec["board_overrides"])
    b = namespace(board)
    internal = getattr(b.antenna, "mount", None) == "internal-tray"
    case = dict(spec["case"])
    if internal:
        for k in (
            "medallion_thickness",
            "medallion_ratio",
            "engraving_depth",
            "engraving_width",
            "seat_back",
        ):
            case[k] = case["internal_fpc"][k]
    c = namespace(case)
    pcb, usb, rf, plug = b.pcb, b.usb, b.antenna, c.plug
    gap = c.clearance

    def up(n):
        return round(c.layer * math.ceil(n / c.layer - 1e-8), 6)

    if not (0 < c.layer <= 0.3 and 0 < gap < 0.5 and 0 <= c.rib_preload < 0.2):
        raise ValueError("Check nozzle-size clearances, rib preload and layer height")
    if min(pcb.thickness, pcb.length, pcb.width, usb.depth, usb.height, usb.width) <= 0:
        raise ValueError("PCB and receptacle dimensions must be positive")
    if plug.width < 12.5 or plug.height < 7 or plug.gap < 0.2:
        raise ValueError("Keep at least a 12.5 × 7 mm plug and 0.2 mm clearance")
    if not (0 < c.rf_skin <= 1.0 and c.wall >= 1.2 and c.floor >= 1.2 and c.lip_width >= 1):
        raise ValueError("Check roof skin, floor, wall and lip thickness")
    if not (0.2 <= c.plan_fillet_ratio <= 0.6 and 0.2 < c.medallion_ratio <= 0.6):
        raise ValueError("Keep the twelve flats visible and leave space for the medallion")
    if min(c.seam_inset, c.engraving_width, c.engraving_depth, plug.radius) <= 0:
        raise ValueError("Use positive notch and logo dimensions")
    if min(b.keepout.top, b.keepout.bottom) < 0 or plug.approach <= 0:
        raise ValueError("Keepouts and the plug approach cannot be negative")
    if c.medallion_thickness - c.engraving_depth < 0.75 or c.roof < c.medallion_thickness + 0.5:
        raise ValueError("Too little material under logo or beneath the medallion edge")
    if abs(usb.x) + usb.width / 2 + 0.6 >= pcb.width / 2 or usb.overhang < 0:
        raise ValueError("USB socket must face out through the +Y board edge")
    if not (0.8 <= b.keepout.edge_land < pcb.width / 4):
        raise ValueError("The side support rails need a component-free PCB land")
    if not (
        {"boot", "reset"}
        <= set(board["buttons"])
        <= {"boot", "reset", "boot_access", "reset_access"}
    ) or rf.type not in ("onboard", "external"):
        raise ValueError("Check button names and antenna type")
    controls = {name: board["buttons"].get(name + "_access", "auto") for name in ("boot", "reset")}
    if not set(controls.values()) <= {"open-case", "auto", "pinhole"}:
        raise ValueError("Set button access to open-case, auto or pinhole")
    blind = all(mode == "open-case" for mode in controls.values())
    if (blind and b.probe_diameter != 0) or (not blind and b.probe_diameter <= 0):
        raise ValueError("Use zero probe diameter only when both switches require opening the case")
    if blind and (c.seat_back.depth <= c.roof or c.seat_back.thickness < 0.75):
        raise ValueError("A closed medallion seat needs a printable backing below the roof")
    if hasattr(rf, "wall_span") and (
        rf.type != "onboard" or rf.center[1] >= 0 or rf.wall_span < rf.width
    ):
        raise ValueError("The thin rear wall must cover the onboard antenna")

    half_width, half_length = pcb.width / 2, pcb.length / 2
    # Size to the *rectangular* corners, even on radius-cut PCBs. The extra allowance
    # covers the plan fillets and keeps the three perimeters of the lip intact.
    support = projection(half_width, half_length)
    r = up(support + c.wall + c.lip_width + 2 * gap + 0.3)
    board_y = 0
    offsets = [0] * 12
    if internal:
        settings = c.internal_fpc
        if not blind or rf.type != "external":
            raise ValueError("The internal FPC design uses an open-case lid and a separate antenna")
        r = max(r, settings.across_flats / 2)
        board_y = r - settings.recess - half_length - usb.overhang
        # Slightly longer cardinal flats give the corners of the adhesive
        # recess room without increasing the footprint in either axis.
        a, b_offset = settings.diagonal_offsets
        offsets = [0, a, b_offset, 0, b_offset, a] * 2
        if settings.snap.engagement + gap > c.wall - c.rf_skin:
            raise ValueError("Snap pockets would weaken the shell")
    inner = r - c.wall
    radius = r * c.plan_fillet_ratio
    opening_w, opening_h = getattr(usb, "opening_min", (0, 0))
    opening_half = max(
        plug.width / 2 + plug.gap + 0.45 * plug.radius,
        usb.width / 2 + gap,
        opening_w / 2 + plug.radius,
    )
    # Guarantee clearance even for a square-edged overmold inside the rounded corners.
    extra = plug.radius * (1 - math.sqrt(1 - 0.55**2)) + 0.02  # tessellated arc allowance
    plug_above = max(plug.height / 2 + plug.gap + extra, usb.height / 2 + gap)
    plug_below = max(plug.height / 2 + plug.gap, usb.height / 2 + gap)
    standoff = up(
        max(c.min_standoff, b.keepout.bottom + gap, plug_below - pcb.thickness - usb.z_above_top)
    )
    bottom = c.floor + standoff
    if internal:
        bottom = max(bottom, up(c.rf_skin + rf.fpc_height + settings.board_under_gap))
    top = bottom + pcb.thickness
    usb_z = top + usb.z_above_top
    mouth = board_y + half_length + usb.overhang
    aperture_top = max(usb_z + plug_above, c.floor + opening_h + 0.01)
    h = up(max(top + b.keepout.top + gap, aperture_top) + c.roof)
    if blind:
        h = max(h, up(top + b.keepout.top + gap + c.seat_back.depth + c.seat_back.thickness))
    bay = None
    if internal:
        h = max(
            h,
            settings.height,
            up(top + rf.ufl_height + 3 + c.seat_back.depth + c.seat_back.thickness),
        )
        bay = bay_layout(b, c, board_y, top)
        for length in {rf.cable, *rf.cable_variants}:
            route(rf, namespace(bay), length)
    if mouth > r or abs(usb.x) + opening_half >= inner:
        raise ValueError("Socket or plug requires a larger shell")
    if abs(usb.x) + opening_half > half_width - 0.8:
        raise ValueError("Plug leaves too little material at the tray corners")
    if c.shoulder_radius / math.sqrt(2) + c.top_bevel > h - c.floor - 1.5:
        raise ValueError("Shoulder would run into the lower rollover")
    if (
        min(rf.width, rf.length) <= 0
        or abs(rf.center[0]) > half_width
        or abs(rf.center[1]) > half_length
    ):
        raise ValueError("Check antenna dimensions and board-local center")

    coin = round(r * c.medallion_ratio, 1)
    if rf.type == "onboard":
        nearest = [max(0, abs(x) - d / 2) for x, d in zip(rf.center, [rf.width, rf.length])]
        coin = min(coin, math.floor((projection(*nearest) - gap - 0.85) * 10) / 10)
    # An outer probe must clear the seat wall. An inner switch can be reached by
    # lifting the coin without damaging the engraving or removing the shell.
    access = {}
    # 1.15 mm of printable black land after the 0.1 and 0.16 mm lead-in chamfers.
    border = 1.15 + 0.10 + 0.16
    for name in ("boot", "reset"):
        x, y = board["buttons"][name]
        if abs(x) >= half_width or abs(y) >= half_length:
            raise ValueError(f"{name} lies outside the board")
        if controls[name] == "open-case":
            access[name] = "open-case"
            continue
        if projection(x, y) >= coin:
            coin = min(
                coin, math.floor((projection(x, y) - gap - b.probe_diameter / 2 - border) * 10) / 10
            )
    if coin < 6:
        raise ValueError("Button or RF window crowds the logo. Adjust the layout or inlay ratio")
    seat_start = c.medallion_thickness - 0.24 - gap
    throat = coin + gap - ((c.seat_back.depth if blind else c.roof) - seat_start)
    if throat <= 0:
        raise ValueError("Medallion seat is too deep for its diameter")
    for name in ("boot", "reset"):
        if name in access:
            continue
        x, y = board["buttons"][name]
        dist = projection(x, y)
        if controls[name] == "auto" and dist + b.probe_diameter / 2 <= throat - 0.15:
            access[name] = "lift medallion"
        elif dist - b.probe_diameter / 2 >= coin + gap + border - 1e-6:
            access[name] = "probe hole"
        else:
            raise ValueError(f"{name} crosses medallion seat. Adjust medallion_ratio")

    front_stop = getattr(b.keepout, "front_stop_x", half_width - pcb.corner - 0.72)
    rear_stop = getattr(b.keepout, "rear_stop_x", half_width - pcb.corner - 0.72)
    end_clearance = getattr(b.keepout, "end_clearance", pcb.corner + 1)
    keeper_y = pcb.length * getattr(b.keepout, "keeper_fraction", 0.185)
    if not (
        0.7 < min(front_stop, rear_stop)
        and max(front_stop, rear_stop) + 0.69 <= half_width - pcb.corner
    ):
        raise ValueError("End stops must seat against the straight PCB edges")
    if not (1.15 < keeper_y < half_length - end_clearance - 1.15):
        raise ValueError("Lift keepers need matching rail support")
    values = dict(
        apothem=r,
        pcb_y=board_y,
        corner=radius,
        inner=inner,
        height=h,
        pcb_bottom=bottom,
        pcb_top=top,
        usb_z=usb_z,
        usb_face_y=mouth,
        recess=r - mouth,
        aperture_half=opening_half,
        aperture_top=aperture_top,
        coin=coin,
        throat=throat,
        seat_start=seat_start,
        keeper_y=keeper_y,
        rail_span=pcb.length - 2 * end_clearance,
        front_stop_x=front_stop,
        rear_stop_x=rear_stop,
        guide_z=top + 0.15,
        stop_z=top - 0.15,
        keeper_z=top + gap,
    )
    dims = {k: round(v, 6) for k, v in values.items()}
    dims["facet_offsets"] = offsets
    parts = load("parts.json")["parts"]
    for part in parts:
        # Reference boxes and nominal joint annotations apply to the signed-off
        # sample only. The actual STL extents go into the build report.
        part.pop("reference_bbox")
        part.pop("joint")
    return {
        "preset": chosen,
        "units": "mm",
        "board": board,
        "case": case,
        "dimensions": dims,
        "button_access": access,
        "antenna_bay": bay,
        "bridge_radii": bridge_radii(c, throat) if blind else [],
        "parts": parts,
    }
