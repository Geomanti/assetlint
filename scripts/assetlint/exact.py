"""Exact 2D predicates with a floating-point filter.

The overlap question is "do these two triangles share interior area", and the
answer must be the same as an exact rational computation. Near-miss cases are
not hypothetical: shared edges, T-junctions, collinear runs and meshes authored
at a 2^-12 grid all put the float answer within a rounding error of zero.

Orientation and separating-axis filters run in floats with an error bound derived
from the magnitudes they sum. Inside that bound, at underflow, or at overflow,
they recompute in `Fraction`, which represents every finite double exactly.
The final overlap area and verdict are always rational: float-clipped polygons
do not carry a usable error bound from intersection construction.

The filter is what makes the exact kernel affordable: at 100k triangles the
Fraction path runs on a handful of pairs, not on all of them.
"""
from __future__ import annotations

import math
import sys
from fractions import Fraction

# Shewchuk's ccwerrboundA for the 2x2 determinant is ~3.33e-16 * magnitude.
# 32 * 2^-53 = 3.55e-15 is a conservative constant for the sums computed below.
ERROR_FACTOR = 3.6e-15
TINY = 1e-300


def _orient_float(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def orient_sign(ax, ay, bx, by, cx, cy) -> int:
    """Sign of the triangle (a, b, c): 1 counter-clockwise, -1 clockwise, 0 collinear — exactly."""
    det = _orient_float(ax, ay, bx, by, cx, cy)
    mag = abs((bx - ax) * (cy - ay)) + abs((by - ay) * (cx - ax))
    # Zero or non-finite float magnitude is inconclusive: products can
    # underflow to zero or overflow to NaN while the exact determinant is not.
    if (mag != 0.0 and math.isfinite(det) and math.isfinite(mag)
            and abs(det) > ERROR_FACTOR * mag + TINY):
        return 1 if det > 0 else -1
    fax, fay = Fraction(ax), Fraction(ay)
    fbx, fby = Fraction(bx), Fraction(by)
    fcx, fcy = Fraction(cx), Fraction(cy)
    exact = (fbx - fax) * (fcy - fay) - (fby - fay) * (fcx - fax)
    return (exact > 0) - (exact < 0)


def _exact_clip_area2(triangle_a, triangle_b):
    """Exact area2 (twice the area) of the intersection of two triangles, as a Fraction."""
    def frac_point(p):
        return (Fraction(p[0]), Fraction(p[1]))

    a = [frac_point(p) for p in triangle_a]
    b = [frac_point(p) for p in triangle_b]

    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    # orient the clip triangle counter-clockwise; a collinear clip triangle has no interior
    sign = orient(b[0], b[1], b[2])
    if sign == 0:
        return Fraction(0)
    if sign < 0:
        b = [b[0], b[2], b[1]]

    out = list(a)
    for i in range(3):
        if not out:
            return Fraction(0)
        p, q = b[i], b[(i + 1) % 3]
        source, out = out, []
        prev = source[-1]
        prev_side = orient(p, q, prev)
        for point in source:
            side = orient(p, q, point)
            if side >= 0:
                if prev_side < 0:
                    t = prev_side / (prev_side - side)
                    out.append((prev[0] + (point[0] - prev[0]) * t,
                                prev[1] + (point[1] - prev[1]) * t))
                out.append(point)
            elif prev_side >= 0:
                t = prev_side / (prev_side - side)
                out.append((prev[0] + (point[0] - prev[0]) * t,
                            prev[1] + (point[1] - prev[1]) * t))
            prev, prev_side = point, side
    if len(out) < 3:
        return Fraction(0)
    total = Fraction(0)
    for i in range(len(out)):
        x1, y1 = out[i]
        x2, y2 = out[(i + 1) % len(out)]
        total += x1 * y2 - x2 * y1
    # The clipped polygon follows the subject triangle's winding; area is its
    # magnitude, not its signed shoelace sum.
    return abs(total)


def triangles_overlap(triangle_a, triangle_b) -> bool:
    """True when the two triangles share interior area.

    `triangle_a` and `triangle_b` are `((x, y), (x, y), (x, y))` in the accessor's
    own coordinate space. A shared edge, a shared vertex, or a T-junction where one
    triangle's vertex sits on the other's edge all return False: the intersection
    has zero area, and zero-area contact is not an overlap.
    """
    # The float separating-axis filter lives in `separated_fast` / the broad
    # phase.  Once a pair reaches this predicate, rational clipping is the only
    # verdict: a float-clipped polygon carries rounding from intersection as
    # well as from the final shoelace sum, so its area alone cannot bound error.
    return _exact_clip_area2(triangle_a, triangle_b) > 0


def separated_fast(triangle_a, triangle_b) -> bool:
    """Cheap separating-axis test: True only when an edge line keeps the triangles apart.

    The side to test against is the one the edge's own triangle does NOT occupy:
    two overlapping triangles routinely sit on the same side of a shared edge
    line, and treating that as separation is exactly the false negative this
    function must not produce. Pairs it cannot settle fall through to the
    clipped-area test.
    """
    a0, a1, a2 = triangle_a
    b0, b1, b2 = triangle_b
    for p, q, third, others in ((a0, a1, a2, (b0, b1, b2)),
                                (a1, a2, a0, (b0, b1, b2)),
                                (a2, a0, a1, (b0, b1, b2)),
                                (b0, b1, b2, (a0, a1, a2)),
                                (b1, b2, b0, (a0, a1, a2)),
                                (b2, b0, b1, (a0, a1, a2))):
        own_sign = orient_sign(p[0], p[1], q[0], q[1], third[0], third[1])
        if own_sign == 0:
            continue
        apart = True
        for vx, vy in others:
            side_sign = orient_sign(p[0], p[1], q[0], q[1], vx, vy)
            # Contact (zero) is not separation.  orient_sign performs the
            # bounded float test and exact underflow/overflow/near-zero fallback.
            if own_sign > 0:
                if side_sign >= 0:
                    apart = False
                    break
            else:
                if side_sign <= 0:
                    apart = False
                    break
        if apart:
            return True
    return False


def exact_triangles_overlap(triangle_a, triangle_b) -> bool:
    """The reference predicate: always rational, never filtered.

    The kernel uses `triangles_overlap`; the test oracle uses this one, so a
    mistake in the float filter cannot hide behind the same filter.
    """
    return _exact_clip_area2(triangle_a, triangle_b) > 0


def exact_overlap_area2(triangle_a, triangle_b) -> Fraction:
    return _exact_clip_area2(triangle_a, triangle_b)


def area2_to_float(area2: Fraction) -> float:
    """Nearest float, retaining a nonzero marker when positive area underflows."""
    try:
        value = float(area2)
    except OverflowError:
        return math.inf if area2 > 0 else 0.0
    if area2 > 0 and value == 0.0:
        return sys.float_info.min
    return value


def overlap_area2(triangle_a, triangle_b) -> float:
    """Twice the overlap area, for reporting. Exact predicate, float magnitude."""
    return area2_to_float(_exact_clip_area2(triangle_a, triangle_b))


# -- segment distance, for padding ---------------------------------------

def _point_segment_distance2_float(p, a, b) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 == 0.0:
        return (px - ax) ** 2 + (py - ay) ** 2
    t = ((px - ax) * dx + (py - ay) * dy) / length2
    if t <= 0.0:
        return (px - ax) ** 2 + (py - ay) ** 2
    if t >= 1.0:
        return (px - bx) ** 2 + (py - by) ** 2
    cx, cy = ax + t * dx, ay + t * dy
    return (px - cx) ** 2 + (py - cy) ** 2


def _segments_cross_float(a, b, c, d) -> bool:
    o1 = _orient_float(a[0], a[1], b[0], b[1], c[0], c[1])
    o2 = _orient_float(a[0], a[1], b[0], b[1], d[0], d[1])
    o3 = _orient_float(c[0], c[1], d[0], d[1], a[0], a[1])
    o4 = _orient_float(c[0], c[1], d[0], d[1], b[0], b[1])
    return (o1 > 0) != (o2 > 0) and (o3 > 0) != (o4 > 0) and o1 != 0 and o2 != 0 and o3 != 0 and o4 != 0


def segment_distance2(a, b, c, d) -> float:
    """Squared distance between segment ab and segment cd."""
    if _segments_cross_float(a, b, c, d):
        return 0.0
    return min(_point_segment_distance2_float(a, c, d),
               _point_segment_distance2_float(b, c, d),
               _point_segment_distance2_float(c, a, b),
               _point_segment_distance2_float(d, a, b))


def _exact_point_segment_distance2(p, a, b) -> Fraction:
    px, py = Fraction(p[0]), Fraction(p[1])
    ax, ay = Fraction(a[0]), Fraction(a[1])
    bx, by = Fraction(b[0]), Fraction(b[1])
    dx, dy = bx - ax, by - ay
    dot = (px - ax) * dx + (py - ay) * dy
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return (px - ax) ** 2 + (py - ay) ** 2
    if dot <= 0:
        return (px - ax) ** 2 + (py - ay) ** 2
    if dot >= length2:
        return (px - bx) ** 2 + (py - by) ** 2
    cross = (bx - ax) * (py - ay) - (by - ay) * (px - ax)
    return cross * cross / length2


def segment_distance2_exact(a, b, c, d) -> Fraction:
    """Exact squared distance — used only when the float value sits on a threshold."""
    def orient(p, q, r):
        return (Fraction(q[0]) - Fraction(p[0])) * (Fraction(r[1]) - Fraction(p[1])) \
            - (Fraction(q[1]) - Fraction(p[1])) * (Fraction(r[0]) - Fraction(p[0]))

    o1, o2 = orient(a, b, c), orient(a, b, d)
    o3, o4 = orient(c, d, a), orient(c, d, b)
    if ((o1 > 0) != (o2 > 0)) and ((o3 > 0) != (o4 > 0)) and 0 not in (o1, o2, o3, o4):
        return Fraction(0)
    return min(_exact_point_segment_distance2(a, c, d),
               _exact_point_segment_distance2(b, c, d),
               _exact_point_segment_distance2(c, a, b),
               _exact_point_segment_distance2(d, a, b))
