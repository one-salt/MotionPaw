"""Draw original test subjects. The recognizer receives decoded pixels only."""

from math import cos, radians, sin

import cv2 as cv
import numpy as np

from motionpaw.core import ROOT

# Degrees measured outward from the hanging arm. Anatomical left appears at right.
ANGLES = {
    "NEUTRAL": (9, 9),
    "FORWARD": (90, 90),
    "LEFT": (90, 9),
    "RIGHT": (9, 90),
    "STOP": (132, 132),
    "UNKNOWN": (45, 45),
}


def render(arms, dx=0, dy=0, scale=1.0, phase=0.0, occlude=False):
    canvas = np.zeros((480, 640, 3), np.uint8)
    canvas[:] = np.linspace([232, 239, 242], [198, 211, 217], 480)[:, None, :]
    for x in [40, 160, 280, 400, 520]:
        cv.line(canvas, (x, 0), (x, 430), (193, 208, 213), 2)
    cv.rectangle(canvas, (0, 420), (640, 480), (175, 193, 201), -1)
    cv.rectangle(canvas, (0, 414), (640, 422), (241, 245, 246), -1)

    def xy(x, y):
        return round(320 + dx + scale * x), round(178 + dy + scale * y)

    def poly(pts, col):
        cv.fillPoly(canvas, [np.array([xy(x, y) for x, y in pts])], col, cv.LINE_AA)

    def oval(x, y, w, h, col):
        cv.ellipse(
            canvas, xy(x, y), (round(w * scale), round(h * scale)), 0, 0, 360, col, -1, cv.LINE_AA
        )

    def stroke(a, b, w, col):
        cv.line(canvas, xy(*a), xy(*b), col, max(1, round(w * scale)), cv.LINE_AA)

    skin = (101, 156, 207)
    light = (135, 186, 231)
    shade = (75, 119, 183)
    hair = (32, 34, 43)
    shirt = (108, 75, 36)
    dark = (77, 49, 24)
    bright = (136, 96, 48)
    pants = (57, 55, 54)
    # Draw the legs and separate moving upper arm, sleeve, forearm and palm segments.
    for side in (1, -1):
        stroke((27 * side, 145), (40 * side, 303), 52, pants)
        stroke((40 * side, 303), (50 * side, 427), 40, pants)
        stroke((45 * side, 161), (54 * side, 300), 5, (70, 68, 66))
    oval(0, 155, 55, 42, pants)
    for side, angle in zip((1, -1), arms):
        a = radians(angle + phase)

        def joint(d):
            return (side * (54 + d * sin(a)), d * cos(a))

        stroke(joint(0), joint(75), 31, shade)
        stroke(joint(0), joint(75), 27, skin)
        stroke(joint(73), joint(144), 22, skin)
        stroke(joint(74), joint(127), 12, light)
        stroke(joint(140), joint(160), 16, skin)
        stroke(joint(151), joint(178), 12, skin)
        stroke(joint(0), joint(39), 42, shirt)
        stroke(joint(0), joint(38), 30, bright)
        stroke(joint(40), joint(47), 36, shirt)
    poly(
        [
            (-20, -21),
            (-57, -18),
            (-66, 15),
            (-50, 79),
            (-57, 154),
            (56, 154),
            (49, 80),
            (65, 10),
            (55, -18),
            (20, -21),
        ],
        shirt,
    )
    poly([(-57, -14), (-35, 90), (-54, 153), (-50, 80), (-66, 6)], dark)
    poly([(51, 15), (35, 112), (-24, 133), (41, 130), (52, 148), (48, 78)], dark)
    stroke((-18, 0), (-9, 108), 3, bright)
    oval(0, -16, 28, 22, dark)
    oval(0, -20, 22, 20, shade)
    stroke((0, -45), (0, -20), 38, shade)
    oval(0, -67, 35, 46, hair)
    for side in (-1, 1):
        oval(31 * side, -59, 5, 10, skin)
    oval(0, -61, 30, 39, skin)
    oval(-4, -63, 25, 33, light)
    poly(
        [
            (-32, -61),
            (-35, -87),
            (-22, -106),
            (19, -109),
            (34, -91),
            (30, -61),
            (20, -86),
            (-19, -78),
            (-26, -83),
        ],
        hair,
    )
    for side in (-1, 1):
        stroke((8 * side, -66), (20 * side, -68), 3, hair)
        oval(13 * side, -61, 4, 2, hair)
    stroke((0, -60), (-2, -49), 2, skin)
    stroke((-6, -40), (6, -40), 2, shade)
    if occlude:
        cv.rectangle(canvas, xy(136, -40), xy(250, 94), (173, 183, 181), -1)
    return canvas


def write(path, images, fps=12):
    w = cv.VideoWriter(str(path), cv.VideoWriter_fourcc(*"MJPG"), fps, (640, 480))
    if not w.isOpened():
        raise OSError(path)
    try:
        for img in images:
            w.write(img)
    finally:
        w.release()


def sequence():
    before = np.array(ANGLES["NEUTRAL"])
    n = 0
    for name, count in [
        ("NEUTRAL", 58),
        ("FORWARD", 16),
        ("NEUTRAL", 34),
        ("LEFT", 16),
        ("NEUTRAL", 34),
        ("RIGHT", 16),
        ("NEUTRAL", 27),
        ("STOP", 14),
        ("NEUTRAL", 24),
    ]:
        after = np.array(ANGLES[name])
        for i in range(count):
            n += 1
            frac = min(1, (i + 1) / 4)
            yield render(
                before * (1 - frac) + after * frac,
                dx=round(35 * sin(n / 25)),
                dy=round(3 * cos(n / 4)),
                phase=sin(n / 2) * 1.5,
            )
        before = after


if __name__ == "__main__":
    write(ROOT / "samples" / "benchmark.avi", sequence())
