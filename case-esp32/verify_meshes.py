"""Read the actual binary STLs, without Blender's import-time mesh repair."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import struct
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))


def read_stl(path):
    data = path.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    if not count or len(data) != 84 + 50 * count:
        raise ValueError(f"{path.name}: invalid binary STL length")
    index, triangles = {}, []
    for row in struct.iter_unpack("<12fH", data[84:]):
        if not all(map(math.isfinite, row[:-1])):
            raise ValueError(f"{path.name}: non-finite coordinate")
        points = (row[3:6], row[6:9], row[9:12])
        triangles.append(tuple(index.setdefault(p, len(index)) for p in points))
    return list(index), triangles


def bridge_spans(points, triangles):
    """Upper bound for each horizontal bridge from the actual print-oriented STL.

    Project every level, downward-facing region above the bed. The longest pair of
    vertices in a connected region bounds every possible slicer bridge direction.
    """
    neighbors = defaultdict(set)
    for f in triangles:
        a, b, c = (points[i] for i in f)
        if a[2] < 1e-5 or max(abs(a[2] - b[2]), abs(a[2] - c[2])) > 1e-5:
            continue
        if (b[0] - a[0]) * (c[1] - a[1]) >= (c[0] - a[0]) * (b[1] - a[1]):
            continue
        for i in f:
            neighbors[i].update(f)
    spans = []
    while neighbors:
        stack = {next(iter(neighbors))}
        region = []
        while stack:
            index = stack.pop()
            if index in neighbors:
                region.append(points[index])
                stack.update(neighbors.pop(index))
        spans.append(max(math.dist(a, b) for a in region for b in region))
    return spans


def inspect(path, part):
    import bmesh
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree

    points, faces = read_stl(path)
    verts = list(map(Vector, points))
    bounds = [(min(axis), max(axis)) for axis in zip(*points)]
    extents = [round(hi - lo, 5) for lo, hi in bounds]
    if (
        abs(bounds[2][0]) > 1e-5
        or min(extents) <= 0
        or any(abs(a - b) > 0.0001 for a, b in zip(part["size_mm"], extents))
        or len(faces) >= part["max_triangles"]
    ):
        raise ValueError(f"{path.name}: size, bed or budget mismatch {extents}, {len(faces)}")
    edges, areas = Counter(), []
    for i, j, k in faces:
        edges.update([(i, j), (j, k), (k, i)])
        a, b, c = verts[i], verts[j], verts[k]
        areas.append((b - a).cross(c - a).length / 2)
    bad = sum(v != 1 or edges[j, i] != 1 for (i, j), v in edges.items())
    tiny = sum(a <= 1e-7 for a in areas)
    if tiny or bad:
        failures = [
            (areas[i], [points[v] for v in faces[i]]) for i in range(len(faces)) if areas[i] <= 1e-7
        ]
        raise ValueError(f"{path.name}: {tiny} degenerate, {bad} edge incidences, {failures[:3]}")

    mesh = bmesh.new()
    bmverts = [mesh.verts.new(point) for point in points]
    for face in faces:
        mesh.faces.new(tuple(bmverts[i] for i in face))
    mesh.normal_update()
    nonmanifold = sum(not e.is_manifold or not e.is_contiguous for e in mesh.edges)
    badverts = sum(not v.is_manifold for v in mesh.verts)
    volume = mesh.calc_volume(signed=True)
    euler = len(mesh.verts) - len(mesh.edges) + len(mesh.faces)
    pending = set(mesh.verts)
    bodies = 0
    while pending:
        bodies += 1
        stack = [pending.pop()]
        while stack:
            v = stack.pop()
            for edge in v.link_edges:
                other = edge.other_vert(v)
                if other in pending:
                    pending.remove(other)
                    stack.append(other)
    mesh.free()
    tree = BVHTree.FromPolygons(points, faces, all_triangles=True)
    overlaps = [
        (i, j) for i, j in tree.overlap(tree) if i < j and set(faces[i]).isdisjoint(faces[j])
    ]
    if bodies != 1 or nonmanifold or badverts or volume <= 0 or overlaps:
        raise ValueError(
            f"{path.name}: {bodies} bodies, {nonmanifold} edges, {badverts} vertices, "
            f"{volume} mm3, {len(overlaps)} non-adjacent intersections {overlaps[:4]}"
        )
    bridges = bridge_spans(points, faces)
    report = dict(
        file=path.name,
        size_mm=extents,
        bed_z_mm=round(bounds[2][0], 6),
        max_flat_bridge_mm=round(max(bridges, default=0), 5),
        flat_bridges=len(bridges),
        triangles=len(faces),
        volume_mm3=round(volume, 4),
        min_area_mm2=round(min(areas), 9),
        bodies=bodies,
        genus=1 - euler // 2,
        non_manifold_edges=nonmanifold,
        non_manifold_vertices=badverts,
        degenerate_faces=tiny,
        non_adjacent_intersections=len(overlaps),
        sha256=sha256(path.read_bytes()).hexdigest(),
    )
    print("PASS", path.name, report, flush=True)
    sign = -1 if part["print_face"] == "top" else 1
    assembled = [(x, sign * y, part["print_origin_z"] + sign * z) for x, y, z in points]
    return report, BVHTree.FromPolygons(assembled, faces, all_triangles=True)


def check_antenna(model, trees, clear_box, expect):
    """Check the actual solids under the complete FPC and around both coax paths."""
    from itertools import product
    from routing import bend_radius, route

    tray, shell, _ = trees
    d, bay, b = model.dimensions, model.antenna_bay, model.board
    rf = b.antenna
    sx, sy = bay.center
    w, h = ((a + rf.fpc_tolerance) / 2 for a in rf.fpc_mm)
    bounds = [(sx - w, sx + w), (sy - h, sy + h)]
    clear_box("FPC including solder allowance", [*bounds, (bay.floor_z + 0.001, bay.fpc_top_z)])
    for i, j in product(range(-6, 7), range(-4, 5)):
        x, y = sx + i * w / 6, sy + j * h / 4
        expect(tray, (x, y, -1), (0, 0, 1), 1, "solid FPC underside")
        expect(tray, (x, y, bay.fpc_top_z), (0, 0, -1), rf.fpc_height, "flat antenna bed")
    for axis in range(2):
        direction = [0, 0, 0]
        for sign in (-1, 1):
            direction[axis] = sign
            expect(
                tray,
                (sx, sy, bay.floor_z + 0.22),
                tuple(direction),
                bay.bed_mm[axis] / 2,
                "adhesive shelf boundary",
            )
    if d.pcb_bottom - bay.fpc_top_z < model.case.internal_fpc.board_under_gap - 0.001:
        raise ValueError("FPC pressed under PCB")
    shield = b.keepout
    dx, dy, dz = shield.shield_mm
    cx, cy = shield.shield_center
    cy += d.pcb_y
    shield_gap = cy - dy / 2 - (sy + h)
    if shield_gap <= 0:
        raise ValueError("Antenna could overlap the XIAO shield can in plan")

    x, y, z = bay.ufl
    clear_box(
        "mated U.FL",
        [
            (x - rf.width / 2, x + rf.width / 2),
            (y - rf.length / 2, y + rf.length / 2),
            (d.pcb_top, z + 0.85),
        ],
    )
    headroom = shell.ray_cast((x, y, d.pcb_top + rf.ufl_height), (0, 0, 1))[3]
    if headroom is None or headroom < 3 - 1e-4:
        raise ValueError("U.FL lacks 3 mm of free height")
    boxes = [
        [(cx - dx / 2, cx + dx / 2), (cy - dy / 2, cy + dy / 2), (d.pcb_top, d.pcb_top + dz)],
        [
            (-b.pcb.width / 2, b.pcb.width / 2),
            (d.pcb_y - b.pcb.length / 2, d.pcb_y + b.pcb.length / 2),
            (d.pcb_bottom, d.pcb_top),
        ],
    ]
    wire_r = (rf.diameter + rf.diameter_tolerance) / 2
    checks = []
    for length in dict.fromkeys([rf.cable, *rf.cable_variants]):
        pts = route(rf, bay, length)
        segments = [math.dist(p, q) for p, q in zip(pts, pts[1:])]
        radius = min(bend_radius(*abc) for abc in zip(pts, pts[1:], pts[2:]))
        # Distance to any solid can decrease by at most half a sample spacing
        # between samples. Deduct that and the maximum jacket radius.
        margin = wire_r + max(segments) / 2
        plastic = min(tree.find_nearest(pt)[3] for pt in pts for tree in trees) - margin
        # In the lid's frame the coax moves down as the lid lifts. Bound
        # clearance continuously using the half-step in each direction.
        step = model.case.layer
        lift = (
            min(
                shell.find_nearest((a, b, c - i * step))[3]
                for a, b, c in pts
                for i in range(math.ceil(d.height / step) + 1)
            )
            - margin
            - step / 2
        )
        board = (
            min(
                math.hypot(*(max(lo - a, 0, a - hi) for (lo, hi), a in zip(box, p)))
                for p in pts
                for box in boxes
            )
            - margin
        )
        if min(plastic, board, lift) <= 0 or radius - wire_r < rf.bend_clearance:
            raise ValueError(
                f"{length} mm coax clearance: case {plastic}, board {board}, lift {lift}, radius {radius}"
            )
        if any(math.dist(p, q) < 2 * margin for i, p in enumerate(pts) for q in pts[i + 16 :]):
            raise ValueError("Overlapping coax turns")
        checks.append(
            {
                "length_mm": round(sum(segments), 4),
                "min_bend_radius_mm": round(radius, 4),
                "min_case_clearance_mm": round(plastic, 4),
                "min_lid_removal_clearance_mm": round(lift, 4),
                "min_inside_bend_radius_mm": round(radius - wire_r, 4),
                "min_pcb_clearance_mm": round(board, 4),
            }
        )
    return {
        "mount": bay.mount,
        "bed_mm": bay.bed_mm,
        "rf_skin_mm": bay.floor_z,
        "fpc_max_height_mm": rf.fpc_height,
        "shield_gap_mm": bay.shield_gap,
        "shield_gap_with_max_fpc_mm": round(shield_gap, 5),
        "pcb_tail_overlap_mm": bay.pcb_tail_overlap,
        "pcb_vertical_gap_mm": round(d.pcb_bottom - bay.fpc_top_z, 5),
        "ufl_headroom_mm": round(headroom, 5),
        "coax": checks,
    }


def check_fit(data, trees):
    """Probe the reassembled print meshes, including the full plug approach volume."""
    from itertools import product
    from mathutils.bvhtree import BVHTree
    from design import namespace

    model = namespace(data)
    b, c, d = model.board, model.case, model.dimensions
    tray, shell, coin = trees
    half_width, half_length = b.pcb.width / 2, b.pcb.length / 2
    epsilon = 0.001

    def clear_box(name, bounds):
        corners = list(product(*bounds))
        sides = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
        solid = BVHTree.FromPolygons(corners, sides)
        center = tuple((lo + hi) / 2 for lo, hi in bounds)
        for part, tree in zip(model.parts, trees):
            if tree.overlap(solid):
                raise ValueError(f"{part.name} intrudes into {name}")
            # Catch a keepout entirely enclosed inside a solid.
            direction = (0.145, 0.233, 1.0)
            loc, normal, _, _ = tree.ray_cast(center, direction)
            if loc is not None and normal.dot(direction) > 0:
                raise ValueError(f"{name} inside {part.name}")

    def expect(tree, origin, direction, distance, label):
        hit = tree.ray_cast(origin, direction)[3]
        if hit is None or abs(hit - distance) > 0.002:
            raise ValueError(f"{label}: expected {distance:.4f} mm, measured {hit}")

    # Unchamfered corners are conservative. Exclude only exact rail contact.
    clear_box(
        "board",
        [
            (-half_width, half_width),
            (d.pcb_y - half_length, d.pcb_y + half_length),
            (d.pcb_bottom + epsilon, d.pcb_top),
        ],
    )
    component_x = half_width - b.keepout.edge_land - epsilon
    for x, y in product(range(-6, 7), repeat=2):
        expect(
            tray,
            (x * component_x / 6, d.pcb_y + y * half_length / 6, -1),
            (0, 0, 1),
            1,
            "solid bottom",
        )
    for name, z in [
        ("bottom", (d.pcb_bottom - b.keepout.bottom, d.pcb_bottom)),
        ("top", (d.pcb_top, d.pcb_top + b.keepout.top)),
    ]:
        if z[1] > z[0]:
            clear_box(
                name + " components",
                [(-component_x, component_x), (d.pcb_y - half_length, d.pcb_y + half_length), z],
            )

    socket = b.usb
    clear_box(
        "receptacle",
        [
            (socket.x - socket.width / 2, socket.x + socket.width / 2),
            (d.usb_face_y - socket.depth, d.usb_face_y),
            (d.usb_z - socket.height / 2, d.usb_z + socket.height / 2),
        ],
    )
    plug = c.plug
    half_w, half_h = plug.width / 2 + plug.gap, plug.height / 2 + plug.gap
    clear_box(
        "plug and clearance",
        [
            (socket.x - half_w, socket.x + half_w),
            (d.usb_face_y, max(d.apothem + 2, d.usb_face_y + plug.approach)),
            (d.usb_z - half_h + epsilon, d.usb_z + half_h),
        ],
    )

    if hasattr(socket, "opening_min"):
        width, height = socket.opening_min
        clear_box(
            "specified minimum USB opening",
            [
                (socket.x - width / 2, socket.x + width / 2),
                (d.usb_face_y, d.usb_face_y + plug.approach),
                (c.floor + epsilon, c.floor + height),
            ],
        )

    for side in (-1, 1):
        expect(
            tray,
            (side * half_width, d.pcb_y, (d.pcb_top + d.pcb_bottom) / 2),
            (side, 0, 0),
            c.clearance,
            "PCB guide",
        )
        for end in (-1, 1):
            x, y = side * (half_width - b.keepout.edge_land / 2), d.pcb_y + end * d.keeper_y
            expect(tray, (x, y, d.pcb_top), (0, 0, -1), b.pcb.thickness, "support rail")
            expect(shell, (x, y, d.pcb_top), (0, 0, 1), c.clearance, "PCB keeper")
            x = side * (d.front_stop_x if end > 0 else d.rear_stop_x)
            expect(
                shell if model.antenna_bay and end < 0 else tray,
                (x, d.pcb_y + end * half_length, (d.pcb_top + d.pcb_bottom) / 2),
                (0, end, 0),
                c.clearance,
                "end stop",
            )
        # Flat-to-flat seating clearances away from intentional crush ribs.
        y = 1.0
        expect(
            shell,
            (side * (d.inner - c.clearance), y, c.floor + 0.8),
            (side, 0, 0),
            c.clearance,
            "shell joint",
        )
        expect(shell, (side * d.coin, 0, d.height - 0.5), (side, 0, 0), c.clearance, "inlay joint")
    webs = {}
    above_actuators = {}
    blind = all(v == "open-case" for v in data["button_access"].values())
    if blind:
        expect(shell, (0, 0, d.height + 1), (0, 0, -1), 1 + c.seat_back.depth, "closed seat")
        expect(
            shell,
            (0, 0, d.pcb_top),
            (0, 0, 1),
            d.height - c.seat_back.depth - c.seat_back.thickness - d.pcb_top,
            "seat backing",
        )
    for name in ("boot", "reset"):
        x, y = data["board"]["buttons"][name]
        y += d.pcb_y
        if data["button_access"][name] == "open-case":
            distance = shell.ray_cast((x, y, d.pcb_top), (0, 0, 1))[3]
            if distance is None:
                raise ValueError(f"Unwanted button aperture over {name}")
            clearance = distance - getattr(b.keepout, "button_height", b.keepout.top)
            if clearance < 0.5:
                raise ValueError(f"Less than 0.5 mm above {name}")
            above_actuators[name] = round(clearance, 4)
            if tray.ray_cast((x, y, d.pcb_top), (0, 0, 1))[0] is not None:
                raise ValueError(f"{name} is obstructed with the shell removed")
            continue
        probe_r = b.probe_diameter / 2 - 0.02
        lifted = data["button_access"][name] == "lift medallion"
        for i in range(17):
            theta = i * math.pi / 8
            r = 0 if i == 16 else probe_r
            start = (x + r * math.cos(theta), y + r * math.sin(theta), d.height + 1)
            for tree in trees[:2] if lifted else trees:
                if tree.ray_cast(start, (0, 0, -1), d.height + 1 - d.pcb_top)[0] is not None:
                    raise ValueError(f"{name} obstructed on probe ray {i}")
        if not lifted:
            # Measure the two black lands in the actual mesh just below its upper face.
            from mathutils import Vector

            angle = round(math.atan2(y, x) / (math.pi / 6)) * math.pi / 6
            direction = Vector((math.cos(angle), math.sin(angle), 0))
            center = Vector((x, y, d.height - 0.001))
            webs[name] = {}
            for sign, label in [(-1, "inlay"), (1, "shoulder")]:
                edge = shell.ray_cast(center, direction * sign)[0]
                if edge is None:
                    raise ValueError(f"{name} bore missing")
                width = shell.ray_cast(edge + direction * sign * 0.005, direction * sign)[3]
                if width is None or width < 1.0:
                    raise ValueError(f"Insufficient material between {name} and {label}")
                webs[name][label] = round(width + 0.005, 4)

    rf = b.antenna
    x, y = rf.center
    antenna = None
    if model.antenna_bay:
        antenna = check_antenna(model, trees, clear_box, expect)
    else:
        for i, j in product((-0.4, 0, 0.4), repeat=2):
            x0, y0 = x + i * rf.width, y + j * rf.length
            expect(
                shell, (x0, y0, d.pcb_top), (0, 0, 1), d.height - c.rf_skin - d.pcb_top, "RF window"
            )
            expect(shell, (x0, y0, d.height + 1), (0, 0, -1), 1, "RF skin")
        if hasattr(rf, "wall_span"):
            # Shoot normally through the closest rear facet at the ceramic chip.
            angle = round(math.atan2(y, x) / (math.pi / 6)) * math.pi / 6
            dx, dy = math.cos(angle), math.sin(angle)
            for z in (d.pcb_top, d.pcb_top + 0.8, d.pcb_top + 1.6):
                inner = shell.ray_cast((x, y, z), (dx, dy, 0))[0]
                if inner is None:
                    raise ValueError("Open RF wall")
                expect(
                    shell,
                    (inner.x + dx * epsilon, inner.y + dy * epsilon, z),
                    (dx, dy, 0),
                    c.rf_skin - epsilon,
                    "rear RF skin",
                )
    if rf.type == "onboard" or model.antenna_bay:
        # Sample the wall at the seam and through the port. Only a single
        # contiguous opening on the USB end may cross these planes.
        for z in (c.floor + 0.05, c.floor + 0.65, d.usb_z):
            gaps = []
            for i in range(1440):
                a = i * math.pi / 720
                direction = (math.cos(a), math.sin(a), 0)
                gaps.append(shell.ray_cast((0, 0, z), direction)[0] is None)
            if sum(v and not gaps[i - 1] for i, v in enumerate(gaps)) != 1 or not gaps[360]:
                raise ValueError("Expected USB-C as the only opening in the wall")
    expect(coin, (0, 0, d.height + 1), (0, 0, -1), 1, "flush inlay")
    x, y = (12.42 - 56) * 0.015 * d.coin, (56 - 56.73) * 0.015 * d.coin
    expect(coin, (x, y, d.height + 1), (0, 0, -1), 1 + c.engraving_depth, "engraving depth")
    roof_depth = c.seat_back.depth + c.seat_back.thickness if blind else c.roof
    return {
        "assembled_mm": [*model.parts[1].size_mm[:2], d.height],
        "pcb_envelope_and_component_keepouts": "clear",
        "pcb_side_end_and_keeper_gap_mm": c.clearance,
        "min_roof_clearance_above_keepout_mm": round(
            d.height - roof_depth - d.pcb_top - b.keepout.top, 4
        ),
        "plug_sweep_mm_including_gap": [round(2 * half_w, 4), round(2 * half_h, 4)],
        "plug_depth_from_nominal_flat_mm": d.recess,
        "plug_approach_mm": plug.approach,
        "clear_aperture_center_height_mm": round(d.aperture_top - c.floor, 5),
        "button_access": data["button_access"],
        "probe_diameter_mm": b.probe_diameter,
        "switch_headroom_mm": above_actuators,
        "switch_lands_mm": webs,
        "vent_slots": 0,
        "open_underside_channels": 0,
        "inlay_backing_mm": c.seat_back.thickness if blind else 0,
        "side_openings": ["USB-C"],
        "antenna_bay": antenna,
        "rf_wall_mm": c.rf_skin if hasattr(rf, "wall_span") or antenna else None,
        "rf": f"{c.rf_skin} mm tray skin" if antenna else f"{c.rf_skin} mm roof skin",
        "inlay_flush": True,
        "engraving_depth_mm": c.engraving_depth,
    }


def verify(folder, out):
    data = json.loads((folder / "geometry.json").read_text())
    meshes, trees = [], []
    for part in data["parts"]:
        report, tree = inspect(folder / (part["name"] + ".stl"), part)
        if report["max_flat_bridge_mm"] > data["case"]["seat_back"]["bridge_limit"]:
            raise ValueError(f"{part['name']} exceeds horizontal bridge limit")
        meshes.append(report)
        trees.append(tree)
    if all(mode == "open-case" for mode in data["button_access"].values()) and any(
        m["genus"] for m in meshes
    ):
        raise ValueError("A through-hole remains in a closed-face part")
    result = {"preset": data["preset"], "meshes": meshes, "fit": check_fit(data, trees)}
    print("PASS assembly", result["fit"], flush=True)
    out.mkdir(parents=True, exist_ok=True)
    (out / "verification.json").write_text(json.dumps(result, indent=2) + "\n")


def main():
    from generate_case import studio

    native = "bpy" not in sys.modules
    args = (
        sys.argv[1:]
        if native
        else (sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=HERE)
    parser.add_argument("--out", type=Path, default=HERE / "build" / "verification")
    opt = parser.parse_args(args)
    if native:
        src = opt.input.resolve()
        files = [
            HERE / n for n in ("generate_case.py", "verify_meshes.py", "design.py", "routing.py")
        ]
        files += [src / "geometry.json", *sorted(src.glob("*.stl"))]
        studio(
            opt.out,
            files,
            HERE / "verify_meshes.py",
            ["--input", str(src.relative_to(HERE.parent))],
        )
    else:
        verify(opt.input, Path(os.environ.get("STUDIO_BLENDER_OUT", opt.out)))


if __name__ == "__main__":
    main()
