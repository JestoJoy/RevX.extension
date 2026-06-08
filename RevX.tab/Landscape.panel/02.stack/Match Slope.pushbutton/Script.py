# -*- coding: utf-8 -*-
"""
MatchSlope.py  v13
==================

ROOT CAUSE — corrected in v13
------------------------------
ModifySubElement(vertex, value) offset is relative to the flat TOP datum:

    flat_datum_Z = Level.Elevation + Height Offset From Level

NOT always SlabShapeVertex.Position.Z after ResetSlabShape.
On structural/composite floors, vertex Z can differ from that datum by ~thickness
(often hundreds of mm — e.g. 740 mm low/high constant shift).

v13 FORMULA
-----------
    value = desired_world_Z - flat_datum_Z

where:
    flat_datum_Z = level.Elevation + get_height_offset_param(target)

Also:
- DrawPoint uses flat datum Z (XY only for splitting; Z must be flat).
- Vertex Z used only as sanity check when it agrees with level+offset.

Compatible: Revit 2018-2026+  |  IronPython 2.7 / CPython 3 (pyRevit)
"""

import sys
import math
import traceback

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")

import Autodesk.Revit.DB as DB
from Autodesk.Revit.DB import (
    Floor, RoofBase, Ceiling,
    Transaction, ElementId, XYZ, Options,
)
from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType
from Autodesk.Revit.Exceptions import OperationCanceledException

from pyrevit import forms, revit, script

doc   = revit.doc
uidoc = revit.uidoc

MM_TO_FT     = 1.0 / 304.8
FT_TO_MM     = 304.8
XY_MATCH_TOL = 0.005   # ~1.5 mm
CORNER_TOL   = 0.02    # ~6 mm
DATUM_TOL_FT = 0.05    # ~15 mm — vertex vs level+offset agreement


# =============================================================================
# VERSION-SAFE ID HELPER (Revit 2018-2026+)
# =============================================================================

def get_element_id_value(eid):
    if eid is None:
        return -1
    try:
        return int(eid.Value)
    except AttributeError:
        pass
    try:
        return int(eid.IntegerValue)
    except AttributeError:
        pass
    return -1


# =============================================================================
# UTILITIES
# =============================================================================

def is_floor_like(el):
    return isinstance(el, (Floor, RoofBase, Ceiling))


class FloorFilter(ISelectionFilter):
    def AllowElement(self, e):
        return is_floor_like(e)

    def AllowReference(self, r, p):
        return False


def get_sse(el):
    try:
        if hasattr(el, "GetSlabShapeEditor"):
            return el.GetSlabShapeEditor()
        return el.SlabShapeEditor
    except Exception:
        return None


def get_thickness(el):
    try:
        etype = doc.GetElement(el.GetTypeId())
        cs = etype.GetCompoundStructure()
        if cs is not None:
            w = cs.GetWidth()
            if w > 0:
                return w
    except Exception:
        pass
    try:
        bb = el.get_BoundingBox(None)
        return max(bb.Max.Z - bb.Min.Z, 0.001)
    except Exception:
        return 0.328   # 100 mm fallback


def get_height_offset_param(el):
    """
    'Height Offset From Level' (feet).
    Flat top datum for SlabShapeEditor = Level.Elevation + this value.
    """
    for bip in [
        DB.BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM,
        DB.BuiltInParameter.ROOF_LEVEL_OFFSET_PARAM,
        DB.BuiltInParameter.CEILING_HEIGHTABOVELEVEL_PARAM,
    ]:
        try:
            p = el.get_Parameter(bip)
            if p is not None and p.HasValue:
                return p.AsDouble()
        except Exception:
            pass
    return 0.0


def get_level_elevation_only(el):
    """Level world elevation (feet). No bbox/thickness guessing."""
    try:
        lvl = doc.GetElement(el.LevelId)
        if lvl is not None:
            return lvl.Elevation
    except Exception:
        pass
    return 0.0


def get_flat_datum_z(el, sse=None):
    """
    Authoritative flat-top world Z datum for ModifySubElement.

    Revit expectation:
        final_top_Z = Level.Elevation + HeightOffset + ModifySubElement(value)
    """
    datum = get_level_elevation_only(el) + get_height_offset_param(el)

    if sse is None:
        return datum

    try:
        verts = list(sse.SlabShapeVertices)
        if not verts:
            return datum
        measured = sum(v.Position.Z for v in verts) / float(len(verts))
        if abs(measured - datum) <= DATUM_TOL_FT:
            return measured
    except Exception:
        pass

    return datum


def read_flat_vertex_z(sse):
    """Read average vertex Z after ResetSlabShape (diagnostic / fallback)."""
    try:
        verts = list(sse.SlabShapeVertices)
        if verts:
            return sum(v.Position.Z for v in verts) / float(len(verts))
    except Exception:
        pass
    return None


def feet_to_mm(z_ft):
    return z_ft * FT_TO_MM


def element_label(el):
    try:
        type_name = el.GetType().Name
    except Exception:
        type_name = "Element"
    return "{} [id {}]".format(type_name, get_element_id_value(el.Id))


def xy_key(x, y, tol=XY_MATCH_TOL):
    return (round(x / tol), round(y / tol))


# =============================================================================
# BOUNDARY / GEOMETRY HELPERS
# =============================================================================

def get_floor_boundary_corners(element):
    pts = []
    try:
        sketch = doc.GetElement(element.SketchId)
        if sketch is not None:
            for curve_arr in sketch.Profile:
                for curve in curve_arr:
                    try:
                        pts.append((curve.GetEndPoint(0).X,
                                    curve.GetEndPoint(0).Y))
                    except Exception:
                        pass
            if pts:
                return pts
    except Exception:
        pass
    try:
        profile = element.GetProfile()
        if profile and len(profile) > 0:
            for loop in profile:
                for curve in loop:
                    try:
                        pts.append((curve.GetEndPoint(0).X,
                                    curve.GetEndPoint(0).Y))
                    except Exception:
                        pass
            if pts:
                return pts
    except Exception:
        pass
    try:
        bb = element.get_BoundingBox(None)
        pts = [
            (bb.Min.X, bb.Min.Y), (bb.Max.X, bb.Min.Y),
            (bb.Max.X, bb.Max.Y), (bb.Min.X, bb.Max.Y),
        ]
    except Exception:
        pass
    return pts


def point_in_polygon(x, y, poly):
    if len(poly) < 3:
        return False
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / (yj - yi + 1e-18) + xi
        ):
            inside = not inside
        j = i
    return inside


def closest_point_on_segment(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    len_sq = dx * dx + dy * dy
    if len_sq < 1e-18:
        return ax, ay, 0.0, math.sqrt((px - ax) ** 2 + (py - ay) ** 2)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    qx, qy = ax + t * dx, ay + t * dy
    return qx, qy, t, math.sqrt((px - qx) ** 2 + (py - qy) ** 2)


def nearest_point_on_polygon_boundary(px, py, poly):
    best_qx, best_qy = poly[0]
    best_edge, best_t, best_dist = 0, 0.0, 1e18
    n = len(poly)
    for i in range(n):
        ax, ay = poly[i]
        bx, by = poly[(i + 1) % n]
        qx, qy, t, dist = closest_point_on_segment(px, py, ax, ay, bx, by)
        if dist < best_dist:
            best_dist = dist
            best_qx, best_qy = qx, qy
            best_edge, best_t = i, t
    return best_qx, best_qy, best_edge, best_t, best_dist


# =============================================================================
# SOURCE SSE READING
# =============================================================================

def get_source_sse_vertices(source):
    pts = []
    sse = get_sse(source)
    if sse is None:
        return pts
    try:
        if sse.IsEnabled:
            for v in sse.SlabShapeVertices:
                p = v.Position
                pts.append((p.X, p.Y, p.Z))
    except Exception:
        pass
    return pts


def sse_top_z_to_src_face(z_top, src_face, src_thickness):
    return z_top if src_face == "top" else z_top - src_thickness


# =============================================================================
# PLANE FITTING
# =============================================================================

def fit_plane(source, src_face):
    thickness = get_thickness(source)
    sse_pts = get_source_sse_vertices(source)

    raw_pts = []
    for (x, y, zt) in sse_pts:
        z = zt if src_face == "top" else zt - thickness
        raw_pts.append((x, y, z))

    if len(raw_pts) < 2:
        try:
            bb = source.get_BoundingBox(None)
            lvl_z = get_level_elevation_only(source)
            h_off = get_height_offset_param(source)
            flat_top_z = lvl_z + h_off
            flat_z = flat_top_z if src_face == "top" else flat_top_z - thickness
            for (cx, cy) in [
                (bb.Min.X, bb.Min.Y), (bb.Max.X, bb.Min.Y),
                (bb.Max.X, bb.Max.Y), (bb.Min.X, bb.Max.Y),
            ]:
                raw_pts.append((cx, cy, flat_z))
        except Exception:
            return None

    if len(raw_pts) < 2:
        return None

    pts = raw_pts
    n = float(len(pts))
    sx = sum(p[0] for p in pts)
    sy = sum(p[1] for p in pts)
    sz = sum(p[2] for p in pts)
    sxx = sum(p[0] * p[0] for p in pts)
    syy = sum(p[1] * p[1] for p in pts)
    sxy = sum(p[0] * p[1] for p in pts)
    sxz = sum(p[0] * p[2] for p in pts)
    syz = sum(p[1] * p[2] for p in pts)

    det = (sxx * (syy * n - sy * sy)
           - sxy * (sxy * n - sy * sx)
           + sx * (sxy * sy - syy * sx))

    if abs(det) < 1e-12:
        mean_z = sz / n
        return {
            "A": 0.0, "B": 0.0, "C": mean_z,
            "is_flat": True, "slope_ratio": 0.0, "origin_z": mean_z,
            "centroid_x": sx / n, "centroid_y": sy / n,
        }

    A = ((sxz * (syy * n - sy * sy) - sxy * (syz * n - sy * sz) + sx * (syz * sy - syy * sz)) / det)
    B = ((sxx * (syz * n - sz * sy) - sxz * (sxy * n - sy * sx) + sx * (sxy * sz - syz * sx)) / det)
    C = ((sxx * (syy * sz - sy * syz) - sxy * (sxy * sz - sy * sxz) + sxz * (sxy * sy - syy * sz)) / det)

    slope_ratio = math.sqrt(A * A + B * B)
    return {
        "A": A, "B": B, "C": C,
        "is_flat": slope_ratio < 1e-5,
        "slope_ratio": slope_ratio,
        "origin_z": C,
        "centroid_x": sx / n,
        "centroid_y": sy / n,
    }


def eval_plane(plane, x, y):
    return plane["A"] * x + plane["B"] * y + plane["C"]


def slope_label(plane):
    r = plane["slope_ratio"]
    if r < 1e-5:
        return "FLAT (0%)"
    return "1:{:.1f}  |  {:.2f}%  |  {:.2f} deg".format(
        1.0 / r, r * 100.0, math.degrees(math.atan(r)))


# =============================================================================
# SOURCE FACE Z AT ANY WORLD XY
# =============================================================================

def get_source_face_z_at_xy(x, y, source, plane, src_face):
    src_thickness = get_thickness(source)
    sse_pts = get_source_sse_vertices(source)
    poly = get_floor_boundary_corners(source)

    for (sx, sy, sz) in sse_pts:
        if math.sqrt((sx - x) ** 2 + (sy - y) ** 2) < XY_MATCH_TOL:
            return sse_top_z_to_src_face(sz, src_face, src_thickness)

    if len(poly) >= 3 and point_in_polygon(x, y, poly):
        return eval_plane(plane, x, y)

    if len(poly) >= 2:
        bx, by, edge_i, t, _ = nearest_point_on_polygon_boundary(x, y, poly)
        ax, ay = poly[edge_i]
        bxe, bye = poly[(edge_i + 1) % len(poly)]

        def corner_z(cx, cy):
            for (sx, sy, sz) in sse_pts:
                if math.sqrt((sx - cx) ** 2 + (sy - cy) ** 2) < CORNER_TOL:
                    return sse_top_z_to_src_face(sz, src_face, src_thickness)
            return eval_plane(plane, cx, cy)

        return corner_z(ax, ay) + t * (corner_z(bxe, bye) - corner_z(ax, ay))

    return eval_plane(plane, x, y)


# =============================================================================
# NEAREST SOURCE PLANE SELECTOR
# =============================================================================

def nearest_source_plane(target, source_planes):
    if len(source_planes) == 1:
        return source_planes[0]
    try:
        tbb = target.get_BoundingBox(None)
        tcx = (tbb.Min.X + tbb.Max.X) * 0.5
        tcy = (tbb.Min.Y + tbb.Max.Y) * 0.5
    except Exception:
        return source_planes[0]
    best, best_d = source_planes[0], 1e18
    for sp in source_planes:
        d = math.sqrt((sp["centroid_x"] - tcx) ** 2 + (sp["centroid_y"] - tcy) ** 2)
        if d < best_d:
            best_d, best = d, sp
    return best


# =============================================================================
# BUILD DRAW POINTS
# =============================================================================

def _dedupe_xyz(points, tol=CORNER_TOL):
    unique = []
    for pt in points:
        if not any(math.sqrt((pt.X - u.X) ** 2 + (pt.Y - u.Y) ** 2) < tol for u in unique):
            unique.append(pt)
    return unique


def build_draw_points(source, plane, src_face, tgt_face, offset_ft,
                      tgt_thickness, target):
    """
    Returns XYZ list for DrawPoint calls on the target.
    Z values here are desired TARGET TOP-FACE world Z at each XY.
    (DrawPoint will use flat datum Z only; Z stored for ModifySubElement math.)
    """
    src_thickness = get_thickness(source)
    tgt_poly = get_floor_boundary_corners(target)
    draw_pts = []

    def src_z_to_tgt_top(z_src_face):
        if tgt_face == "base":
            return z_src_face + offset_ft + tgt_thickness
        return z_src_face + offset_ft

    sse_pts = get_source_sse_vertices(source)
    for (sx, sy, sz) in sse_pts:
        if len(tgt_poly) < 3 or point_in_polygon(sx, sy, tgt_poly):
            z_src = sse_top_z_to_src_face(sz, src_face, src_thickness)
            draw_pts.append(XYZ(sx, sy, src_z_to_tgt_top(z_src)))

    for (cx, cy) in tgt_poly:
        z_src = get_source_face_z_at_xy(cx, cy, source, plane, src_face)
        draw_pts.append(XYZ(cx, cy, src_z_to_tgt_top(z_src)))

    return _dedupe_xyz(draw_pts)


# =============================================================================
# APPLY SLOPE
# =============================================================================

def apply_slope(target, source, plane, draw_pts, src_face, tgt_face,
                offset_ft, tgt_thickness):
    """
    Apply matched slope to target using SlabShapeEditor.

    v13 ModifySubElement formula
    ----------------------------
        flat_datum_Z = Level.Elevation + Height Offset From Level
        value = desired_world_Z - flat_datum_Z

    DrawPoint: XY split at flat datum Z only (do not pass desired slope Z).
    """
    sse = get_sse(target)
    if sse is None:
        raise Exception("No SlabShapeEditor on element.")

    if not hasattr(sse, "ModifySubElement"):
        raise Exception("ModifySubElement not available on this element/build.")

    if not sse.IsEnabled:
        sse.Enable()

    sse.ResetSlabShape()
    doc.Regenerate()

    sse = get_sse(target)
    if sse is None:
        raise Exception("SlabShapeEditor lost after ResetSlabShape.")

    flat_datum_z = get_flat_datum_z(target, sse)

    for pt in draw_pts:
        try:
            sse.DrawPoint(XYZ(pt.X, pt.Y, flat_datum_z))
        except Exception:
            pass

    doc.Regenerate()

    sse = get_sse(target)
    if sse is None:
        raise Exception("SlabShapeEditor lost after DrawPoint.")

    def find_desired_world_z(vx, vy):
        for pt in draw_pts:
            if math.sqrt((pt.X - vx) ** 2 + (pt.Y - vy) ** 2) < CORNER_TOL:
                return pt.Z
        z_src = get_source_face_z_at_xy(vx, vy, source, plane, src_face)
        if tgt_face == "base":
            return z_src + offset_ft + tgt_thickness
        return z_src + offset_ft

    for v in list(sse.SlabShapeVertices):
        vx, vy = v.Position.X, v.Position.Y
        desired_z = find_desired_world_z(vx, vy)
        value = desired_z - flat_datum_z
        try:
            sse.ModifySubElement(v, value)
        except Exception:
            pass


# =============================================================================
# MAIN
# =============================================================================

def main():

    ok = forms.alert(
        "MATCH SLOPE  v13\n"
        "===========================================\n\n"
        "STEP 1  Select TARGET floor(s)\n"
        "        Floors that RECEIVE the slope\n"
        "        Ctrl+click multiple  >>  Finish\n\n"
        "STEP 2  Select SOURCE floor(s)\n"
        "        Floors whose slope is COPIED\n"
        "        Ctrl+click multiple  >>  Finish\n\n"
        "STEP 3  Set options and apply\n"
        "===========================================",
        ok=True, cancel=True,
        title="Match Slope"
    )
    if not ok:
        sys.exit()

    try:
        t_refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            FloorFilter(),
            "STEP 1  >>  Select TARGET floor(s)  [Ctrl = multi-select  |  Finish when done]"
        )
    except OperationCanceledException:
        sys.exit()

    if not t_refs:
        forms.alert("No target floors selected.", exitscript=True)

    targets = [doc.GetElement(r.ElementId) for r in t_refs]
    targets = [e for e in targets if is_floor_like(e)]
    if not targets:
        forms.alert("Selected elements are not floors/roofs/ceilings.", exitscript=True)

    forms.alert(
        "Targets selected: {}\n\n"
        "Now select SOURCE floor(s)\n"
        "(the already-sloped reference floors)\n\n"
        "Ctrl+click multiple  >>  Finish".format(len(targets)),
        ok=True,
        title="Match Slope  -  Step 2"
    )

    try:
        s_refs = uidoc.Selection.PickObjects(
            ObjectType.Element,
            FloorFilter(),
            "STEP 2  >>  Select SOURCE floor(s)  [Ctrl = multi-select  |  Finish when done]"
        )
    except OperationCanceledException:
        sys.exit()

    if not s_refs:
        forms.alert("No source floors selected.", exitscript=True)

    sources = [doc.GetElement(r.ElementId) for r in s_refs]
    sources = [e for e in sources if is_floor_like(e)]
    if not sources:
        forms.alert("Source elements are not floors/roofs/ceilings.", exitscript=True)

    src_ids = set(get_element_id_value(s.Id) for s in sources)
    targets = [t for t in targets if get_element_id_value(t.Id) not in src_ids]
    if not targets:
        forms.alert(
            "All targets were also selected as sources. "
            "Please use different elements.",
            exitscript=True
        )

    method = forms.CommandSwitchWindow.show(
        ["Top to Top", "Top to Base", "Base to Top", "Base to Base"],
        message=(
            "STEP 3  >>  Match Method\n"
            "===================================================\n"
            " Top  to Top    SOURCE top face   aligns  TARGET top face\n"
            " Top  to Base   SOURCE base face  aligns  TARGET top face\n"
            " Base to Top    SOURCE top face   aligns  TARGET base face\n"
            " Base to Base   SOURCE base face  aligns  TARGET base face\n"
            "===================================================\n"
            " Slab on slab        ->  Top to Top\n"
            " Foundation to slab  ->  Top to Base"
        )
    )
    if not method:
        script.exit()

    src_face, tgt_face = {
        "Top to Top": ("top", "top"),
        "Top to Base": ("base", "top"),
        "Base to Top": ("top", "base"),
        "Base to Base": ("base", "base"),
    }[method]

    raw = forms.ask_for_string(
        default="0",
        prompt=(
            "Elevation Offset  (mm)\n\n"
            "  0    =  target face sits exactly on source face plane\n"
            " +ve   =  raise target above source\n"
            " -ve   =  lower target below source\n\n"
            "Example:  50  means target is 50 mm above the source slope"
        ),
        title="Match Slope  -  Elevation Offset (mm)"
    )
    if raw is None:
        script.exit()
    try:
        offset_mm = float(raw)
    except Exception:
        offset_mm = 0.0
    offset_ft = offset_mm * MM_TO_FT

    source_planes = []
    bad_sources = []

    for src in sources:
        plane = fit_plane(src, src_face)
        if plane is None:
            bad_sources.append(element_label(src))
            continue
        plane["source_el"] = src
        source_planes.append(plane)

    if not source_planes:
        forms.alert(
            "Could not read slope from any source floor.\n\n"
            "Make sure sources have been sloped using\n"
            "Modify Sub Elements (not slope arrow).",
            exitscript=True
        )

    if bad_sources:
        forms.alert(
            "Warning: could not read {} source(s):\n{}".format(
                len(bad_sources), "\n".join(bad_sources))
        )

    info_lines = ["  Source {}: {}".format(i + 1, slope_label(sp))
                  for i, sp in enumerate(source_planes)]

    # Optional datum diagnostic on first target
    try:
        t0 = targets[0]
        sse0 = get_sse(t0)
        datum_z = get_flat_datum_z(t0, sse0)
        vert_z = read_flat_vertex_z(sse0) if sse0 else None
        if vert_z is not None:
            delta_mm = feet_to_mm(vert_z - datum_z)
            info_lines.append(
                "  Datum check (target 1): vertex - datum = {:.0f} mm".format(delta_mm)
            )
    except Exception:
        pass

    ok = forms.alert(
        "Confirm and Apply\n"
        "=====================================\n"
        "{}\n"
        "Method   :  {}\n"
        "Offset   :  {} mm\n"
        "Targets  :  {} floor(s)\n"
        "=====================================\n"
        "Click OK to apply.".format(
            "\n".join(info_lines), method, int(offset_mm), len(targets)
        ),
        ok=True, cancel=True,
        title="Match Slope  -  Confirm"
    )
    if not ok:
        sys.exit()

    applied = 0
    skipped = []

    with Transaction(doc, "Match Slope v13") as t:
        t.Start()

        for tgt in targets:
            lbl = element_label(tgt)
            try:
                sp = nearest_source_plane(tgt, source_planes)
                source = sp["source_el"]
                plane = sp
                tgt_thick = get_thickness(tgt) if tgt_face == "base" else 0.0

                draw_pts = build_draw_points(
                    source, plane, src_face, tgt_face,
                    offset_ft, tgt_thick, tgt
                )

                apply_slope(
                    tgt, source, plane, draw_pts,
                    src_face, tgt_face, offset_ft, tgt_thick
                )
                applied += 1

            except Exception as ex:
                skipped.append("{}\n    {}".format(lbl, str(ex)))

        t.Commit()

    msg = (
        "Match Slope Complete!  (v13)\n"
        "=====================================\n"
        "Applied  :  {} element(s)\n"
        "Method   :  {}\n"
        "Offset   :  {} mm"
    ).format(applied, method, int(offset_mm))

    if skipped:
        msg += "\n\nFailed ({}):\n".format(len(skipped))
        msg += "\n".join("  * " + s for s in skipped)

    forms.alert(msg, title="Match Slope  -  Done")


# =============================================================================
if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        forms.alert(
            "Unexpected error:\n{}\n\n{}".format(str(e), traceback.format_exc()),
            title="Match Slope Error"
        )