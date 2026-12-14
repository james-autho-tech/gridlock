"""Render the dashboard's forecourt picture, and where its wires, labels and live faces go.

Run with Blender 4.2 LTS (headless):

    blender -b -P tools/house/render_house.py -- <out_dir> [samples]

Writes <out_dir>/house.png (transparent background) and <out_dir>/house.json: the image size, and every wire route and
label anchor projected onto the image in pixels, so the dashboard can draw
the live wires and pulses exactly over the walls. The scene is built here
from simple shapes: change it, re-render, copy both files into
gridlock_addon/rootfs/opt/gridlock-web/assets/.

Coordinates in metres: x along the road (left to right), y back from the
road, z up. The battery cabinet and grid pole on the left, the canopy and
pumps in the middle, the shop behind, the price sign at the roadside right.
"""
import json
import math
import os
import sys

import bpy
from bpy_extras.object_utils import world_to_camera_view
from mathutils import Vector

argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = argv[0] if argv else "/tmp/house"
SAMPLES = int(argv[1]) if len(argv) > 1 else 160
STYLE = "night"
W, H = 1600, 1000
os.makedirs(OUT, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene


# ---- materials -------------------------------------------------------------
def mat(name, color, rough=0.6, metal=0.0, emit=None, strength=0.0, alpha=1.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*color, 1.0)
    b.inputs["Roughness"].default_value = rough
    b.inputs["Metallic"].default_value = metal
    if emit:
        b.inputs["Emission Color"].default_value = (*emit, 1.0)
        b.inputs["Emission Strength"].default_value = strength
    return m


def textured(name, c1, c2, mortar, bw, rh, rough=0.85, coords="wall", mortar_size=0.008, bump=0.25):
    """Bricks or tiles from Blender's brick texture, on world coordinates:
    walls take (x + y, z), so front and side faces both get courses;
    roofs take (x, height up the slope)."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    b.inputs["Roughness"].default_value = rough
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(tc.outputs["Object"], sep.inputs[0])
    comb = nt.nodes.new("ShaderNodeCombineXYZ")
    if coords == "wall":
        add = nt.nodes.new("ShaderNodeMath"); add.operation = "ADD"
        nt.links.new(sep.outputs["X"], add.inputs[0]); nt.links.new(sep.outputs["Y"], add.inputs[1])
        nt.links.new(add.outputs[0], comb.inputs["X"]); nt.links.new(sep.outputs["Z"], comb.inputs["Y"])
    elif coords == "floor":
        nt.links.new(sep.outputs["X"], comb.inputs["X"]); nt.links.new(sep.outputs["Y"], comb.inputs["Y"])
    else:
        nt.links.new(sep.outputs["X"], comb.inputs["X"])
        mul = nt.nodes.new("ShaderNodeMath"); mul.operation = "MULTIPLY"; mul.inputs[1].default_value = 1.6
        nt.links.new(sep.outputs["Z"], mul.inputs[0]); nt.links.new(mul.outputs[0], comb.inputs["Y"])
    br = nt.nodes.new("ShaderNodeTexBrick")
    br.offset = 0.5
    nt.links.new(comb.outputs[0], br.inputs["Vector"])
    br.inputs["Color1"].default_value = (*c1, 1); br.inputs["Color2"].default_value = (*c2, 1)
    br.inputs["Mortar"].default_value = (*mortar, 1)
    br.inputs["Scale"].default_value = 1.0
    br.inputs["Mortar Size"].default_value = mortar_size
    br.inputs["Brick Width"].default_value = bw
    br.inputs["Row Height"].default_value = rh
    nt.links.new(br.outputs["Color"], b.inputs["Base Color"])
    bm = nt.nodes.new("ShaderNodeBump"); bm.inputs["Strength"].default_value = bump
    inv = nt.nodes.new("ShaderNodeMath"); inv.operation = "SUBTRACT"; inv.inputs[0].default_value = 1.0
    nt.links.new(br.outputs["Fac"], inv.inputs[1])
    nt.links.new(inv.outputs[0], bm.inputs["Height"]); nt.links.new(bm.outputs["Normal"], b.inputs["Normal"])
    return m


M = {
    "wall": mat("wall", (0.20, 0.21, 0.23), 0.85),
    "wall_dark": mat("wall_dark", (0.12, 0.13, 0.15), 0.85),
    "roof": mat("roof", (0.035, 0.038, 0.045), 0.55),
    "trim": mat("trim", (0.06, 0.065, 0.075), 0.5),
    "panel": mat("panel", (0.02, 0.035, 0.08), 0.18, 0.3),
    "panel_frame": mat("panel_frame", (0.35, 0.37, 0.40), 0.35, 0.8),
    "window": mat("window", (0.9, 0.7, 0.4), 0.3, emit=(1.0, 0.72, 0.42), strength=2.2),
    "glass_dark": mat("glass_dark", (0.02, 0.025, 0.03), 0.1),
    "door": mat("door", (0.10, 0.075, 0.055), 0.6),
    "white": mat("white", (0.82, 0.84, 0.87), 0.35),
    "garage_in": mat("garage_in", (0.16, 0.16, 0.17), 0.9),
    "floor": mat("floor", (0.11, 0.11, 0.115), 0.8),
    "drive": mat("drive", (0.075, 0.078, 0.085), 0.9),
    "car": mat("car", (0.03, 0.09, 0.30), 0.18, 0.7),
    "car_glass": mat("car_glass", (0.01, 0.012, 0.015), 0.05, 0.2),
    "tyre": mat("tyre", (0.015, 0.015, 0.017), 0.8),
    "tail": mat("tail", (0.6, 0.02, 0.02), 0.3, emit=(1.0, 0.05, 0.03), strength=1.2),
    "fan": mat("fan", (0.05, 0.055, 0.06), 0.5),
    "pole": mat("pole", (0.16, 0.13, 0.10), 0.85),
}

M.update({
    "sill": mat("sill", (0.55, 0.56, 0.58), 0.5),
    "gutter": mat("gutter", (0.02, 0.022, 0.025), 0.4),
    "lawn": mat("lawn", (0.03, 0.06, 0.03), 0.95),
    "hedge": mat("hedge", (0.02, 0.05, 0.025), 0.9),
    "bark": mat("bark", (0.06, 0.045, 0.035), 0.9),
    "leaves": mat("leaves", (0.025, 0.06, 0.03), 0.85),
    "bollard": mat("bollard", (0.9, 0.75, 0.5), 0.3, emit=(1.0, 0.75, 0.45), strength=6.0),
    "led": mat("led", (0.4, 0.9, 0.5), 0.3, emit=(0.5, 1.0, 0.55), strength=4.0),
    "kerb": mat("kerb", (0.16, 0.16, 0.17), 0.85),
    "slab": mat("slab", (0.10, 0.10, 0.105), 0.9),
})
def obj_from(name, verts, faces, material, bevel=0.0):
    me = bpy.data.meshes.new(name)
    me.from_pydata(verts, [], faces)
    me.update()
    o = bpy.data.objects.new(name, me)
    scene.collection.objects.link(o)
    o.data.materials.append(material)
    if bevel:
        mod = o.modifiers.new("bevel", "BEVEL")
        mod.width, mod.segments = bevel, 3
    return o


def box(name, x0, x1, y0, y1, z0, z1, material, bevel=0.0):
    v = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    f = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]
    return obj_from(name, v, f, material, bevel)


def prism_x(name, x0, x1, profile, material):
    """A shape extruded along x from a (y, z) outline (anticlockwise)."""
    n = len(profile)
    v = [(x0, y, z) for y, z in profile] + [(x1, y, z) for y, z in profile]
    f = [tuple(range(n))[::-1], tuple(range(n, 2 * n))] + [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    return obj_from(name, v, f, material)


def prism_y(name, y0, y1, profile, material):
    """A shape extruded along y from an (x, z) outline."""
    n = len(profile)
    v = [(x, y0, z) for x, z in profile] + [(x, y1, z) for x, z in profile]
    f = [tuple(range(n)), tuple(range(n, 2 * n))[::-1]] + [(i, n + i, n + (i + 1) % n, (i + 1) % n) for i in range(n)]
    return obj_from(name, v, f, material)


def slab(name, a, b, c, d, thick, material):
    """A thin slab over the quad a-b-c-d, thickened along its normal."""
    a, b, c, d = map(Vector, (a, b, c, d))
    nrm = (b - a).cross(d - a).normalized() * thick
    v = [tuple(p) for p in (a, b, c, d)] + [tuple(p + nrm) for p in (a, b, c, d)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return obj_from(name, v, f, material)



# ---- the station: a canopy with panels on top, a shop, the kit -------------
M.update({
    "concrete": textured("concrete", (0.055, 0.055, 0.06), (0.05, 0.05, 0.055), (0.03, 0.03, 0.032), 3.0, 3.0,
                         rough=0.2, coords="floor", mortar_size=0.02, bump=0.1),
    "road": mat("road", (0.025, 0.025, 0.028), 0.5),
    "line": mat("line", (0.7, 0.7, 0.7), 0.6),
    "canopy": mat("canopy", (0.80, 0.81, 0.83), 0.45),
    "canopy_top": mat("canopy_top", (0.10, 0.10, 0.11), 0.6),
    "canopy_light": mat("canopy_light", (1, 1, 1), 0.3, emit=(0.92, 0.96, 1.0), strength=18.0),
    "fascia": mat("fascia", (0.9, 0.32, 0.06), 0.5, emit=(1.0, 0.33, 0.05), strength=1.3),
    "screen": mat("screen", (0.02, 0.02, 0.02), 0.2, emit=(0.05, 0.06, 0.07), strength=1.0),
    "shop": mat("shop", (0.16, 0.16, 0.17), 0.7),
    "shopfront": mat("shopfront", (0.95, 0.85, 0.65), 0.3, emit=(1.0, 0.86, 0.62), strength=2.6),
    "sign_text": mat("sign_text", (1, 1, 1), 0.3, emit=(1.0, 0.98, 0.95), strength=6.0),
    "sign_orange": mat("sign_orange", (0.94, 0.4, 0.1), 0.3, emit=(1.0, 0.36, 0.06), strength=3.0),
    "sign_green": mat("sign_green", (0.65, 0.77, 0.56), 0.3, emit=(0.6, 0.85, 0.5), strength=5.0),
    "verge": mat("verge", (0.025, 0.05, 0.025), 0.95),
})
# Ground: the forecourt, a verge either side, the road in front.
box("forecourt", -9.0, 9.0, -7.0, 10.0, 0.0, 0.02, M["concrete"])
box("verge_l", -13.0, -9.0, -7.0, 10.0, 0.0, 0.04, M["verge"])
box("pad_l", -11.0, -9.0, -3.0, 1.0, 0.0, 0.06, M["kerb"])
box("verge_r", 9.0, 12.5, -7.0, 10.0, 0.0, 0.04, M["verge"])
box("kerb", -12.0, 12.5, -7.15, -7.0, 0.0, 0.12, M["kerb"])
box("road", -12.0, 12.5, -10.6, -7.15, 0.0, 0.01, M["road"])
for i in range(7):
    x0 = -11.0 + i * 3.4
    box(f"road_line_{i}", x0, x0 + 1.8, -8.95, -8.8, 0.0, 0.015, M["line"])

# The shop at the back: a lit shopfront, flat roof with an orange band.
SH = (-4.5, 4.5, 4.0, 9.5, 3.6)
box("shop", SH[0], SH[1], SH[2], SH[3], 0.0, SH[4], M["shop"])
box("shop_band", SH[0] - 0.05, SH[1] + 0.05, SH[2] - 0.05, SH[3] + 0.05, SH[4], SH[4] + 0.45, M["fascia"])
box("shop_roof", SH[0] - 0.05, SH[1] + 0.05, SH[2] - 0.05, SH[3] + 0.05, SH[4] + 0.45, SH[4] + 0.5, M["canopy_top"])
box("shopfront", -3.6, 2.4, SH[2] - 0.04, SH[2], 0.25, 2.8, M["shopfront"])
for x in (-2.1, -0.6, 0.9):
    box(f"mullion_{x}", x - 0.04, x + 0.04, SH[2] - 0.08, SH[2], 0.25, 2.8, M["trim"])
box("shop_door", 2.8, 3.9, SH[2] - 0.04, SH[2], 0.0, 2.4, M["shopfront"])
box("meter", SH[0] - 0.12, SH[0], 4.6, 5.1, 1.5, 2.1, M["white"], bevel=0.02)

# The battery: a big cabinet left of the shop, its status light on top.
BX0, BX1, BY0, BY1 = -10.2, -8.2, -1.9, -0.3
box("battery", BX0, BX1, BY0, BY1, 0.15, 2.5, M["white"], bevel=0.06)
box("battery_plinth", BX0 - 0.1, BX1 + 0.1, BY0 - 0.1, BY1 + 0.1, 0.0, 0.15, M["kerb"])
box("battery_led", BX0 + 0.3, BX1 - 0.3, BY0 - 0.02, BY0, 2.2, 2.25, M["led"])
for i in range(4):
    box(f"battery_vent_{i}", BX0 + 0.3, BX1 - 0.3, BY0 - 0.02, BY0, 0.5 + i * 0.12, 0.54 + i * 0.12, M["fan"])

# The heat pump against the shop's left wall, fan facing out.
HPX, HPY = -5.1, 6.0
box("heatpump", HPX, SH[0], HPY, HPY + 1.0, 0.0, 0.9, M["white"], bevel=0.03)
bpy.ops.mesh.primitive_cylinder_add(radius=0.28, depth=0.04, location=(HPX - 0.02, HPY + 0.42, 0.46), rotation=(0, math.pi / 2, 0))
bpy.context.object.data.materials.append(M["fan"])

# The canopy, solar panels covering its roof.
CX0, CX1, CY0_, CY1_, CZ = -7.0, 7.0, -4.2, 2.2, 5.2
for (px_, py_) in ((-4.5, -2.6), (4.5, -2.6), (-4.5, 0.6), (4.5, 0.6)):
    bpy.ops.mesh.primitive_cylinder_add(radius=0.16, depth=CZ, location=(px_, py_, CZ / 2))
    bpy.context.object.data.materials.append(M["canopy"])
box("canopy_under", CX0, CX1, CY0_, CY1_, CZ, CZ + 0.2, M["canopy"])
box("canopy_fascia", CX0 - 0.05, CX1 + 0.05, CY0_ - 0.05, CY1_ + 0.05, CZ + 0.2, CZ + 0.75, M["fascia"])
box("canopy_top", CX0, CX1, CY0_, CY1_, CZ + 0.72, CZ + 0.75, M["canopy_top"])
for r in range(3):
    for c in range(8):
        x0 = CX0 + 0.35 + c * 1.67
        y0 = CY0_ + 0.35 + r * 1.95
        box(f"pv_frame_{r}_{c}", x0 - 0.03, x0 + 1.6, y0 - 0.03, y0 + 1.83, CZ + 0.76, CZ + 0.8, M["panel_frame"])
        box(f"pv_{r}_{c}", x0, x0 + 1.57, y0, y0 + 1.8, CZ + 0.8, CZ + 0.83, M["panel"])
for py in (-3.2, -1.0, 1.2):
    for px_ in (-5.2, -1.75, 1.75, 5.2):
        box(f"canopy_lamp_{py}_{px_}", px_ - 0.9, px_ + 0.9, py - 0.2, py + 0.2, CZ - 0.03, CZ, M["canopy_light"])

# Two pump islands; the car at the left one.
def pump(name, ix):
    box(name + "_island", ix - 0.45, ix + 0.45, -3.6, 1.6, 0.0, 0.18, M["kerb"], bevel=0.04)
    box(name, ix - 0.28, ix + 0.28, -1.35, -0.75, 0.18, 2.1, M["white"], bevel=0.04)
    box(name + "_band", ix - 0.3, ix + 0.3, -1.37, -0.73, 1.85, 2.1, M["fascia"], bevel=0.02)
    box(name + "_screen", ix - 0.2, ix + 0.2, -1.38, -1.36, 1.1, 1.6, M["screen"])
    box(name + "_holster", ix - 0.31, ix - 0.28, -1.2, -0.95, 0.65, 0.9, M["gutter"])


PL, PR = -2.6, 2.6
pump("pump", PL)
pump("pump_r", PR)
CX, CY0, CY1 = -4.2, -3.3, 1.3     # the car, rear to the road
pts = [Vector((PL - 0.31, -1.05, 0.78)), Vector((PL - 0.55, -1.6, 0.3)), Vector((PL - 0.8, -2.2, 0.45)), Vector((CX + 0.92, CY0 + 0.75, 0.85))]
cu = bpy.data.curves.new("hose", "CURVE"); cu.dimensions = "3D"; cu.bevel_depth = 0.025
sp = cu.splines.new("BEZIER"); sp.bezier_points.add(len(pts) - 1)
for bp, q in zip(sp.bezier_points, pts):
    bp.co = q; bp.handle_left_type = bp.handle_right_type = "AUTO"
ho = bpy.data.objects.new("hose", cu); scene.collection.objects.link(ho); ho.data.materials.append(M["gutter"])

# The car: a smoother body than a box.
body = box("car_body", CX - 0.93, CX + 0.93, CY0, CY1, 0.3, 0.98, M["car"], bevel=0.28)
cabin = box("car_cabin", CX - 0.8, CX + 0.8, CY0 + 1.15, CY1 - 1.25, 0.9, 1.45, M["car_glass"], bevel=0.22)
for vtx in cabin.data.vertices:
    if vtx.co.z > 1.2:
        vtx.co.x = CX + (vtx.co.x - CX) * 0.84
        vtx.co.y = (CY0 + 1.15 + CY1 - 1.25) / 2 + (vtx.co.y - (CY0 + 1.15 + CY1 - 1.25) / 2) * 0.7
for o in (body, cabin):
    o.modifiers.new("sub", "SUBSURF").levels = 2
    bpy.context.view_layer.objects.active = o; o.select_set(True); bpy.ops.object.shade_smooth(); o.select_set(False)
box("tail_light", CX - 0.82, CX + 0.82, CY0 - 0.01, CY0 + 0.04, 0.8, 0.84, M["tail"])
for wx in (CX - 0.88, CX + 0.88):
    for wy in (CY0 + 0.85, CY1 - 0.85):
        bpy.ops.mesh.primitive_cylinder_add(radius=0.36, depth=0.24, location=(wx, wy, 0.36), rotation=(0, math.pi / 2, 0))
        bpy.context.object.data.materials.append(M["tyre"])

# The price sign at the roadside, left.
# Built facing the road, then turned towards the viewer so it reads.
SX, SY, SW, SROT = 9.9, -5.3, 1.3, math.radians(-45)
sign_parts = [
    box("sign_base", SX - SW, SX + SW, SY - 0.25, SY + 0.25, 0.0, 0.4, M["kerb"]),
    box("sign_body", SX - SW, SX + SW, SY - 0.18, SY + 0.18, 0.4, 6.5, M["gutter"], bevel=0.03),
    box("sign_head", SX - SW, SX + SW, SY - 0.2, SY + 0.2, 5.8, 6.5, M["fascia"], bevel=0.02),
]


def turned(p):
    """A point of the sign, turned with it about its own centre."""
    x, y = p[0] - SX, p[1] - SY
    return (SX + x * math.cos(SROT) - y * math.sin(SROT), SY + x * math.sin(SROT) + y * math.cos(SROT), p[2])


def sign_text(body_, x, z, size, material, align="LEFT"):
    bpy.ops.object.text_add(location=(x, SY - 0.21, z), rotation=(math.pi / 2, 0, 0))
    t = bpy.context.object
    t.data.body, t.data.size, t.data.align_x = body_, size, align
    t.data.materials.append(material)


sign_text("GRIDLOCK", SX, 5.98, 0.42, M["sign_text"], "CENTER")
sign_parts.append(bpy.context.object)
pivot = bpy.data.objects.new("sign_pivot", None)
scene.collection.objects.link(pivot)
pivot.location = (SX, SY, 0)
bpy.context.view_layer.update()
for o in sign_parts:
    o.parent = pivot
    o.matrix_parent_inverse = pivot.matrix_world.inverted()
pivot.rotation_euler = (0, 0, SROT)

# The grid pole, back right, its cable to the shop's meter.
POLE = Vector((-11.8, 6.5, 0))
bpy.ops.mesh.primitive_cylinder_add(radius=0.14, depth=8.5, location=(POLE.x, POLE.y, 4.25))
bpy.context.object.data.materials.append(M["pole"])
box("crossarm", POLE.x - 1.0, POLE.x + 1.0, POLE.y - 0.07, POLE.y + 0.07, 7.9, 8.05, M["pole"])

# ---- light and camera --------------------------------------------------------
world = bpy.data.worlds.new("night")
scene.world = world
world.use_nodes = True
world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.012, 0.016, 0.03, 1)
def light(kind, loc, energy, color=(1, 1, 1), size=1.0, rot=None):
    d = bpy.data.lights.new(kind, kind)
    d.energy, d.color = energy, color
    if kind == "AREA":
        d.size = size
    o = bpy.data.objects.new(kind, d)
    o.location = loc
    if rot:
        o.rotation_euler = rot
    scene.collection.objects.link(o)
    return o



light("SUN", (0, 0, 20), 0.3, (0.6, 0.7, 1.0), rot=(math.radians(55), 0, math.radians(-35)))
light("AREA", (-8, -16, 12), 700, (0.75, 0.82, 1.0), size=12, rot=(math.radians(55), 0, math.radians(-25)))
light("AREA", (0, -1.0, CZ - 0.1), 2000, (0.92, 0.96, 1.0), size=9.0)           # canopy downlights
light("AREA", (-0.6, 2.5, 1.6), 400, (1.0, 0.8, 0.55), size=6, rot=(math.radians(-90), 0, 0))  # shop window spill

cam_d = bpy.data.cameras.new("cam")
cam_d.lens = 33
cam = bpy.data.objects.new("cam", cam_d)
scene.collection.objects.link(cam)
scene.camera = cam
cam.location = (-17.0, -24.0, 14.5)
target = Vector((-1.5, 1.5, 1.6))
cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
scene.render.engine = "CYCLES"
scene.cycles.device = "CPU"
scene.cycles.samples = SAMPLES
scene.cycles.use_denoising = True
scene.render.resolution_x, scene.render.resolution_y = W, H
scene.render.film_transparent = True
scene.view_settings.view_transform = "AgX"
scene.view_settings.look = "AgX - Medium High Contrast"
scene.render.image_settings.file_format = "PNG"
scene.render.image_settings.color_mode = "RGBA"
scene.render.filepath = os.path.join(OUT, "house.png")

# ---- where the wires and labels go, projected to pixels ----------------------

bpy.context.view_layer.update()   # the camera's matrix, before projecting through it


def px(p):
    v = world_to_camera_view(scene, cam, Vector(p))
    return [round(v.x * W, 1), round((1 - v.y) * H, 1)]


def sag(a, b, drop, n=12):
    a, b = Vector(a), Vector(b)
    return [tuple(a.lerp(b, i / n) - Vector((0, 0, drop * 4 * (i / n) * (1 - i / n)))) for i in range(n + 1)]



wires = {
    # Panels -> over the canopy's left end -> hanging down to the battery.
    "solar": [(CX0 + 0.3, -1.0, CZ + 0.84), (CX0 - 0.07, -1.0, CZ + 0.84), (CX0 - 0.07, -1.0, CZ + 0.2), (BX1 - 0.4, -1.0, 2.55)],
    # Pole -> a sagging drop cable to the battery.
    "grid": sag((POLE.x, POLE.y, 7.95), (BX0 + 0.5, BY1 - 0.2, 2.55), 0.6),
    # Battery -> under the forecourt -> into the shop.
    "home": [(BX1, BY1 - 0.45, 0.4), (BX1 + 0.2, BY1 - 0.45, 0.05), (-3.3, SH[2] - 0.2, 0.05), (-3.3, SH[2] - 0.05, 0.6)],
    # Battery -> behind the car -> along the island -> up the pump.
    "car": [(BX1, BY0 + 0.4, 0.4), (BX1 + 0.2, BY0 + 0.4, 0.05), (-6.6, 1.9, 0.05), (PL, 1.9, 0.05), (PL, 1.6, 0.19),
            (PL, -0.75, 0.19), (PL, -0.75, 1.6)],
    # Battery -> across to the heat pump by the shop.
    "heatpump": [(BX1, BY1 - 0.15, 0.25), (BX1 + 0.35, BY1 - 0.15, 0.05), (HPX - 0.3, HPY + 0.5, 0.05), (HPX - 0.02, HPY + 0.5, 0.3)],
}
anchors = {
    "grid": (POLE.x, POLE.y, 8.0),
    "heatpump": (HPX + 0.3, HPY + 0.5, 0.92),
    "home": (-3.3, SH[2] - 0.05, 0.6),
    "solar": (0.0, -1.0, CZ + 0.85),
    "battery": ((BX0 + BX1) / 2, (BY0 + BY1) / 2, 2.55),
    "car": (CX, CY0 + 1.6, 1.5),
}
labels = {
    "solar": (0.0, 1.0, CZ + 4.5),
    "home": (-5.0, 15.0, 4.0),
    "grid": (POLE.x, POLE.y, 10.6),
    "car": (CX - 2.0, -9.0, 0.0),
    "battery": (-13.5, -3.5, 1.0),
    "heatpump": (-12.0, 11.5, 0.0),
}
# Live faces: top-left, top-right, bottom-right, bottom-left corners.
faces = {
    "sign": [turned((SX - SW + 0.12, SY - 0.19, 5.7)), turned((SX + SW - 0.12, SY - 0.19, 5.7)),
             turned((SX + SW - 0.12, SY - 0.19, 0.6)), turned((SX - SW + 0.12, SY - 0.19, 0.6))],
    "pump": [(PL - 0.2, -1.385, 1.6), (PL + 0.2, -1.385, 1.6), (PL + 0.2, -1.385, 1.1), (PL - 0.2, -1.385, 1.1)],
}
data = {"width": W, "height": H,
        "faces": {k: [px(p) for p in pts] for k, pts in faces.items()},
        "wires": {k: [px(p) for p in pts] for k, pts in wires.items()},
        "anchors": {k: px(p) for k, p in anchors.items()},
        "labels": {k: px(p) for k, p in labels.items()}}

bpy.ops.render.render(write_still=True)
print("rendered", scene.render.filepath)

img = bpy.data.images.load(scene.render.filepath)
px_ = list(img.pixels)
xs, ys = [], []
for yy in range(0, H, 4):
    row = (H - 1 - yy) * W * 4
    for xx in range(0, W, 4):
        if px_[row + xx * 4 + 3] > 0.04:
            xs.append(xx)
            ys.append(yy)
data["bbox"] = [min(xs), min(ys), max(xs), max(ys)] if xs else [0, 0, W, H]
with open(os.path.join(OUT, "house.json"), "w") as f:
    json.dump(data, f, indent=1)

