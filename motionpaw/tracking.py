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
            len(point) != 3 or not all(math.isfinite(value) for value in point) for point in points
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
        shoulder_inside = [0 <= x < width and 0 <= y < height for x, y in shoulders]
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
        framing_hands = []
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
            if i in (2, 5) and 0 <= point[0] < width and 0 <= point[1] < height:
                framing_hands.append(point[:2])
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
        face_center = None
        if face_choices:
            _, i, face = min(face_choices)
            assigned_faces.add(i)
            fx, fy = face[0]
            fw, fh = face[1]
            face_center = (fx, fy + 0.35 * fh)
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
                if 0 <= x < width and 0 <= y < height:
                    framing_hands.append((x, y))
        if matched:
            sources.append("手部")
        margin = max(6, 0.18 * span)
        lo_x, hi_x = max(0, min(xs) - margin), min(width, max(xs) + margin)
        lo_y, hi_y = max(0, min(ys) - margin), min(height, max(ys) + margin)
        # Aim at the center of the head/shoulder/wrist envelope. A little extra
        # room above the hands and shoulders prevents the desired points hugging an edge.
        center = ((lo_x + hi_x) / 2, (lo_y + hi_y) / 2)
        # Follow the highest-priority available feature. Keep the combined
        # envelope as the framing constraint so hands near an edge pull it in.
        if face_center:
            center = face_center
        elif matched:
            wrists = [hand["points"][0] for _, _, hand in sorted(matched)[:2]]
            center = (
                sum(p[0] for p in wrists) / len(wrists),
                sum(p[1] for p in wrists) / len(wrists),
            )
        if (face_center or matched) and framing_hands:
            # Only observed in-frame hands constrain a head target. Cropped
            # shoulders and extrapolated limbs must not drag it to a limit.
            hand_x = [p[0] for p in framing_hands]
            hand_y = [p[1] for p in framing_hands]
            center = (
                max(max(hand_x) - width * 0.40, min(min(hand_x) + width * 0.40, center[0])),
                max(max(hand_y) - height * 0.40, min(min(hand_y) + height * 0.40, center[1])),
            )
        result.append(
            Target(
                anchor,
                center,
                span,
                (lo_x, lo_y, hi_x, hi_y),
                "+".join(sorted(sources, key=lambda s: {"头脸": 0, "手部": 1, "上半身": 2}[s])),
                min(2, len(matched)),
            )
        )
    body_results = list(result)
    result = []
    # Preserve unmatched faces alongside independently detected bodies.
    for face_index, ((x, y), (fw, fh)) in enumerate(faces):
        if face_index in assigned_faces:
            continue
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
    # A face has priority over floating hands. Associate only nearby hands
    # with that face instead of presenting one person as several people.
    if result:
        fused = []
        for target in result:
            nearby = [
                hand
                for i, hand in enumerate(hands)
                if i not in assigned_hands
                and dist(hand["points"][0][:2], target.anchor) < max(70, target.span * 2.5)
            ][:2]
            if nearby:
                xs = [target.box[0], target.box[2]] + [
                    p[0] for hand in nearby for p in hand["points"]
                ]
                ys = [target.box[1], target.box[3]] + [
                    p[1] for hand in nearby for p in hand["points"]
                ]
                box = (
                    max(0, min(xs) - 8),
                    max(0, min(ys) - 8),
                    min(width, max(xs) + 8),
                    min(height, max(ys) + 8),
                )
                center = (
                    max(box[2] - width * 0.43, min(box[0] + width * 0.43, target.center[0])),
                    max(box[3] - height * 0.43, min(box[1] + height * 0.43, target.center[1])),
                )
                target = Target(
                    target.anchor, center, target.span, box, "头脸+手部", min(2, len(nearby))
                )
            fused.append(target)
        return body_results + fused
    if body_results:
        return body_results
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
        self.last_target = None
        self.last_seen = None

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
        self.last_target = target
        return target

    def reset(self):
        self.anchor = None
        self.span = 0
        self.locked = False
        self.lost = False
        self.pending_anchor = None
        self.pending_since = None
        self.last_target = None
        self.last_seen = None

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
                self.last_target, self.last_seen = target, timestamp
                return target, "单人目标已锁定"
            return target, "正在确认单人"

        threshold = max(55, self.span * 1.45)

        # A head-to-body or hand fallback changes the feature's anchor. Permit
        # spatially overlapping boxes during a short transition, while keeping
        # multiple matches ambiguous.
        def associated(t):
            if dist(t.anchor, self.anchor) < threshold:
                return True
            old = self.last_target
            if old is None or (self.last_seen is not None and timestamp - self.last_seen > 600):
                return False
            a, b = old.box, t.box
            overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
                0, min(a[3], b[3]) - max(a[1], b[1])
            )
            area = min(max(1, (a[2] - a[0]) * (a[3] - a[1])), max(1, (b[2] - b[0]) * (b[3] - b[1])))
            return (
                old.source != t.source
                and overlap / area > 0.4
                and dist(t.anchor, self.anchor) < max(100, self.span * 2)
            )

        matches = [t for t in targets if associated(t)]
        if len(matches) != 1:
            self.lost = True
            return None, "目标歧义，保持云台"
        target = matches[0]
        self.anchor, self.span = target.anchor, target.span
        self.lost = False
        self.last_target, self.last_seen = target, timestamp
        return target, "已锁定"


class HandTracker:
    """Frame one visible hand without using person identity or pose evidence.

    This tracker only aims the camera; it never grants motion authority.  It
    acquires a lone hand on the first accepted frame so the gimbal does not
    wait for the body tracker's 500 ms identity lock.  When two separated hands
    are visible the operator can pick one from the candidate boxes.  Once
    following, the nearest hand to the previous wrist anchor is kept; if it
    leaves view the gimbal holds position until a hand is visible again.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.anchor = None
        self.span = 0
        self.locked = False
        self.lost = False
        self.last_target = None
        self.last_seen = None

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
        self.last_target = target
        return target

    def update(self, targets, timestamp=0):
        if not targets:
            self.lost = self.locked
            return None, "手部暂时丢失，保持云台" if self.locked else "等待手部入镜"
        if not self.locked:
            if len(targets) != 1:
                return None, "多只手，请点选要跟随的手部"
            target = targets[0]
            self.locked = True
        else:
            target = min(targets, key=lambda t: dist(t.anchor, self.anchor))
        self.anchor, self.span = target.anchor, target.span
        self.last_target, self.last_seen = target, timestamp
        self.lost = False
        return target, "手部跟随中"
