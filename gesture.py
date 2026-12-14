"""Mouse circle-gesture detection (hold right button, draw a circle).

Pure geometry on the recorded mouse-move points between button
down and button up. A gesture counts as a circle when it is:

* big and long enough (not a click jitter),
* roughly round (bounding box not a thin line),
* closed (ends near where it started),
* travelled consistently around a centre (~one full turn), and
* not back-and-forth scribble (radius from centre stays sane).

The hook never swallows mouse events: apps still receive the
right-drag exactly as before. Only the release completes the
gesture and toggles the mute.
"""

from __future__ import annotations

import math

MIN_POINTS = 12
MIN_PATH_PX = 140.0
MIN_BBOX_PX = 36.0
MIN_TURN_RAD = 4.8        # ~275 degrees around the centre
MAX_TURN_RAD = 9.5        # ~1.5 turns; more is scribble
MIN_DIRECTION_RATIO = 0.8  # |signed turn| / total |turn|
MAX_RADIUS_CV = 0.45      # std/mean of distance from centre


def is_circle_gesture(points: list[tuple[int, int]]) -> bool:
    """points: [(x, y), ...] sampled while the button was held."""
    if len(points) < MIN_POINTS:
        return False
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    width = max(xs) - min(xs)
    height = max(ys) - min(ys)
    if width < MIN_BBOX_PX or height < MIN_BBOX_PX:
        return False
    aspect = width / max(height, 1)
    if aspect < 0.5 or aspect > 2.0:
        return False

    path = sum(
        math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1])
        for i in range(1, len(points))
    )
    if path < MIN_PATH_PX:
        return False

    # Closed loop: ends near the start, relative to the size drawn.
    closure = math.hypot(points[-1][0] - points[0][0], points[-1][1] - points[0][1])
    if closure > 0.3 * max(width, height):
        return False

    cx = sum(xs) / len(xs)
    cy = sum(ys) / len(ys)
    radii = [math.hypot(x - cx, y - cy) for x, y in points]
    mean_r = sum(radii) / len(radii)
    if mean_r < 10:
        return False
    var = sum((r - mean_r) ** 2 for r in radii) / len(radii)
    if math.sqrt(var) / mean_r > MAX_RADIUS_CV:
        return False

    # Net rotation around the centroid, unwrapped.
    total_signed = 0.0
    total_abs = 0.0
    prev_angle = math.atan2(points[0][1] - cy, points[0][0] - cx)
    for x, y in points[1:]:
        angle = math.atan2(y - cy, x - cx)
        delta = angle - prev_angle
        while delta > math.pi:
            delta -= 2 * math.pi
        while delta < -math.pi:
            delta += 2 * math.pi
        total_signed += delta
        total_abs += abs(delta)
        prev_angle = angle
    if total_abs < MIN_TURN_RAD or total_abs > MAX_TURN_RAD:
        return False
    if total_abs == 0 or abs(total_signed) / total_abs < MIN_DIRECTION_RATIO:
        return False
    return True
