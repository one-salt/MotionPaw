"""Sticky single-person target choice and conservative framing for the pan/tilt preview."""

import math
from dataclasses import dataclass
from math import dist


@dataclass(frozen=True)
class Target:
    anchor: tuple[float, float]
    center: tuple[float, float]
    span: float
    box: tuple[float, float, float, float]
    source: str
    hands: int = 0


def candidates(people, hands, faces, width, height, visibility=0.65):
    """Fuse detections into person candidates without linking unrelated people."""
    result = []
    assigned_faces = set()
    assigned_hands = set()
    for points in people:
        if len(points) != 6 or any(
            len(point) != 3 or not all(math.isfinite(value) for value in point)
            for point in points
        ):
            continue
        # Shoulders anchor a person in-frame. Elbows and wrists can be predicted
        # just outside the image, which is useful framing information when the
        # operator is still bringing both hands into view.
        if any(not visibility <= points[i][2] <= 1 for i in (0, 3)):
            continue
        shoulders = (points[0][:2], points[3][:2])
        anchor = ((shoulders[0][0] + shoulders[1][0]) / 2, (shoulders[0][1] + shoulders[1][1]) / 2)
        span = dist(*shoulders)
        if span < 8 or span > 1.5 * max(width, height):
            continue
        shoulder_inside = [
            0 <= x < width and 0 <= y < height for x, y in shoulders
        ]
        if not any(shoulder_inside):
            continue
        edge_margin = max(12, 0.35 * span)
        if any(
            not inside
            and (
                x < -edge_margin
                or x >= width + edge_margin
                or y < -edge_margin
                or y >= height + edge_margin
            )
            for (x, y), inside in zip(shoulders, shoulder_inside)
        ):
            continue
        xs = [shoulders[0][0], shoulders[1][0]]
        ys = [shoulders[0][1], shoulders[1][1]]
        wrist_count = 0
        for i, point in enumerate(points):
            if i in (0, 3) or not visibility <= point[2] <= 1:
                continue
            # Reject implausible extrapolations while retaining nearby points
            # beyond an image edge. These coordinates shift the framing box
            # inward so a visible limb does not get lost against the border.
            shoulder = points[0] if i in (1, 2) else points[3]
            if dist(point[:2], shoulder[:2]) > 3.0 * span:
                continue
            if not (-span <= point[0] <= width + span and -span <= point[1] <= height + span):
                continue
            xs.append(point[0])
            ys.append(point[1])
            wrist_count += i in (2, 5)
        if not wrist_count and not all(shoulder_inside):
            continue
        sources = ["上半身"]
        # Head detections associate only above and near the shoulders.
        face_choices = [
            (dist(anchor, face[0]), i, face)
            for i, face in enumerate(faces)
            if i not in assigned_faces
            and abs(face[0][0] - anchor[0]) < span
            and -2.4 * span < face[0][1] - anchor[1] < 0.35 * span
        ]
        if face_choices:
            _, i, face = min(face_choices)
            assigned_faces.add(i)
            fx, fy = face[0]
            fw, fh = face[1]
            xs += [fx - fw / 2, fx + fw / 2]
            ys += [fy - fh / 2, fy + fh / 2]
            sources.append("头脸")
        matched = []
        for i, hand in enumerate(hands):
            wrist = hand["points"][0][:2]
            if (
                i not in assigned_hands
                and abs(wrist[0] - anchor[0]) < 2.1 * span
                and -2.8 * span < wrist[1] - anchor[1] < 2.3 * span
            ):
                matched.append((dist(wrist, anchor), i, hand))
        for _, i, hand in sorted(matched)[:2]:
            assigned_hands.add(i)
            for x, y, _ in hand["points"]:
                xs.append(x)
                ys.append(y)
        if matched:
            sources.append("手部")
        margin = max(6, 0.18 * span)
        lo_x, hi_x = max(0, min(xs) - margin), min(width, max(xs) + margin)
        lo_y, hi_y = max(0, min(ys) - margin), min(height, max(ys) + margin)
        # Aim at the center of the head/shoulder/wrist envelope. A little extra
        # room above the hands and shoulders prevents the desired points hugging an edge.
        center = ((lo_x + hi_x) / 2, (lo_y + hi_y) / 2)
        result.append(
            Target(
                anchor,
                center,
                span,
                (lo_x, lo_y, hi_x, hi_y),
                "+".join(sources),
                min(2, len(matched)),
            )
        )
    if not result:
        # Expose independent head/hand candidates when a torso cannot be formed.
        for (x, y), (fw, fh) in faces:
            scale = max(fw, fh)
            result.append(
                Target(
                    (x, y),
                    (x, y + 0.35 * fh),
                    scale * 1.4,
                    (max(0, x - fw), max(0, y - fh), min(width, x + fw), min(height, y + fh)),
                    "头脸",
                )
            )
        pending = list(range(len(hands)))
        while pending:
            i = pending.pop(0)
            wrist = hands[i]["points"][0][:2]
            group = [i]
            if pending:
                j = min(pending, key=lambda k: dist(wrist, hands[k]["points"][0][:2]))
                other = hands[j]["points"][0][:2]
                hand_scale = max(hands[i]["scale"], hands[j]["scale"], 8)
                if dist(wrist, other) <= 4.5 * hand_scale:
                    group.append(j)
                    pending.remove(j)
            selected = [hands[k] for k in group]
            wrists = [h["points"][0][:2] for h in selected]
            xs = [x for hand in selected for x, y, _ in hand["points"]]
            ys = [y for hand in selected for x, y, _ in hand["points"]]
            span = max(8, dist(*wrists) if len(wrists) == 2 else selected[0]["scale"])
            box = (
                max(0, min(xs) - span * 0.18),
                max(0, min(ys) - span * 0.18),
                min(width, max(xs) + span * 0.18),
                min(height, max(ys) + span * 0.18),
            )
            result.append(
                Target(
                    ((wrists[0][0] + wrists[-1][0]) / 2, (wrists[0][1] + wrists[-1][1]) / 2),
                    ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2),
                    span,
                    box,
                    "双手" if len(group) == 2 else "手部",
                    len(group),
                )
            )
    return result


class TargetTracker:
    """Latch a chosen identity; ambiguous/lost targets freeze instead of switching."""

    def __init__(self):
        self.anchor = None
        self.span = 0
        self.locked = False
        self.lost = False
        self.pending_anchor = None
        self.pending_since = None

    def select(self, targets, point=None):
        if not targets:
            return None
        if point is not None:
            target = min(targets, key=lambda t: dist(t.anchor, point))
        elif len(targets) == 1:
            target = targets[0]
        else:
            return None
        self.anchor, self.span = target.anchor, target.span
        self.locked, self.lost = True, False
        return target

    def reset(self):
        self.anchor = None
        self.span = 0
        self.locked = False
        self.lost = False
        self.pending_anchor = None
        self.pending_since = None

    def update(self, targets, timestamp=0):
        if not targets:
            self.pending_anchor = self.pending_since = None
            self.lost = self.locked
            return None, "目标丢失" if self.locked else "等待目标"
        if not self.locked:
            if len(targets) != 1:
                self.pending_anchor = self.pending_since = None
                return None, "多人，请点选"
            target = targets[0]
            if self.pending_anchor is None or dist(target.anchor, self.pending_anchor) > max(
                40, target.span
            ):
                self.pending_anchor, self.pending_since = target.anchor, timestamp
            else:
                self.pending_anchor = target.anchor
            if timestamp - self.pending_since >= 500:
                self.anchor, self.span = target.anchor, target.span
                self.locked = True
                return target, "单人目标已锁定"
            return target, "正在确认单人"

        threshold = max(55, self.span * 1.45)
        matches = [t for t in targets if dist(t.anchor, self.anchor) < threshold]
        if len(matches) != 1:
            self.lost = True
            return None, "目标歧义，保持云台"
        target = matches[0]
        self.anchor, self.span = target.anchor, target.span
        self.lost = False
        return target, "已锁定"
