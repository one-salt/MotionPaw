"""Unmirrored pixel coordinates, anatomical left first, shoulder/elbow/wrist."""

from math import dist, isfinite

from .core import Pose


class Keypoints:
    def __init__(self, config):
        self.cfg = config

    def infer(self, frame, now):
        def invalid(reason):
            return Pose(frame, now, "INVALID", error=reason)

        if len(frame.people) != 1:
            return invalid("multiple_people" if frame.people else "target_lost")
        points = frame.people[0]
        if len(points) != 6 or any(
            len(p) != 3
            or not all(isfinite(x) for x in p)
            or not (
                0 <= p[0] < frame.width
                and 0 <= p[1] < frame.height
                and self.cfg["visibility"] <= p[2] <= 1
            )
            for p in points
        ):
            return invalid("keypoints")
        ls, le, lw, rs, re, rw = [p[:2] for p in points]
        span = dist(ls, rs)
        if span < self.cfg["shoulder_ratio"] * frame.width:
            return invalid("too_small")
        center = tuple((a + b) / 2 for a, b in zip(ls, rs))

        def arm(s, e, w, sign):
            if s[1] - w[1] >= 0.4 * span:
                return "up"
            if w[1] - s[1] >= 0.55 * span:
                return "down"
            if (
                max(abs(e[1] - s[1]), abs(w[1] - s[1])) <= 0.35 * span
                and (w[0] - s[0]) * sign >= 0.9 * span
                and (e[0] - s[0]) * (e[0] - w[0]) <= 0
            ):
                return "out"
            return "?"

        pair = arm(ls, le, lw, 1), arm(rs, re, rw, -1)
        gesture = {
            ("up", "up"): "STOP",
            ("out", "out"): "FORWARD",
            ("out", "down"): "LEFT",
            ("down", "out"): "RIGHT",
            ("down", "down"): "NEUTRAL",
            ("up", "down"): "BACKWARD",
            ("down", "up"): "BACKWARD",
        }.get(pair, "UNKNOWN")
        return Pose(frame, now, gesture, center, span)


def discontinuous(previous, pose, config):
    return (
        dist(previous.center, pose.center) > config["jump_widths"] * previous.span
        or max(previous.span, pose.span) > min(previous.span, pose.span) * config["scale_ratio"]
    )
