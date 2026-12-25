"""Build, verify and optionally photograph the ESPKM enclosure. Run with Python or Blender."""

import argparse
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from design import load, namespace, resolve  # noqa: E402 - Blender runs outside the source folder


def studio(dest, files, script, args):
    """Explicit input allowlist. The Studio helper runs Blender in an isolated directory."""
    repo = HERE.parent
    cmd = ["studio-blender", "-o", str(dest.resolve())]
    for path in files:
        cmd += ["-i", str(path.resolve().relative_to(repo))]
    cmd += ["--", "-P", str(script.relative_to(repo)), "--", *args]
    subprocess.run(cmd, cwd=repo, check=True)


def write_stl(obj, definition, out):
    """Serialize exact triangles. Shell is rotated 180° about X onto its top land."""
    from mathutils import Vector

    flip = definition["print_face"] == "top"
    xyz = [v.co for v in obj.data.vertices]
    level = (max if flip else min)(v.z for v in xyz)
    coords = [Vector((p.x, -p.y, level - p.z) if flip else (p.x, p.y, p.z - level)) for p in xyz]
    definition["print_origin_z"] = round(level, 5)
    definition["size_mm"] = [round(max(axis) - min(axis), 5) for axis in zip(*coords)]
    with (out / (obj.name + ".stl")).open("wb") as file:
        file.write(
            struct.pack("<80sI", ("ESPKM | mm | " + obj.name).encode(), len(obj.data.polygons))
        )
        for face in obj.data.polygons:
            a, b, c = [coords[i] for i in face.vertices]
            normal = (b - a).cross(c - a).normalized()
            file.write(struct.pack("<12fH", *normal, *a, *b, *c, 0))


def package(out, data):
    """Reproducible, print-only archive. Do not include reference electronics."""
    dest = out / f"espkm-{data['preset']}-stl.zip"
    with ZipFile(dest, "w") as archive:
        for part in data["parts"]:
            source = out / (part["name"] + ".stl")
            archive.writestr(ZipInfo(source.name), source.read_bytes(), compress_type=ZIP_DEFLATED)


def build(preset, out, render, draft):
    import bpy
    from parts import tray, shell, medallion
    from verify_meshes import verify

    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.001
    scene.unit_settings.length_unit = "MILLIMETERS"

    data = resolve(preset)
    model = namespace(data)
    out.mkdir(exist_ok=True, parents=True)
    objects = []
    for part, module in zip(data["parts"], (tray, shell, medallion)):
        obj = module.build(model)
        write_stl(obj, part, out)
        objects.append(obj)
        print(preset, obj.name, part["size_mm"], flush=True)
    (out / "geometry.json").write_text(json.dumps(data, indent=2) + "\n")
    verify(out, out)
    package(out, data)
    if render:
        from render import photograph

        photograph(model, objects, out, draft)


def main():
    native = "bpy" not in sys.modules
    args = (
        sys.argv[1:]
        if native
        else (sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else [])
    )
    parser = argparse.ArgumentParser(description=__doc__)
    presets = list(load("board_presets.json"))
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--preset", choices=presets)
    choice.add_argument(
        "--all", action="store_true", help="Build all presets in separate directories"
    )
    parser.add_argument(
        "--out", type=Path, help="New output directory, default case-esp32/build/<preset>"
    )
    parser.add_argument(
        "--render", action="store_true", help="Write the assembled .blend and studio PNGs"
    )
    parser.add_argument(
        "--draft", action="store_true", help="Render quick proofs instead of final PNGs"
    )
    opt = parser.parse_args(args)
    chosen = opt.preset or load("board_spec.json")["preset"]
    out = opt.out or HERE / "build" / ("all" if opt.all else chosen)
    if native:
        files = [
            HERE / name
            for name in (
                "generate_case.py",
                "design.py",
                "routing.py",
                "verify_meshes.py",
                "board_spec.json",
                "board_presets.json",
                "parts.json",
                "dodeca.svg",
                "parts/mesh.py",
                "parts/retention.py",
                "parts/tray.py",
                "parts/shell.py",
                "parts/medallion.py",
            )
        ]
        if opt.render or opt.draft:
            files += [HERE / "render.py", HERE / "parts/reference.py"]
            files += [
                HERE.parent / "case" / (part["name"] + ".stl")
                for part in load("parts.json")["parts"]
            ]
        forward = ["--all"] if opt.all else ["--preset", chosen]
        if opt.render:
            forward.append("--render")
        if opt.draft:
            forward.append("--draft")
        studio(out, files, HERE / "generate_case.py", forward)
        return
    if "STUDIO_BLENDER_OUT" in os.environ:
        out = Path(os.environ["STUDIO_BLENDER_OUT"])
    elif out.exists():
        parser.error("Choose a fresh --out path to protect existing artifacts")
    for preset in presets if opt.all else [chosen]:
        build(preset, out / preset if opt.all else out, opt.render or opt.draft, opt.draft)


if __name__ == "__main__":
    main()
