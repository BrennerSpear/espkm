"""Closed solids for Blender. Keep coordinates in millimetres through STL export."""

from math import cos, pi, sin

import bmesh
import bpy


def solid(name, verts, faces):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(verts, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def loft(name, rings, *, loop=False):
    """Connect corresponding vertices of CCW sections. A closed profile leaves a bore."""
    n = len(rings[0])
    assert all(len(r) == n for r in rings)
    vertices = [pt for r in rings for pt in r]
    faces = []
    for k in range(len(rings) if loop else len(rings) - 1):
        a, b = k * n, ((k + 1) % len(rings)) * n
        for i in range(n):
            j = (i + 1) % n
            faces.append((a + i, a + j, b + j, b + i))
    if not loop:
        # Explicit fans avoid degenerate triangles along the straight lands of a rib.
        for end, ring in ((0, rings[0]), (len(vertices) - n, rings[-1])):
            center = len(vertices)
            vertices.append(tuple(sum(axis) / n for axis in zip(*ring)))
            for i in range(n):
                tri = (center, end + i, end + (i + 1) % n)
                faces.append(tri if end else tri[::-1])
    return solid(name, vertices, faces)


def twelve(r, fillet, z, *, ribs=(), swell=0, steps=8, offsets=None):
    """Tangent arcs between twelve true flats, not a scale-distorted regular polygon."""
    points = []
    for i in range(12):
        a = i * pi / 6
        if i in ribs:
            for t, gain in [(-0.5, 0), (-0.22, 0.82), (0, 1), (0.22, 0.82), (0.5, 0)]:
                s = r + gain * swell
                points.append((s * cos(a) - t * sin(a), s * sin(a) + t * cos(a), z))
        # Intersect the two inward-offset tangent lines to get the arc center.
        u = r - fillet + (offsets[i] if offsets else 0)
        v = r - fillet + (offsets[(i + 1) % 12] if offsets else 0)
        t = (v - u * cos(pi / 6)) / sin(pi / 6)
        x, y = u * cos(a) - t * sin(a), u * sin(a) + t * cos(a)
        for j in range(steps + 1):
            b = a + pi / 6 * j / steps
            points.append((x + fillet * cos(b), y + fillet * sin(b), z))
    return points


def rectangle(x, y, width, length, radius=0, steps=6):
    """A counterclockwise XY loop, optionally with tangent corner fillets."""
    if not radius:
        return [
            (x + i * width / 2, y + j * length / 2) for i, j in [(1, 1), (-1, 1), (-1, -1), (1, -1)]
        ]
    if min(width, length) <= radius * 2:
        raise ValueError("Corner radius must fit within the rectangle")
    points = []
    for k, (i, j) in enumerate([(1, 1), (-1, 1), (-1, -1), (1, -1)]):
        for step in range(steps + 1):
            a = (k + step / steps) * pi / 2
            points.append(
                (
                    x + i * (width / 2 - radius) + radius * cos(a),
                    y + j * (length / 2 - radius) + radius * sin(a),
                )
            )
    return points


def at_z(points, z):
    return [(x, y, z) for x, y in points]


def slab(x, y, width, length, low, high, radius=0, name="Stock"):
    section = rectangle(x, y, width, length, radius)
    return loft(name, [at_z(section, z) for z in (low, high)])


def round_bore(x, y, profile, name="Probe", steps=40):
    return loft(
        name,
        [
            [
                (x + r * cos(i * 2 * pi / steps), y + r * sin(i * 2 * pi / steps), z)
                for i in range(steps)
            ]
            for z, r in profile
        ],
    )


def notch(x, start_y, end_y, bottom, top, width, radius):
    """An open-bottom U. Its crown prints first with the cover face-down."""
    pts = rectangle(x, (bottom + top) / 2, width, top - bottom, radius, steps=10)
    return loft(
        "Recess", [[(u, y, z) for u, z in pts] for y in sorted([start_y, end_y], reverse=True)]
    )


def combine(obj, cutter, operation="DIFFERENCE"):
    """Bake the solid before disposing of the tool. No modifiers survive into export."""
    mod = obj.modifiers.new(operation, "BOOLEAN")
    mod.operation = operation
    mod.solver = "EXACT"
    mod.object = cutter
    graph = bpy.context.evaluated_depsgraph_get()
    baked = bpy.data.meshes.new_from_object(obj.evaluated_get(graph), depsgraph=graph)
    obj.modifiers.clear()
    original, tool_mesh = obj.data, cutter.data
    obj.data = baked
    bpy.data.objects.remove(cutter, do_unlink=True)
    for mesh in [original, tool_mesh]:
        if not mesh.users:
            bpy.data.meshes.remove(mesh)
    if not len(baked.polygons):
        raise ValueError(f"{operation} failed on {obj.name}")
    return obj


def attach(obj, addition):
    return combine(obj, addition, "UNION")


def finish(obj):
    """Remove numerical duplicates before triangulation, never repair the exported STL."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.remove_doubles(bm, verts=list(bm.verts), dist=0.00002)
    bmesh.ops.dissolve_degenerate(bm, edges=list(bm.edges), dist=0.00002)
    bmesh.ops.triangulate(bm, faces=list(bm.faces), quad_method="BEAUTY", ngon_method="BEAUTY")
    bm.normal_update()
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    obj.data.name = obj.name
    return obj
