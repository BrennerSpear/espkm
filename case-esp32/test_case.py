"""Fast checks for the checked-in print set and parametric layout. No Blender required."""

import hashlib
import math
from pathlib import Path
import struct
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import design
from routing import bend_radius, route
from verify_meshes import bridge_spans, read_stl


ROOT = Path(__file__).resolve().parent


class CaseTests(unittest.TestCase):
    def test_nominal_presets_resolve(self):
        expected = {
            "tinys3d": [36.3, 17.8, 4.3],
            "xiao-esp32s3": [21, 17.8, 5],
            "esp32-s3-supermini": [22.5, 18],
            "qt-py-esp32s3": [21.8, 17.9],
            "feather-esp32s3": [50.8, 22.9],
        }
        for name, nominal in expected.items():
            with self.subTest(name=name):
                spec = design.resolve(name)
                self.assertEqual(spec["board"]["nominal_mm"], nominal)
                self.assertEqual(set(spec["button_access"]), {"boot", "reset"})
                self.assertGreater(spec["dimensions"]["recess"], 0)

    def test_board_overrides_are_isolated(self):
        original = design.load
        standard = design.resolve("xiao-esp32s3")
        qt = design.resolve("qt-py-esp32s3")
        spec = original("board_spec.json")
        spec["board_overrides"] = {"pcb": {"thickness": 1.3, "length": 21.1}}
        with patch.object(
            design, "load", side_effect=lambda p: spec if p == "board_spec.json" else original(p)
        ):
            measured = design.resolve()
            self.assertLess(measured["dimensions"]["pcb_y"], standard["dimensions"]["pcb_y"])
            self.assertGreater(measured["dimensions"]["usb_z"], standard["dimensions"]["usb_z"])
            self.assertEqual(qt, design.resolve("qt-py-esp32s3"))
            spec["board_overrides"] = {"pcb": {"thicknes": 1.6}}
            with self.assertRaisesRegex(ValueError, "Unknown board setting"):
                design.resolve()
            spec["board_overrides"] = {}
            spec["case"]["plug"]["width"] = 12
            with self.assertRaisesRegex(ValueError, "plug"):
                design.resolve()

    def test_preview_matches_drawing(self):
        report = design.load("geometry.json")
        drawing = design.load("parts.json")
        reference = drawing["reference"]
        self.assertEqual(report["preset"], reference["preset"])
        source = design.resolve(reference["preset"])
        for key in ("board", "case", "dimensions", "button_access", "bridge_radii", "antenna_bay"):
            self.assertEqual(report[key], source[key])
        dims = report["dimensions"]
        self.assertEqual(dims["apothem"] * 2, reference["across_flats"])
        self.assertEqual(dims["height"], reference["height"])
        self.assertEqual(dims["usb_z"], reference["port_center_z"])
        self.assertEqual(report["board"]["sku"], "113991114")
        self.assertEqual(dims["pcb_y"], reference["pcb_center_y"])
        self.assertEqual(dims["pcb_bottom"], reference["pcb_bottom"])
        self.assertEqual(dims["pcb_top"], reference["pcb_top"])
        self.assertEqual(report["antenna_bay"]["bed_mm"], reference["fpc_bay_mm"])
        self.assertEqual(report["antenna_bay"]["floor_z"], reference["rf_skin"])
        self.assertEqual(report["board"]["probe_diameter"], 0)
        for item, expected in zip(report["parts"], drawing["parts"], strict=True):
            self.assertEqual(item["size_mm"], expected["reference_bbox"])

    def test_xiao_hardware_contract(self):
        spec = design.load("board_spec.json")
        self.assertEqual(spec["schema_version"], 1)
        self.assertEqual(spec["preset"], "xiao-esp32s3")
        self.assertEqual(spec["identity"]["sku"], "113991114")
        self.assertEqual(spec["identity"]["model"], "XIAO ESP32S3")
        self.assertEqual(spec["identity"]["vendor"], "Seeed Studio")
        self.assertEqual(spec["identity"]["module"], "ESP32-S3R8")
        self.assertIn(spec["lock"]["status"], ("selected", "measured"))
        fw = spec["firmware"]
        self.assertEqual((fw["flash_mb"], fw["psram_mb"], fw["psram_mode"]), (8, 8, "octal"))
        self.assertEqual(fw["rp_host"], "espkm-esp32.tail035de9.ts.net")
        self.assertEqual(fw["led"], {"type": "gpio", "gpio": 21, "active_low": True})
        self.assertTrue(fw["uart0_exposed"])
        board = design.resolve()["board"]
        rf = board["antenna"]
        self.assertEqual((rf["type"], rf["mount"]), ("external", "internal-tray"))
        self.assertNotIn("select_gpio", rf)
        self.assertNotIn("onboard_level", rf)
        usb = board["usb"]
        self.assertEqual(
            (usb["connector"], usb["role"], usb["second_port"]), ("usb-c", "native-otg", "none")
        )
        self.assertEqual((usb["width"], usb["height"], usb["overhang"]), (8.98, 3.21, 1.80))

    def test_only_usb_open(self):
        fit = design.load("verification.json")["fit"]
        self.assertEqual(fit["probe_diameter_mm"], 0)
        self.assertEqual(fit["button_access"], {"boot": "open-case", "reset": "open-case"})
        self.assertGreaterEqual(min(fit["switch_headroom_mm"].values()), 1.0)
        self.assertEqual(fit["side_openings"], ["USB-C"])
        self.assertEqual((fit["vent_slots"], fit["open_underside_channels"]), (0, 0))
        self.assertEqual(fit["inlay_backing_mm"], 0.8)
        self.assertEqual(fit["rf_wall_mm"], 0.8)
        self.assertEqual(fit["rf"], "0.8 mm tray skin")
        self.assertTrue(fit["inlay_flush"])
        self.assertFalse((ROOT / "renders/antenna-routing.png").exists())

    def test_flat_bed_and_shield_clearance(self):
        model = design.namespace(design.resolve())
        rf, bay, d = model.board.antenna, model.antenna_bay, model.dimensions
        check = design.load("verification.json")["fit"]["antenna_bay"]
        vendor = design.load("step_fit.json")
        self.assertEqual(rf.fpc_mm, [37.4, 17.5])
        self.assertEqual(rf.fpc_height, 1.8)
        for axis, span in enumerate(rf.fpc_mm):
            self.assertAlmostEqual((bay.bed_mm[axis] - span - rf.fpc_tolerance) / 2, 0.22)
        self.assertEqual(check["bed_mm"], bay.bed_mm)
        self.assertEqual(check["rf_skin_mm"], 0.8)
        self.assertGreaterEqual(check["ufl_headroom_mm"], 3.0)
        self.assertAlmostEqual(d.pcb_bottom - bay.fpc_top_z, check["pcb_vertical_gap_mm"])
        self.assertGreaterEqual(vendor["fpc_board_distance_mm"], 0.2)
        self.assertGreater(vendor["fpc_shield_plan_gap_mm"], 0)
        self.assertAlmostEqual(
            check["shield_gap_with_max_fpc_mm"], vendor["fpc_shield_plan_gap_mm"], places=3
        )
        self.assertEqual(vendor["fpc_envelope_mm"], [37.6, 17.7, 1.8])
        self.assertEqual(check["pcb_tail_overlap_mm"], bay.pcb_tail_overlap)
        self.assertEqual(vendor["lid"]["snap_count"], 3)
        self.assertEqual(vendor["lid"]["seated_overlap_mm3"], 0)
        self.assertEqual(
            vendor["lid"]["required_deflection_mm"], model.case.internal_fpc.snap.engagement
        )

    def test_internal_coax_routes(self):
        model = design.namespace(design.resolve())
        rf, bay = model.board.antenna, model.antenna_bay
        checks = design.load("verification.json")["fit"]["antenna_bay"]["coax"]
        ref = design.load("parts.json")["reference"]
        self.assertEqual([check["length_mm"] for check in checks], ref["coax_lengths_mm"])
        self.assertEqual(rf.cable, 80)
        self.assertEqual(rf.bend_clearance, ref["bend_radius_min"])
        for check in checks:
            wire = route(rf, bay, check["length_mm"])
            self.assertLess(math.dist(wire[0], bay.feed), 1e-6)
            self.assertLess(math.dist(wire[-1], bay.ufl), 1e-6)
            length = sum(math.dist(a, b) for a, b in zip(wire, wire[1:]))
            radius = min(bend_radius(*abc) for abc in zip(wire, wire[1:], wire[2:]))
            self.assertAlmostEqual(check["length_mm"], length, places=4)
            self.assertAlmostEqual(check["min_bend_radius_mm"], radius, places=4)
            self.assertGreaterEqual(check["min_inside_bend_radius_mm"], 5)
            for key in (
                "min_case_clearance_mm",
                "min_pcb_clearance_mm",
                "min_lid_removal_clearance_mm",
            ):
                self.assertGreater(check[key], 0.2)
            in_guide = [
                p for p in wire if abs(p[0] - bay.guide_x) < 1.15 and abs(p[1] - bay.loop_y) < 0.02
            ]
            self.assertGreater(len(in_guide), 5)
            self.assertTrue(all(p[2] < bay.ufl[2] - 0.6 for p in in_guide))
        for length in (63, 67, 79.9, 80.1):
            wire = route(rf, bay, length)
            inside = (
                min(bend_radius(*abc) for abc in zip(wire, wire[1:], wire[2:]))
                - (rf.diameter + rf.diameter_tolerance) / 2
            )
            self.assertGreaterEqual(inside, 5)
        with self.assertRaisesRegex(ValueError, "Cannot route"):
            route(rf, bay, 150)

    def test_oversized_antenna_and_tight_bend_rejected(self):
        original = design.load
        template = original("board_spec.json")
        with patch.object(
            design,
            "load",
            side_effect=lambda p: template if p == "board_spec.json" else original(p),
        ):
            for field, value in (("fpc_height", 2.2), ("bend_clearance", 4.9)):
                template["board_overrides"] = {"antenna": {field: value}}
                with self.assertRaisesRegex(ValueError, "A-02"):
                    design.resolve()
            template["board_overrides"] = {"antenna": {"cable": 65}}
            self.assertEqual(design.resolve()["board"]["antenna"]["cable"], 65)

    def test_recessed_bridge_limit(self):
        solved = design.resolve()
        radii = solved["bridge_radii"]
        self.assertGreater(len(radii), 0)
        self.assertLess(max(2 * radii[-1], radii[0]), 10)
        for larger, smaller in zip(radii, radii[1:]):
            self.assertAlmostEqual(
                smaller - larger * math.cos(math.pi / 6),
                solved["case"]["seat_back"]["overlap"],
                places=5,
            )
        points, faces = read_stl(ROOT / "02-outer-shell-obsidian.stl")
        spans = bridge_spans(points, faces)
        self.assertAlmostEqual(max(spans), 2 * radii[-1], places=4)
        self.assertLess(max(spans), 10)

    def test_sloped_faces_advance_less_than_one_nozzle_per_layer(self):
        layer = design.resolve()["case"]["layer"]
        for part in design.load("verification.json")["meshes"]:
            points, faces = read_stl(ROOT / part["file"])
            for i, j, k in faces:
                a, b, c = points[i], points[j], points[k]
                ux, uy, uz = (b[n] - a[n] for n in range(3))
                vx, vy, vz = (c[n] - a[n] for n in range(3))
                nz = ux * vy - uy * vx
                if nz >= 0 or max(abs(uz), abs(vz)) <= 1e-5:
                    continue  # Upward faces, bed contact and flat bridges.
                horizontal = math.hypot(uy * vz - uz * vy, uz * vx - ux * vz)
                self.assertLess(layer * -nz / horizontal, 0.4, part["file"])

    def test_lid_lifts_over_seated_plug(self):
        evidence = design.load("step_fit.json")
        reference = evidence["usb_plug"]
        plug = design.resolve()["case"]["plug"]
        self.assertEqual(reference["insert"]["envelope_mm"], [8.25, 2.4, 6.65])
        self.assertEqual(reference["overmold"]["envelope_mm"], [plug["width"], plug["height"], 35])
        gap = min(
            min(part["tray_gap_mm"], part["lid_lift_gap_mm"])
            for cfg in (reference, evidence["step_usb_plug"])
            for part in cfg.values()
        )
        self.assertGreaterEqual(gap, plug["gap"])
        readme = (ROOT / "README.md").read_text()
        self.assertIn(f"at least {gap:.2f} mm of clearance", readme)
        sweep = evidence["usb_play_sweep"]
        self.assertEqual(sweep["guide_clearance_mm"], design.resolve()["case"]["clearance"])
        edge_gap = min(
            min(part["tray_gap_mm"], part["lid_lift_gap_mm"])
            for source in ("datasheet", "step")
            for part in sweep[source].values()
        )
        self.assertGreater(edge_gap, 0)
        self.assertIn(f"gap can shrink to {edge_gap:.2f} mm", readme)

    def test_documented_print_dimensions(self):
        text = (ROOT / "README.md").read_text()
        report = design.load("verification.json")
        assembled = report["fit"]["assembled_mm"]
        for extent in [assembled, *(item["size_mm"] for item in report["meshes"])]:
            self.assertIn(" × ".join(f"{value:.2f}" for value in extent), text)
        reference = design.load("parts.json")["reference"]
        saving = 1 - assembled[0] * assembled[1] / reference["pi_across_flats"] ** 2
        self.assertIn(f"{saving:.1%}", text)
        points, _ = read_stl(ROOT / "02-outer-shell-obsidian.stl")
        span = 2 * max(math.hypot(x, y) for x, y, _ in points)
        self.assertIn(f"{span:.2f} mm across", text)
        fit = report["fit"]
        self.assertIn(f"{fit['plug_depth_from_nominal_flat_mm']:.2f} mm recess", text)
        self.assertIn(f"{fit['pcb_side_end_and_keeper_gap_mm']:.2f} mm clearance", text)
        self.assertIn(f"{fit['rf_wall_mm']:.1f} mm floor", text)
        case = design.load("geometry.json")["case"]
        self.assertIn(f"{case['rib_preload']:.2f} mm interference", text)
        self.assertIn(f"{case['layer']:.1f} mm layers", text)
        gap = case["plug"]["gap"]
        w, h = (v - 2 * gap for v in fit["plug_sweep_mm_including_gap"])
        self.assertIn(f"{w:g} × {h:g} mm overmold with {gap:g} mm per side", text)

    def test_stls_match_verified_archive(self):
        report = design.load("verification.json")
        vendor = design.load("step_fit.json")
        self.assertEqual((vendor["solids_checked"], vendor["colliding_solids"]), (37, 0))
        self.assertEqual(vendor["step"], design.resolve()["board"]["step"])
        self.assertEqual(report["preset"], "xiao-esp32s3")
        self.assertEqual(report["fit"]["plug_sweep_mm_including_gap"], [13.0, 7.5])
        self.assertGreaterEqual(report["fit"]["clear_aperture_center_height_mm"], 7.5)
        expected = {mesh["file"] for mesh in report["meshes"]}
        self.assertEqual(len(expected), 3)
        with ZipFile(ROOT / ("espkm-" + report["preset"] + "-stl.zip")) as archive:
            self.assertEqual(set(archive.namelist()), expected)
            for mesh in report["meshes"]:
                path = ROOT / mesh["file"]
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), mesh["sha256"])
                self.assertEqual(vendor["stl_sha256"][path.name], mesh["sha256"])
                self.assertEqual(path.read_bytes(), archive.read(path.name))
                points, faces = read_stl(path)
                self.assertEqual(len(faces), mesh["triangles"])
                self.assertEqual(min(p[2] for p in points), 0)
                self.assertEqual(
                    [round(max(axis) - min(axis), 5) for axis in zip(*points)], mesh["size_mm"]
                )
                self.assertAlmostEqual(
                    max(bridge_spans(points, faces), default=0),
                    mesh["max_flat_bridge_mm"],
                    places=4,
                )
                self.assertEqual(mesh["bodies"], 1)
                self.assertEqual(mesh["genus"], 0)
                for key in (
                    "non_manifold_edges",
                    "non_manifold_vertices",
                    "degenerate_faces",
                    "non_adjacent_intersections",
                ):
                    self.assertEqual(mesh[key], 0)
                self.assertGreater(mesh["volume_mm3"], 0)

    def test_release_renders(self):
        """Keep the half-size proof images out of the printable release."""
        readme = (ROOT / "README.md").read_text()
        shots = {
            "hero": (1800, 1440),
            "usb-port-detail": (1920, 1100),
            "size-comparison": (2100, 1420),
            "exploded": (1440, 2100),
        }
        for length in design.load("parts.json")["reference"]["coax_lengths_mm"]:
            shots[f"{length:g}mm"] = (1350, 1350)
        for name, resolution in shots.items():
            with self.subTest(name=name):
                path = f"renders/{name}.png"
                self.assertIn(path, readme)
                with (ROOT / path).open("rb") as png:
                    self.assertEqual(png.read(8), b"\x89PNG\r\n\x1a\n")
                    self.assertEqual(png.read(8), b"\x00\x00\x00\rIHDR")
                    self.assertEqual(struct.unpack(">II", png.read(8)), resolution)
                    png.seek(-8, 2)
                    self.assertEqual(png.read(4), b"IEND")


if __name__ == "__main__":
    unittest.main()
