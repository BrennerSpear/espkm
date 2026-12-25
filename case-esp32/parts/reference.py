"""A recognizable headerless-board stand-in. Never part of the print set."""

from math import cos, pi, sin

import bpy
from mathutils import Vector

from routing import route

from .mesh import combine, loft, rectangle, round_bore, slab


def board(model, material, shade):
    board, d = model.board, model.dimensions
    pcb, rf, usb = board.pcb, board.antenna, board.usb
    half_width, half_length, base, z = pcb.width / 2, pcb.length / 2, d.pcb_bottom, d.pcb_top
    xiao = model.preset == "xiao-esp32s3"
    tiny = model.preset == "tinys3d"
    collection = bpy.data.collections.new("PCB • dimensioned stand-in")
    bpy.context.scene.collection.children.link(collection)
    root = bpy.data.objects.new(board.title, None)
    root.empty_display_size = 1.5
    collection.objects.link(root)
    root.location.y = d.pcb_y

    solder = material("Solder mask", "182226", 0.42)
    metal = material("Nickel", "D5D5D1", 0.29, 0.78)
    shield = material("Shield", "ADAFAF", 0.42, 0.65)
    gold = material("Contact plating", "E8B659", 0.32, 0.72)
    black = material("Dielectric", "101113", 0.54)
    white = material("Silkscreen", "EAEDE5", 0.55)
    pale = material("Ceramic", "DEDBBD", 0.54)
    ink = material("Laser mark", "585858", 0.69)
    objects = []

    def add(obj, mat, bevel=0):
        for old in list(obj.users_collection):
            old.objects.unlink(obj)
        collection.objects.link(obj)
        obj.parent = root
        obj.data.materials.clear()
        obj.data.materials.append(mat)
        if bevel:
            mod = obj.modifiers.new("Contact edge", "BEVEL")
            mod.width = bevel
            mod.segments = 3
            mod.harden_normals = True
        if obj.type == "MESH":
            shade(obj)
        objects.append(obj)
        return obj

    def box(name, mat, x, y, width, depth, z0, z1, radius=0, bevel=0):
        return add(slab(x, y, width, depth, z0, z1, radius, name), mat, bevel)

    def pin(name, mat, x, y, radius, z0, z1):
        return add(round_bore(x, y, [(z0, radius), (z1, radius)], name, 32), mat)

    def label(text, x, y, z0, size, mat, angle=0):
        data = bpy.data.curves.new(text, "FONT")
        data.align_x, data.align_y = "CENTER", "CENTER"
        data.body, data.size = text, size
        obj = bpy.data.objects.new(text, data)
        obj.location = (x, y, z0)
        obj.rotation_euler.z = angle
        add(obj, mat)

    # Gold lands, real through-bores and the dimensioned board perimeter.
    pcb_obj = slab(0, 0, 2 * half_width, 2 * half_length, base, z, pcb.corner, "Board")
    n = max(5, int((2 * half_length - 4.5) / 2.54) + 1)
    for side in (-1, 1):
        if tiny:
            legends = (
                "35 37 36 34 9 8 7 6 RST G TX RX" if side < 0 else "BAT G 5V 3V3 1 2 3 4 5 21 0"
            ).split()
            n = len(legends)
        for i in range(n):
            y = half_length - 3.564 - i * 2.54 if tiny else (i - (n - 1) / 2) * 2.54
            x = side * (half_width - 1.27)
            hole = 0.45 if tiny else 0.38
            if tiny:
                pad = round_bore(x, y, [(z - 0.015, 0.73), (z + 0.03, 0.73)], "Pad", 24)
                label(
                    legends[i],
                    x - side * 1.23,
                    y,
                    z + 0.025,
                    0.86 if len(legends[i]) < 3 else 0.68,
                    white,
                    side * pi / 2,
                )
            else:
                pad = slab(
                    side * (half_width - 1.0), y, 2, 1.57, z - 0.015, z + 0.03, 0.53, "Plated pad"
                )
            for part in (pad, pcb_obj):
                combine(part, round_bore(x, y, [(base - 0.1, hole), (z + 0.2, hole)], steps=18))
            add(pad, gold)
            pin("Via shadow", black, x, y, hole - 0.002, base + 0.02, base + 0.08)
    add(pcb_obj, solder)

    # Hollow USB-C receptacle, front roll, tongue and gold contacts.
    u, h = usb.x, d.usb_z
    end = d.usb_face_y - d.pcb_y
    back = end - usb.depth

    def socket_section(y, inset):
        w0, h0 = usb.width - 2 * inset, usb.height - 2 * inset
        return [(x, y, v) for x, v in rectangle(u, h, w0, h0, h0 / 2 - 0.05, 12)]

    shell = loft(
        "USB-C • receptacle",
        [
            socket_section(end, 0.05),
            socket_section(end - 0.06, 0),
            socket_section(back, 0),
            socket_section(back, 0.27),
            socket_section(end - 0.08, 0.27),
            socket_section(end, 0.20),
        ],
        loop=True,
    )
    add(shell, metal)
    box(
        "Receptacle back",
        black,
        u,
        back + 1.2,
        usb.width - 0.5,
        2.35,
        h - usb.height / 2 + 0.24,
        h + usb.height / 2 - 0.24,
        0.18,
    )
    box(
        "Tongue",
        black,
        u,
        (back + end) / 2 - 0.25,
        6.66,
        usb.depth - 1.05,
        h - 0.33,
        h + 0.33,
        0.2,
        0.05,
    )
    for i in range(12):
        for side in (-1, 1):
            zz = h + side * 0.335
            box(
                "Contact",
                gold,
                u + (i - 5.5) * 0.5,
                end - 2.4,
                0.27,
                3.15,
                zz - 0.018,
                zz + 0.018,
                0.065,
            )
        box("Solder tail", metal, u + (i - 5.5) * 0.49, back - 0.22, 0.27, 0.62, z, z + 0.22, 0.04)
    for side in (-1, 1):
        box(
            "Latch cut",
            black,
            u + side * 1.96,
            end - 3.38,
            1.14,
            0.73,
            h + usb.height / 2,
            h + usb.height / 2 + 0.017,
            0.09,
        )

    for key, letter in (("boot", "B"), ("reset", "R")):
        x, y = getattr(board.buttons, key)
        if tiny:
            box(key + " switch", black, x, y, 3.8, 2.8, z, z + 1.03, 0.16, 0.05)
            box("Switch plate", metal, x, y, 3.7, 2.7, z + 1.03, z + 1.15, 0.10, 0.03)
            pin("Button", black, x, y, 0.76, z + 1.15, z + 1.61)
            for i in (-1, 1):
                for j in (-1, 1):
                    box(
                        "Switch foot",
                        metal,
                        x + i * 2.05,
                        y + j * 0.80,
                        0.5,
                        0.6,
                        z,
                        z + 0.18,
                        0.04,
                    )
            label("RST" if key == "reset" else "BOOT", x + 3.1, y, z + 0.02, 0.70, white, -pi / 2)
            continue
        width, depth = (1.56, 2.6) if xiao else (2.8, 2.45)
        box(key + " switch", black, x, y, width, depth, z, z + 0.48, 0.19, 0.05)
        box("Switch plate", metal, x, y, width - 0.14, depth - 0.22, z + 0.48, z + 0.59, 0.14)
        pin("Plunger", black, x, y, 0.51, z + 0.59, z + 0.77)
        if xiao:
            label(letter, x + (1.68 if x > 0 else -1.68), y + 0.26, z + 0.045, 0.96, white)
            box("LED", metal, x, y - 2.28, 1.36, 0.83, z, z + 0.35, 0.16)
            box("Lens", pale, x, y - 2.28, 0.76, 0.6, z + 0.35, z + 0.45, 0.11)

    if tiny:
        # D-P1 top-side arrangement. Only the board and the connector define fit.
        # The chip packages, pads and silkscreen here are illustrative.
        box("ESP32-S3FN8", black, 0.89, -6.99, 7, 7, z + 0.09, z + 0.985, 0.18, 0.07)
        label("ESP32-S3", 1.45, -6.99, z + 0.99, 0.92, shield, pi / 2)
        pin("Pin 1", ink, -1.91, -9.79, 0.30, z + 0.984, z + 0.993)
        for i in range(14):
            for side in (-1, 1):
                p = (i - 6.5) * 0.43
                box(
                    "QFN land", metal, 0.89 + p, -6.99 + side * 3.48, 0.21, 0.35, z, z + 0.18, 0.035
                )
                box(
                    "QFN land", metal, 0.89 + side * 3.48, -6.99 + p, 0.35, 0.21, z, z + 0.18, 0.035
                )
        box("Quad PSRAM", black, 3.12, 0.59, 4.95, 3.9, z + 0.11, z + 1.405, 0.19, 0.10)
        for i in range(4):
            for side in (-1, 1):
                box(
                    "PSRAM terminal",
                    metal,
                    3.12 + (i - 1.5) * 1.27,
                    0.59 + side * 2.49,
                    0.45,
                    1.33,
                    z,
                    z + 0.44,
                    0.09,
                    0.07,
                )
        box("Crystal", gold, -4.58, -8.3, 2, 2.56, z, z + 0.60, 0.3, 0.08)
        box("Fuel gauge", black, 4.44, 5.87, 2.45, 2.50, z, z + 0.935, 0.12, 0.05)
        box("Regulator", black, -0.99, 6.36, 2.0, 2.0, z, z + 0.88, 0.1, 0.04)
        box("NeoPixel", pale, -0.29, 1.23, 1.05, 1.05, z, z + 0.68, 0.08)
        box("RF switch", black, -1.72, -14.82, 1.1, 0.70, z, z + 0.47, 0.04)
        # Empty optional socket on the PCB, with no external antenna fitted.
        box("Unused U.FL", pale, -5.60, -15.62, 2.67, 2.62, z, z + 0.51, 0.15)
        pin("U.FL shield", metal, -5.6, -15.62, 1.04, z + 0.50, z + 1.33)
        pin("U.FL core", pale, -5.6, -15.62, 0.80, z + 1.33, z + 1.34)
        pin("U.FL center", gold, -5.6, -15.62, 0.16, z + 1.34, z + 1.35)
        vertical = [
            (-3.84, -11.83),
            (-4.73, -11.83),
            (5.23, -8.06),
            (5.23, -3.92),
            (-1.72, -11.82),
            (1.89, -16.44),
            (0.57, -12.50),
            (-0.33, -12.50),
            (2.21, 9.96),
            (4.95, 9.96),
            (-4.96, 6.09),
            (-4.96, 7.73),
            (1.79, 7.46),
            (0.85, 5.66),
            (0.85, 7.40),
            (-3.93, 9.47),
            (-1.71, 9.94),
            (-0.41, 9.94),
            (0.90, 9.94),
            (2.67, 5.66),
        ]
        vertical.extend((side * x, 16.79) for x in (5.84, 6.91, 7.98) for side in (-1, 1))
        horizontal = [
            (-3.96, 1.19),
            (-2.35, 1.20),
            (-3.46, 5.48),
            (-3.46, 6.7),
            (-3.46, 7.58),
            (-4.57, -3.14),
            (-4.57, -4),
            (-4.57, -5.30),
            (-4.58, -6.44),
            (-4.57, -10.15),
            (0.62, -16.89),
            (3.16, -16.89),
            (0.14, -14.62),
            (3.02, 7.81),
            (4.7, 7.81),
        ]
        for direction, positions in enumerate((vertical, horizontal)):
            for i, (x, y) in enumerate(positions):
                w, size_y = (1.0, 0.5) if direction else (0.5, 1.0)
                box("Terminal pair", metal, x, y, w, size_y, z, z + 0.38, 0.05, 0.025)
                box(
                    "Passive",
                    black if i % 3 else pale,
                    x,
                    y,
                    min(w, 0.57),
                    min(size_y, 0.57),
                    z + 0.36,
                    z + 0.44,
                    0.04,
                )
    elif xiao:
        width, depth, height = board.keepout.shield_mm
        cap = z + height
        box(
            "RF shield",
            shield,
            *board.keepout.shield_center,
            width,
            depth,
            z + 0.01,
            cap,
            0.28,
            0.12,
        )
        label("seeed studio", 0, 1.94, cap + 0.015, 1.56, ink)
        label("XIAO  ESP32-S3", 0, 0.26, cap + 0.015, 0.87, ink)
        for i in range(8):
            y = -4.6
            for j in range(6):
                if (i * i + j * 7 + i * j) % 5 in (1, 3):
                    box("Etch", ink, -4.95 + i * 0.31, y + j * 0.31, 0.24, 0.24, cap, cap + 0.015)
        # Standard XIAO has bare pads where Sense mounts the expansion socket.
        for i in range(15):
            for side in (-1, 1):
                box(
                    "Expansion pad",
                    metal,
                    2.1 + (i - 7) * 0.42,
                    -8.81 + side * 0.95,
                    0.19,
                    0.58,
                    z,
                    z + 0.05,
                )
    elif model.preset == "feather-esp32s3":
        box("ESP32-S3 module", shield, 0, -12.5, 15.4, 14.3, z, z + 2.5, 0.24, 0.09)
    elif model.preset == "qt-py-esp32s3":
        box("STEMMA QT", pale, 2.184, -7.37, 6, 4.95, z, z + 2.96, 0.15)
    else:
        box("ESP32-S3", black, 0, -0.65, 7.0, 7.0, z, z + 1.0, 0.12, 0.07)

    x, y = rf.center
    if rf.type == "external":
        box("Antenna socket", white, x, y, 2.8, 2.9, z, z + 0.45, 0.22)
        for r, h0, h1, mat in [
            (1.06, 0.45, 1.19, metal),
            (0.88, 1.19, 1.21, gold),
            (0.66, 1.21, 1.22, pale),
            (0.21, 1.22, 1.27, gold),
        ]:
            pin("U.FL", mat, x, y, r, z + h0, z + h1)
        pin("U.FL plug", gold, x, y, 1.30, z + 1.05, z + 2.35)
        pin("U.FL crown", metal, x, y, 1.12, z + 2.35, z + 2.40)
        box("U.FL barrel", gold, x - 1.60, y, 1.95, 1.47, z + 1.33, z + 2.60, 0.21, 0.1)
        bay = model.antenna_bay
        ax, ay = bay.center
        ay -= d.pcb_y
        long, short = rf.fpc_mm
        top = bay.floor_z + 0.30
        film = material("Antenna coverlay", "252829", 0.47)
        box("Seeed A-02 • adhesive down", film, ax, ay, long, short, bay.floor_z, top, 0.48, 0.04)
        label("seeed studio", ax + 7, ay + 4.2, top + 0.012, 1.68, white)
        label("2.4G   A-02", ax + 15.0, ay - 6.9, top + 0.012, 0.94, white)
        px, py, _ = bay.feed
        py -= d.pcb_y
        box("A-02 feed lands", gold, px + 1.00, py, 4.50, 1.93, top, top + 0.15, 0.18)
        box("A-02 solder", metal, px + 0.35, py, 1.90, 1.54, top + 0.14, top + 1.23, 0.21, 0.14)
        box(
            "Feed strain relief",
            black,
            px + 2.3,
            py - 0.28,
            2.35,
            1.55,
            top + 0.12,
            top + 1.49,
            0.23,
            0.09,
        )
        jacket = material("Coax jacket", "191B1D", 0.32)
        add(coax(model, rf.cable), jacket)
    elif tiny:
        w, size_y = rf.chip_mm
        box("Onboard 3D antenna", pale, x, y, w, size_y, z, z + 0.77, 0.075, 0.04)
        for side in (-1, 1):
            box(
                "Chip termination",
                metal,
                x + side * (w / 2 - 0.235),
                y,
                0.47,
                size_y,
                z,
                z + 0.80,
                0.03,
            )
        box(
            "Orientation dot",
            material("Antenna mark", "B34232"),
            x - 0.56,
            y - 0.13,
            0.66,
            0.42,
            z + 0.77,
            z + 0.78,
            0.025,
        )
    else:
        box("RF area", pale, x, y, rf.width * 0.7, rf.length * 0.5, z, z + 1.25, 0.07)
    return root, objects


def coax(model, length):
    """Round jacket swept along the exact checked 3D centerline."""
    rf = model.board.antenna
    points = [
        Vector((x, y - model.dimensions.pcb_y, z))
        for x, y, z in route(rf, model.antenna_bay, length)
    ]
    radius = rf.diameter / 2
    rings = []
    for i, p in enumerate(points):
        t = (points[min(i + 1, len(points) - 1)] - points[max(0, i - 1)]).normalized()
        a = t.cross(Vector((0, 0, 1))).normalized()
        b = t.cross(a)
        rings.append(
            [tuple(p + radius * (cos(j * pi / 10) * a + sin(j * pi / 10) * b)) for j in range(20)]
        )
    return loft(f"A-02 • {length:g} mm coax", rings)
