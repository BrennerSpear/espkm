"""Plan the adhesive A-02 bed and a tangent, removable U.FL loop, in millimetres."""

from math import ceil, cos, dist, hypot, pi, radians, sin


def bay_layout(board, case, board_y, pcb_top):
    """The unshielded tail of the PCB bridges over the edge of the adhesive recess."""
    rf, keep = board.antenna, board.keepout
    settings = case.internal_fpc
    long, short = rf.fpc_mm
    if min(long, short, rf.fpc_height, rf.diameter, settings.shield_gap) <= 0:
        raise ValueError("Invalid antenna or shield dimensions")
    if rf.bend_clearance < 5 or rf.fpc_height > 1.8:
        raise ValueError("Recheck the A-02 termination height and minimum coax bend")
    clearance = settings.pocket_side_gap + rf.fpc_tolerance / 2
    front = board_y + keep.shield_center[1] - keep.shield_mm[1] / 2 - settings.shield_gap
    y = front - short / 2
    low = case.rf_skin
    tail = [rf.center[0], board_y + rf.center[1], pcb_top + rf.lead_z]
    feed = [rf.feed_xy[0], y + rf.feed_xy[1], low + rf.feed_z]
    back = y - short / 2 - rf.loop_clearance
    if front + clearance > board_y - board.pcb.length / 2 + keep.end_clearance - 0.25:
        raise ValueError("XIAO side rails would occupy the FPC bed")
    if settings.shield_gap <= clearance:
        raise ValueError("FPC bay would overlap the RF shield")
    return {
        "mount": "tray, adhesive down",
        "center": [0, round(y, 6)],
        "bed_mm": [round(n + 2 * clearance, 6) for n in (long, short)],
        "floor_z": low,
        "fpc_top_z": round(low + rf.fpc_height, 6),
        "shield_gap": settings.shield_gap,
        "pcb_tail_overlap": round(front - (board_y - board.pcb.length / 2), 6),
        "feed": [round(n, 6) for n in feed],
        "ufl": [round(n, 6) for n in tail],
        "loop_y": round(back, 6),
        "guide_x": round(tail[0] - rf.tail_straight / 2, 6),
    }


def bend_radius(a, b, c):
    """Circumradius of three consecutive 3-D samples, including changes in elevation."""
    x, y, z = (p - q for p, q in zip(a, b))
    u, v, w = (p - q for p, q in zip(c, b))
    area2 = hypot(y * w - z * v, z * u - x * w, x * v - y * u)
    if area2 < 1e-10:
        return float("inf")
    return dist(a, b) * dist(b, c) * dist(a, c) / (2 * area2)


def route(rf, bay, length):
    """Solve the forward run for one continuous cable of the requested installed length.

    Two clockwise bends share a common rear tangent through the tray guide. A
    smooth change in Z leaves both soldered ends straight. All CAD, renders and
    fit checks use this same path, parametrized by its actual 3D arclength.
    """
    x, y, z = bay.feed
    xf, yf, zf = bay.ufl
    angle, back = radians(rf.feed_angle), bay.loop_y
    left, r2 = xf - rf.tail_straight, (yf - back) / 2
    if not -pi / 4 < angle <= 0 or min(r2, rf.tail_straight) <= 0:
        raise ValueError("The cable must leave the antenna towards the rear guide")

    def trace(run):
        r1 = (y + run * sin(angle) - back) / (1 + cos(angle))
        right = x + run * cos(angle) + r1 * sin(angle)
        if right <= left or r1 <= 0:
            raise ValueError("The two antenna bends cross")
        lengths = [run, (pi + angle) * r1, right - left, pi * r2, rf.tail_straight]
        total = sum(lengths)
        pts = [(x, y, z)]
        s = 0
        for i, span in enumerate(lengths):
            n = ceil(span / 0.28)
            for j in range(1, n + 1):
                d = j * span / n
                if i == 0:
                    a, b = x + d * cos(angle), y + d * sin(angle)
                elif i == 1:
                    t = angle - d / r1
                    a, b = right - r1 * sin(t), back + r1 * (1 + cos(t))
                elif i == 2:
                    a, b = right - d, back
                elif i == 3:
                    t = d / r2
                    a, b = left - r2 * sin(t), back + r2 * (1 - cos(t))
                else:
                    a, b = left + d, yf
                u = min(1, max(0, (s + d - 2) / (total - rf.tail_straight - 2)))
                pts.append((a, b, z + (zf - z) * u * u * (3 - 2 * u)))
            s += span
        return pts, sum(dist(a, b) for a, b in zip(pts, pts[1:]))

    lo, hi = 0.5, rf.fpc_mm[0] / 2
    for _ in range(30):
        run = (lo + hi) / 2
        points, actual = trace(run)
        if actual < length:
            lo = run
        else:
            hi = run
    radius = min(bend_radius(*triple) for triple in zip(points, points[1:], points[2:]))
    if abs(actual - length) > 0.0001 or radius < rf.bend_clearance:
        raise ValueError(f"Cannot route {length} mm of coax with a {rf.bend_clearance} mm bend")
    return points
