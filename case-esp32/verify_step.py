# /// script
# requires-python = ">=3.12,<3.13"
# dependencies = ["cadquery==2.8.0", "manifold3d==4.0.0", "numpy==2.5.5", "trimesh==5.2.5"]
# ///
"""Independent check against the vendor STEP, the cable, and the installed FPC."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import cadquery as cq
import manifold3d as manifold
import numpy as np
import trimesh

from verify_meshes import read_stl


HERE = Path(__file__).resolve().parent
SOURCES = {
    "xiao-esp32s3": ("870ad45c7af5d92324cec4c6ae65fbf86e3b049d5a97ab9ffd9039ebd73455dd", 37),
    "tinys3d": ("2fd992c7fd6f1e4a2968fd0cf4ed012e1a562962de4554ae645d926159858131", 177),
}


def solid(points, faces):
    obj = manifold.Manifold(
        manifold.Mesh(np.asarray(points, dtype=np.float32), np.asarray(faces, dtype=np.uint32))
    )
    if obj.status() != manifold.Error.NoError or obj.volume() <= 0:
        raise ValueError("Invalid solid in fit check")
    return obj


def check_plug(data, prints, mouth=None, *, with_play=False):
    """Check full seating and a continuous straight lift with USB still connected."""
    d, plug = data["dimensions"], data["case"]["plug"]
    x, y, z = mouth or (data["board"]["usb"]["x"], d["usb_face_y"], d["usb_z"])
    play = data["case"]["clearance"] if with_play else 0
    tray, shell, coin = prints
    moving = shell + coin
    result = {}
    # USB-C reference insert and 35 mm straight approach from the P4 plug test.
    # A square-cornered overmold starting at the receptacle face is conservative.
    for name, w, h, start, length in [
        ("insert", 8.25, 2.4, y - 6.65, 6.65),
        ("overmold", plug["width"], plug["height"], y, max(35, plug["approach"])),
    ]:
        # Allow the board to translate to either stop in X/Y and up to the keepers.
        # Expand the entire plug path so this covers every intermediate position.
        lower = (x - w / 2 - play, start - play, z - h / 2)
        sx, sy, sz = w + 2 * play, length + 2 * play, h + play
        cable = manifold.Manifold.cube((sx, sy, sz)).translate(lower)
        # In the lid's frame the cable sweeps downwards as the lid comes off.
        # Extend the solid past the bottom of the lid to cover every lift height.
        sweep = manifold.Manifold.cube((sx, sy, sz + d["height"])).translate(
            (lower[0], lower[1], lower[2] - d["height"])
        )
        gaps = []
        for part, envelope in [(tray, cable), (moving, sweep)]:
            overlap = part ^ envelope
            gap = part.min_gap(envelope, d["height"])
            if overlap.status() != manifold.Error.NoError or abs(overlap.volume()) > 1e-5:
                raise ValueError(f"USB {name} interferes with assembly or lid removal")
            if gap <= 0 or (not with_play and gap < plug["gap"] - 1e-5):
                raise ValueError(f"Insufficient clearance for USB {name}: {gap:.5f} mm")
            gaps.append(round(gap, 5))
        result[name] = {
            "envelope_mm": [round(value, 5) for value in (sx, sz, sy)],
            "tray_gap_mm": gaps[0],
            "lid_lift_gap_mm": gaps[1],
        }
    return result


def check_lid(data, prints):
    """Verify seated clearance and localize deflection during vertical removal."""
    tray, shell, _ = prints
    config = data["case"]["internal_fpc"]["snap"]
    wall = data["dimensions"]["inner"]
    peak = set()
    maximum = 0
    for z in np.arange(0, data["dimensions"]["height"], 0.2):
        joint = shell.translate((0, 0, z)) ^ tray
        if joint.status() != manifold.Error.NoError:
            raise ValueError("Unable to check snap engagement")
        for contact in joint.decompose():
            if abs(contact.volume()) < 1e-6:
                continue
            x, y, _, X, Y, _ = contact.bounding_box()
            half = config["width"] / 2 + 0.001
            if abs(x) <= half and abs(X) <= half and Y < -wall + 0.001:
                label, travel = "rear", -y - wall
            elif abs(y) <= half and abs(Y) <= half and min(abs(x), abs(X)) > wall - 0.001:
                label, travel = ("left" if x < 0 else "right"), max(X, -x) - wall
            else:
                raise ValueError(f"Lid fouls the tray outside the clips at {z:.2f} mm")
            if z == 0 or travel > config["engagement"] + 0.001:
                raise ValueError("Snap interference exceeds the specified travel")
            peak.add(label)
            maximum = max(maximum, travel)
    if len(peak) != 3:
        raise ValueError("All three snap arms must engage")
    return {
        "seated_overlap_mm3": 0,
        "lift_increment_mm": 0.2,
        "snap_count": len(peak),
        "required_deflection_mm": round(maximum, 4),
    }


def check(folder, step):
    data = json.loads((folder / "geometry.json").read_text())
    fingerprint, expected = SOURCES.get(data["preset"], (None, 0))
    if sha256(step.read_bytes()).hexdigest() != fingerprint:
        raise ValueError("Use the unmodified board STEP for this preset (see README)")
    xiao = data["preset"] == "xiao-esp32s3"
    hashes = {}
    prints = []
    for part in data["parts"]:
        path = folder / (part["name"] + ".stl")
        hashes[path.name] = sha256(path.read_bytes()).hexdigest()
        points, faces = read_stl(path)
        xyz = np.asarray(points)
        if part["print_face"] == "top":
            xyz[:, 1:] *= -1
        xyz[:, 2] += part["print_origin_z"]
        prints.append(solid(xyz, faces))
    body = manifold.Manifold.batch_boolean(prints, manifold.OpType.Add)
    components = cq.importers.importStep(str(step)).val().Solids()
    if len(components) != expected:
        raise ValueError(f"Unexpected STEP solid count {len(components)}")

    d = data["dimensions"]
    extra, hulls = {}, []
    if xiao:
        pcb = components[36].BoundingBox()
        bay, rf = data["antenna_bay"], data["board"]["antenna"]
        w, h = (n + rf["fpc_tolerance"] for n in rf["fpc_mm"])
        x, y = bay["center"]
        antenna = manifold.Manifold.cube((w, h, rf["fpc_height"])).translate(
            (x - w / 2, y - h / 2, float(np.float32(bay["floor_z"])))
        )
        contact = antenna ^ body
        if contact.status() != manifold.Error.NoError or abs(contact.volume()) > 1e-5:
            raise ValueError("The assembled plastic interferes with the maximum FPC envelope")
        extra["lid"] = check_lid(data, prints)
        extra["fpc_envelope_mm"] = [round(w, 3), round(h, 3), rf["fpc_height"]]

    # Register the bare PCB at the rail height and point USB towards +Y.
    maximum = 0
    for index, component in enumerate(components):
        points, faces = component.tessellate(0.01, 0.05)
        x, y, z = np.asarray([v.toTuple() for v in points]).T
        if xiao:
            xyz = np.column_stack(
                (z - pcb.center.z, x - pcb.center.x + d["pcb_y"], y - pcb.ymin + d["pcb_bottom"])
            )
        else:
            xyz = np.column_stack((y - 8.89, 18.15 - x, z + d["pcb_bottom"]))
        mesh = trimesh.Trimesh(xyz, faces)
        mesh.merge_vertices(digits_vertex=5)
        mesh.update_faces(mesh.nondegenerate_faces())
        mesh.remove_unreferenced_vertices()
        # On Seeed's PCB two touching pad edges have four incident triangles
        # after tessellation. Its enclosing convex hull makes the check stricter.
        if xiao and index == 36 and not mesh.is_volume and component.isValid():
            mesh = mesh.convex_hull
            hulls.append(index)
        if not mesh.is_volume:
            raise ValueError(f"STEP component {index} is not a closed solid")
        part = solid(mesh.vertices, mesh.faces)
        if xiao:
            crossing = antenna ^ part
            if crossing.status() != manifold.Error.NoError or abs(crossing.volume()) > 1e-5:
                raise ValueError(f"FPC interferes with STEP component {index}")
            x0, y0, z0, x1, y1, z1 = part.bounding_box()
            if index == 18:
                # The older STEP mouth sits slightly behind the newer drawing.
                extra["step_usb_face_y_mm"] = round(y1, 5)
                mouth = ((x0 + x1) / 2, y1, d["usb_z"])
                extra["step_usb_plug"] = check_plug(data, prints, mouth)
                extra["usb_play_sweep"] = {
                    "guide_clearance_mm": data["case"]["clearance"],
                    "datasheet": check_plug(data, prints, with_play=True),
                    "step": check_plug(data, prints, mouth, with_play=True),
                }
            if index == 24:
                extra["fpc_shield_plan_gap_mm"] = round(y0 - antenna.bounding_box()[4], 5)
                extra["fpc_shield_distance_mm"] = round(antenna.min_gap(part, 10), 5)
            if index == 36:
                extra["fpc_board_distance_mm"] = round(antenna.min_gap(part, 10), 5)
        common = body ^ part
        if common.status() != manifold.Error.NoError:
            raise ValueError(f"Intersection failed for STEP component {index}")
        overlap = abs(common.volume())
        if overlap > 1e-5:
            raise ValueError(f"STEP component {index} intersects the case by {overlap:.6f} mm³")
        maximum = max(maximum, overlap)
    return {
        "preset": data["preset"],
        "step": data["board"]["step"],
        "step_sha256": fingerprint,
        "conservative_hulls": hulls,
        "stl_sha256": hashes,
        "solids_checked": len(components),
        "tessellation_mm": 0.01,
        "overlap_threshold_mm3": 1e-5,
        "largest_overlap_mm3": round(maximum, 8),
        "colliding_solids": 0,
        "usb_plug": check_plug(data, prints),
        **extra,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("step", type=Path, help="Original vendor STEP file")
    parser.add_argument(
        "--input", type=Path, default=HERE, help="Folder containing the matching build"
    )
    args = parser.parse_args()
    print(json.dumps(check(args.input, args.step), indent=2))
