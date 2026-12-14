"""Circle-gesture detection tests on synthetic mouse paths."""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from gesture import is_circle_gesture  # noqa: E402


def circle(cx=500, cy=400, r=120, turns=1.0, n=40):
    pts = []
    for i in range(n + 1):
        a = 2 * math.pi * turns * i / n
        pts.append((round(cx + r * math.cos(a)), round(cy + r * math.sin(a))))
    return pts


def ellipse(cx=500, cy=400, rx=160, ry=90, n=40):
    pts = []
    for i in range(n + 1):
        a = 2 * math.pi * i / n
        pts.append((round(cx + rx * math.cos(a)), round(cy + ry * math.sin(a))))
    return pts


class TestCircleGesture(unittest.TestCase):
    def test_full_circle_clockwise(self):
        self.assertTrue(is_circle_gesture(circle()))

    def test_full_circle_counterclockwise(self):
        pts = [(x, 800 - y) for x, y in circle()]  # mirror -> opposite winding
        self.assertTrue(is_circle_gesture(pts))

    def test_ellipse_counts(self):
        self.assertTrue(is_circle_gesture(ellipse()))

    def test_partial_arc_rejected(self):
        self.assertFalse(is_circle_gesture(circle(turns=0.4)))

    def test_straight_drag_rejected(self):
        pts = [(100 + i * 10, 300) for i in range(40)]
        self.assertFalse(is_circle_gesture(pts))

    def test_click_jitter_rejected(self):
        pts = [(100, 100), (102, 101), (101, 102), (103, 100)] * 5
        self.assertFalse(is_circle_gesture(pts))

    def test_open_circle_rejected(self):
        pts = circle()
        pts[-1] = (pts[-1][0] + 150, pts[-1][1])  # ends far from start
        self.assertFalse(is_circle_gesture(pts))

    def test_zigzag_scribble_rejected(self):
        pts = []
        for i in range(41):
            x = 200 + i * 8
            y = 300 + (120 if i % 2 else 0)
            pts.append((x, y))
        self.assertFalse(is_circle_gesture(pts))

    def test_tiny_circle_rejected(self):
        self.assertFalse(is_circle_gesture(circle(r=12)))

    def test_too_few_points(self):
        self.assertFalse(is_circle_gesture(circle()[:5]))


if __name__ == "__main__":
    unittest.main()
