# PiKM Mini · XIAO ESP32S3

A rounded twelve-sided case for the headerless **Seeed Studio XIAO ESP32S3, SKU 113991114**. USB-C is the only opening. The included antenna and its cable stay on the tray when you lift the lid.

[Download the three STLs](./pikm-xiao-esp32s3-stl.zip) · [Blender scene](./pikm-esp32.blend) · [Exploded render](./renders/exploded.png) · [USB-C render](./renders/usb-port-detail.png) · [Same-scale comparison](./renders/size-comparison.png)

![Studio render of the XIAO enclosure in Obsidian and Phosphor](./renders/hero.png)

**48.00 × 47.92 × 12.00 mm**, 70.3% less rectangular footprint than the [88 × 88 × 17 mm Pi Zero case](../case/). The oblique flats extend slightly to clear the antenna corners. Allow 51.45 mm across the widest pair of rounded corners.

**Digital prototype.** Place it beside the Mac mini on a nonmetallic desk. The film runs under 2.57 mm of the unshielded board edge, with 0.20 mm vertical clearance at maximum antenna thickness. It clears the shield by 1.10 mm in plan at nominal dimensions. This compact layout misses the project’s 5 mm PCB separation and direct-on-Mac antenna height targets. Verify actual fit, clip flex, Wi-Fi and temperature on the first print.

## Print

Use unfilled, nonconductive PETG for the flexible snap arms. Start with a 0.4 mm nozzle, 0.2 mm layers, three walls, four solid layers per face, bridge cooling on and supports off. Keep millimeters, 100% scale and the supplied orientations.

| Part | Size in mm | On the bed |
| --- | --- | --- |
| [01 · Phosphor tray](./01-base-tray-phosphor.stl) | 47.20 × 47.20 × 8.30 | Flat bottom down, clips up |
| [02 · Obsidian shell](./02-outer-shell-obsidian.stl) | 48.00 × 47.92 × 10.60 | Top down on a smooth plate |
| [03 · Phosphor medallion](./03-medallion-phosphor.stl) | 20.40 × 20.40 × 1.20 | Engraving up |

The board guides and mating walls have 0.22 mm clearance per side. Three cantilevers flex 0.50 mm to engage the lid. The medallion uses four small ribs with 0.04 mm interference. One narrow facet of the [Dodeca mark](./dodeca.svg) merges into the engraving at this nozzle size.

## Install the antenna and board

**Dry-fit before peeling the adhesive.** Seeed’s [board datasheet, §7.5.3](https://files.seeedstudio.com/wiki/XIAO/Seeed_Studio_XIAO_ESP32-S3_Series_Datasheet-26.11.3.pdf#page=79) specifies an 80 mm lead. The separate [A-02 drawing](https://files.seeedstudio.com/wiki/XIAO_WiFi/antenna/FPC_Antenna_2.4GHz_1.16dbi_for_XIAO_ESP32S3/res/Datasheet_2.4GHz_FPC_Antenna_1.16dbi_for_XIAO_ESP32S3.pdf) shows 65 ± 2 mm. Check the supplied lead and feed position. Use the matching lid-off render below with USB-C pointing up.

| [80 mm lead](./renders/80mm.png) | [65 mm lead](./renders/65mm.png) |
| --- | --- |
| ![80 mm coax, wider right loop](./renders/80mm.png) | ![65 mm coax, narrower right loop](./renders/65mm.png) |

1. Center the 37.4 × 17.5 mm film in the 38.04 × 18.14 mm recess, adhesive down and feed to the right. The 0.8 mm floor is the RF window.
2. Center the bare 21.0 × 17.8 mm board on the rails against the front stops. Loop the lead clockwise through the open rear guide, then around the left side to [U.FL](https://wiki.seeedstudio.com/xiao_esp32s3_getting_started/#installation-of-antenna). Keep at least 5 mm bend radius. Stop if the cable pulls on the connector or crosses a clip.
3. Test the lid and your USB-C plug with the computer end disconnected. The 0.70 mm recess clears a 12.5 × 7 mm overmold with 0.25 mm per side at the nominal position. Unplug the cable, lift the shell off and set the board aside.
4. Peel the backing, press the film flat, then reseat the board and lead. Press the U.FL plug straight down onto its socket. Lower the lid straight down, snap it shut and press the medallion flush.

For BOOT or RESET, grip the tray at the seam and lift the shell straight up. Both buttons remain accessible with the board seated and USB-C plugged in. The medallion sits in a closed pocket. The opaque lid has no status LED window, so check the LED with the lid off.

## Regenerate and verify

From the repository root, use a fresh output folder per run. Python calls `studio-blender` and writes to `case-esp32/build/<preset>/` by default. Omit `--render` for just the print set and geometry reports.

```sh
python3 case-esp32/generate_case.py --preset xiao-esp32s3 --render
python3 case-esp32/generate_case.py --all --out case-esp32/build/all
python3 case-esp32/verify_meshes.py --input case-esp32
python3 case-esp32/test_case.py
```

Use [board_spec.json](./board_spec.json) for measured `board_overrides` and `case.internal_fpc` for the bay, clips and inlay. [Other presets](./board_presets.json) build independently of the firmware lock. Board coordinates are millimeters from PCB center, +Y toward USB and +X right. The [assembly report](./geometry.json) gives the offset to the tray center.

[Blender’s mesh report](./verification.json) records one closed body per STL, positive volumes, zero non-manifold edges or vertices, zero degenerate faces, zero non-adjacent intersections and a longest flat bridge of 9.66 mm. Both illustrated coax paths clear the plastic, including during lid removal. The feed offset and angle are estimates from the drawing.

The [independent fit check](./step_fit.json) found zero collisions across 37 [Seeed STEP components](https://files.seeedstudio.com/wiki/SeeedStudio-XIAO-ESP32S3/res/seeed-studio-xiao-esp32s3-3d_model.zip). It uses a conservative convex hull for the PCB because two tessellated pad edges are non-manifold. The USB-C check uses both the v2 STEP and the newer datasheet connector positions, with at least 0.34 mm of clearance when centered. At the upper and side stops together, the gap can shrink to 0.05 mm.

The rendered board is a stand-in. To repeat the fit check, extract the linked archive and run the [checker](./verify_step.py) on its original STEP.

```sh
uv run --script case-esp32/verify_step.py "XIAO-ESP32S3 v2.step"
```

[MIT license](../LICENSE)
