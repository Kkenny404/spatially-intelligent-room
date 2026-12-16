"""
geometry.py — small 2D helpers for furniture frames (standard library only).

An object has a position (x, y) on the floor and a yaw in degrees. Its local x is its forward
direction, local y its right; the same convention as _rot_part() in ue_room.py.
Rotations by multiples of 90 degrees are exact, so axis-aligned layouts give exact coordinates
(walk.py's grid must match walkmap.py cell for cell).
"""
import math

_EXACT = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def rot(yaw):
    """(cos, sin) of yaw in degrees; exact for multiples of 90."""
    q = yaw % 360
    if q in _EXACT:
        return _EXACT[q]
    return math.cos(math.radians(yaw)), math.sin(math.radians(yaw))


def axis_aligned(yaw):
    return yaw % 90 == 0


def to_world(pos, yaw, local):
    """A point in the object's frame -> room (x, y)."""
    c, s = rot(yaw)
    return pos[0] + local[0] * c + local[1] * -s, pos[1] + local[0] * s + local[1] * c


def to_local(pos, yaw, p):
    """A room point (x, y) -> the object's frame."""
    c, s = rot(yaw)
    dx, dy = p[0] - pos[0], p[1] - pos[1]
    return dx * c + dy * s, -dx * s + dy * c


def rect_world(pos, yaw, lx0, lx1, ly0, ly1):
    """Axis-aligned bounding box (x0, x1, y0, y1) in the room of a rectangle given in the object's frame."""
    pts = [to_world(pos, yaw, (a, b)) for a in (lx0, lx1) for b in (ly0, ly1)]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), max(xs), min(ys), max(ys)


def corners(pos, yaw, lx0, lx1, ly0, ly1):
    """The four room corners of a rectangle given in the object's frame (in order around it)."""
    return [to_world(pos, yaw, p) for p in ((lx0, ly0), (lx1, ly0), (lx1, ly1), (lx0, ly1))]


def rects_overlap(a, b, eps=1e-6):
    """Open overlap of two (x0, x1, y0, y1) boxes: touching edges do not count."""
    return a[0] < b[1] - eps and b[0] < a[1] - eps and a[2] < b[3] - eps and b[2] < a[3] - eps


def overlap_area(a, b):
    w = min(a[1], b[1]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[2], b[2])
    return max(w, 0.0) * max(h, 0.0)


def point_in_rect(p, r, eps=1e-6):
    return r[0] - eps <= p[0] <= r[1] + eps and r[2] - eps <= p[1] <= r[3] + eps


def _project(poly, axis):
    d = [p[0] * axis[0] + p[1] * axis[1] for p in poly]
    return min(d), max(d)


def polys_overlap(a, b, eps=1e-6):
    """Separating-axis test for two convex polygons (lists of (x, y)); touching does not count."""
    for poly in (a, b):
        n = len(poly)
        for i in range(n):
            p, q = poly[i], poly[(i + 1) % n]
            axis = (q[1] - p[1], p[0] - q[0])
            length = math.hypot(*axis)
            if length == 0:
                continue
            axis = (axis[0] / length, axis[1] / length)
            a0, a1 = _project(a, axis)
            b0, b1 = _project(b, axis)
            if a1 <= b0 + eps or b1 <= a0 + eps:
                return False
    return True


def poly_inside_rect(poly, r, eps=1e-6):
    return all(point_in_rect(p, r, eps) for p in poly)


def poly_contains_point(poly, p, eps=1e-6):
    """A point inside a convex polygon (corners in order), edges included."""
    sign = 0
    n = len(poly)
    for i in range(n):
        a, b = poly[i], poly[(i + 1) % n]
        cross = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
        length = math.hypot(b[0] - a[0], b[1] - a[1]) or 1.0
        if abs(cross) / length <= eps:
            continue
        s = 1 if cross > 0 else -1
        if sign and s != sign:
            return False
        sign = s
    return True


def rect_in_poly(cx, cy, yaw, hx, hy, poly, eps=1e-6):
    """A (possibly rotated) rectangle with centre (cx, cy) inside a convex polygon."""
    return all(poly_contains_point(poly, p, eps) for p in corners((cx, cy), yaw, -hx, hx, -hy, hy))
