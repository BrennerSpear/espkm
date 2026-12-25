"""Cycles product photographs of the same solids exported by generate_case.py."""

from math import radians
from pathlib import Path

import bpy
from mathutils import Vector

from design import load
from parts.mesh import solid
from parts.reference import board, coax
from verify_meshes import read_stl


def material(name, rgb, roughness=0.55, metallic=0, finish=False):
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    color = [((int(rgb[i : i + 2], 16) / 255 + 0.055) / 1.055) ** 2.4 for i in (0, 2, 4)] + [1]
    mat.diffuse_color = color
    tree = mat.node_tree
    bsdf = tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = color
    bsdf.inputs["Roughness"].default_value = roughness
    bsdf.inputs["Metallic"].default_value = metallic
    if finish:
        # Subtle matte grain, specified in the same millimetre coordinates as the mesh.
        coord = tree.nodes.new("ShaderNodeTexCoord")
        noise = tree.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 15
        noise.inputs["Detail"].default_value = 2
        bump = tree.nodes.new("ShaderNodeBump")
        bump.inputs["Distance"].default_value = 0.012
        bump.inputs["Strength"].default_value = 0.20
        edge = tree.nodes.new("ShaderNodeBevel")
        edge.inputs["Radius"].default_value = 0.035
        edge.samples = 4
        tree.links.new(coord.outputs["Object"], noise.inputs["Vector"])
        tree.links.new(noise.outputs["Fac"], bump.inputs["Height"])
        tree.links.new(edge.outputs["Normal"], bump.inputs["Normal"])
        tree.links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    return mat


def shade(obj):
    for face in obj.data.polygons:
        face.use_smooth = True
    obj.data.set_sharp_from_angle(angle=radians(22))


def pi_reference(materials):
    """Place the original print files back at their assembled heights, at exactly 1:1."""
    folder = Path(__file__).resolve().parents[1] / "case"
    objs = []
    for i, (name, sign, z) in enumerate(
        [
            ("01-base-tray-phosphor", 1, 0),
            ("02-outer-shell-obsidian", -1, 17),
            ("03-medallion-phosphor", 1, 14.4),
        ]
    ):
        verts, faces = read_stl(folder / (name + ".stl"))
        obj = solid("Pi Zero • " + name, [(x, sign * y, z + sign * h) for x, y, h in verts], faces)
        obj.data.materials.append(materials["Obsidian" if i == 1 else "Phosphor"])
        objs.append(obj)
    return objs


def frame(objects, view):
    """Fit to projected vertices instead of a hand-tuned camera crop."""
    bpy.context.view_layer.update()
    q = (-Vector(view)).to_track_quat("-Z", "Y")
    world_to_view = q.inverted().to_matrix()
    pts = []
    for obj in objects:
        if obj.type == "MESH":
            transform = world_to_view.to_4x4() @ obj.matrix_world
            pts.extend(transform @ p.co for p in obj.data.vertices)
    bounds = [(min(axis), max(axis)) for axis in zip(*pts)]
    center = q @ Vector([(a + b) / 2 for a, b in bounds])
    return q, center, bounds


def photograph(model, objects, out, draft):
    s = bpy.context.scene
    s.render.engine = "CYCLES"
    s.cycles.device = "GPU"
    s.cycles.samples = 12 if draft else 96
    s.cycles.use_denoising = True
    s.cycles.max_bounces = 7
    s.cycles.adaptive_threshold = 0.012 if draft else 0.004
    s.view_settings.view_transform = "AgX"
    s.view_settings.look = "AgX - Medium High Contrast"
    s.view_settings.exposure = -0.7
    s.render.image_settings.file_format = "PNG"
    s.render.image_settings.color_mode = "RGB"
    s.render.resolution_percentage = 50 if draft else 100
    s.render.film_transparent = False
    s.world = bpy.data.worlds.new("Studio daylight")
    s.world.color = (0.32, 0.32, 0.31)

    materials = {
        key: material(key, color, 0.54 if key == "Obsidian" else 0.6, finish=True)
        for key, color in load("parts.json")["materials"].items()
    }
    printed = bpy.data.collections.new("Printable • assembled in mm")
    s.collection.children.link(printed)
    for obj, part in zip(objects, model.parts):
        # Evaluated Boolean meshes can retain a default empty material in slot zero.
        obj.data.materials.clear()
        obj.data.materials.append(materials[part.material])
        assert obj.active_material is not None
        shade(obj)
        for old in list(obj.users_collection):
            old.objects.unlink(obj)
        printed.objects.link(obj)
    pcb, board_meshes = board(model, material, shade)

    studio = bpy.data.collections.new("Studio")
    s.collection.children.link(studio)
    floor = solid(
        "Seamless warm grey",
        [
            (-2000, -2000, -0.005),
            (2000, -2000, -0.005),
            (2000, 2000, -0.005),
            (-2000, 2000, -0.005),
        ],
        [(0, 1, 2, 3)],
    )
    floor.data.materials.append(material("Paper", "A79F94", 0.86))
    camera = bpy.data.objects.new("Orthographic lens", bpy.data.cameras.new("Product lens"))
    camera.data.type = "ORTHO"
    camera.data.clip_start, camera.data.clip_end = 0.1, 5000
    studio.objects.link(camera)
    s.camera = camera

    def area(name, pos, w, h, power, tint):
        data = bpy.data.lights.new(name, "AREA")
        data.shape = "RECTANGLE"
        data.size, data.size_y = w, h
        data.color = tint
        data.energy = power
        obj = bpy.data.objects.new(name, data)
        obj.location = pos
        obj.rotation_euler = (-Vector(pos)).to_track_quat("-Z", "Y").to_euler()
        studio.objects.link(obj)
        return obj

    area("Soft key", (-72, -64, 105), 95, 108, 390000, (1.0, 0.948, 0.89))
    area("Edge strip", (32, 58, 77), 28, 90, 198000, (0.89, 0.94, 1.0))
    area("Bounce", (82, -56, 24), 115, 76, 102000, (0.94, 0.96, 1.0))
    fill = area("USB card", (-15, 82, 26), 85, 43, 95000, (1.0, 0.97, 0.93))
    fill.hide_render = True
    folder = out / "renders"
    folder.mkdir(exist_ok=True)

    def shoot(name, group, view, resolution, fraction, save=False):
        q, center, bounds = frame(group, view)
        width, height = resolution
        dx, dy = (hi - lo for lo, hi in bounds[:2])
        camera.data.ortho_scale = max(dx / width, dy / height) * max(width, height) / fraction
        camera.location = center + Vector(view).normalized() * 500
        camera.rotation_euler = q.to_euler()
        s.render.resolution_x, s.render.resolution_y = resolution
        s.render.filepath = str(folder / (name + ".png"))
        if save:
            # Keep the saved scene assembled, with a portable output path.
            s.render.filepath = "//renders/hero.png"
            bpy.ops.wm.save_as_mainfile(filepath=str(out / "espkm-esp32.blend"), compress=True)
            s.render.filepath = str(folder / (name + ".png"))
        print("Photograph:", name, "framing", dx, dy, flush=True)
        bpy.ops.render.render(write_still=True)

    tray, shell, coin = objects
    group = objects + board_meshes
    shoot("hero", group, (1.18, -0.38, 1.01), (1800, 1440), 0.80, save=True)
    fill.hide_render = False
    shoot("usb-port-detail", group, (-0.18, 1, 0.21), (1920, 1100), 0.91)
    fill.hide_render = True
    old = pi_reference(materials)
    for obj in old:
        obj.location.x = -model.dimensions.apothem - 5
    for obj in [*objects, pcb]:
        obj.location.x = 49
    shoot("size-comparison", old + group, (0, -0.45, 1), (2100, 1420), 0.865)
    for obj in old:
        obj.hide_render = True
    for obj in [*objects, pcb]:
        obj.location.x = 0
    if model.antenna_bay:
        # Show the installation in both published lead configurations.
        shell.hide_render = coin.hide_render = True
        default = next(obj for obj in board_meshes if obj.name.endswith("mm coax"))
        rf = model.board.antenna
        before = s.cycles.samples
        s.cycles.samples = min(before, 48)
        for length in dict.fromkeys([rf.cable, *rf.cable_variants]):
            wire = default
            if length != rf.cable:
                wire = coax(model, length)
                wire.parent = pcb
                wire.data.materials.append(default.active_material)
                shade(wire)
                default.hide_render = True
            shoot(
                f"{length:g}mm",
                [tray, *board_meshes],
                (0, -0.015, 1),
                (1350, 1350),
                0.875,
            )
            if wire is not default:
                bpy.data.objects.remove(wire, do_unlink=True)
                default.hide_render = False
        shell.hide_render = coin.hide_render = False
        s.cycles.samples = before

    # Separate the layers in screen space while keeping their common assembly axis.
    view = (0.36, -1, 0.58)
    q, _, bounds = frame([tray], view)
    vertical = (q @ Vector((0, 1, 0))).z
    above = bounds[1][1]
    for root, layer in ((pcb, board_meshes), (shell, [shell]), (coin, [coin])):
        _, _, bb = frame(layer, view)
        root.location.z += (above + model.dimensions.apothem * 0.13 - bb[1][0]) / vertical
        above += bb[1][1] - bb[1][0] + model.dimensions.apothem * 0.13
    shoot("exploded", group, view, (1440, 2100), 0.86)
