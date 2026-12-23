"""Reproducible input fixtures. Labels only generate coordinates, never control output."""


def frame(t, label="NEUTRAL", stream=1, dx=0, dy=0):
    points = []
    for side, sign, x in [("LEFT", 1, 190), ("RIGHT", -1, 130)]:
        elbow, wrist = (x, 125), (x, 160)
        if label == "BACKWARD":
            elbow, wrist = ((x, 75), (x, 60)) if side == "LEFT" else ((x, 125), (x, 160))
        elif label in ("FORWARD", side):
            elbow, wrist = (x + 30 * sign, 95), (x + 60 * sign, 95)
        elif label == "STOP":
            elbow, wrist = (x, 75), (x, 60)
        elif label == "UNKNOWN":
            wrist = (x, 115)
        for a, b in ((x, 95), elbow, wrist):
            points.append([a + dx, b + dy, 0.95])
    seq = t // 20 + 1
    return {
        "stream_id": stream,
        "seq": seq,
        "capture_id": seq,
        "request_ms": t,
        "received_ms": t,
        "width": 320,
        "height": 240,
        "content_id": f"{stream}-{seq}",
        "people": [points],
    }


def baseline(until=2300, action="FORWARD"):
    rows = []
    for t in range(0, until + 1, 100):
        row = {"ms": t, "frame": frame(t, action if 1700 <= t < 2300 else "NEUTRAL")}
        if t in (0, 1600):
            row["events"] = ["select" if t == 0 else "enable"]
        rows.append(row)
    return rows


def demo():
    rows = baseline()
    for t in range(2400, 3600, 100):
        rows.append(
            {
                "ms": t,
                "frame": frame(t, "NEUTRAL" if t < 3000 else "FORWARD", dx=(t - 2400) // 30),
                "events": ["enable"] if t == 2900 else [],
            }
        )
    rows.append({"ms": 3900, "events": ["reconnect"], "frame": frame(3900, stream=2)})
    rows.append({"ms": 3920, "frame": frame(3520, "FORWARD")})
    for t in range(4000, 6800, 100):
        label = "RIGHT" if 6000 <= t < 6600 else "NEUTRAL"
        events = {4200: ["reset"], 4300: ["select"], 5900: ["enable"]}.get(t, [])
        rows.append({"ms": t, "frame": frame(t, label, 2), "events": events})
    return rows


FAULTS = {
    "occlusion": "keypoints",
    "second_person": "multiple_people",
    "freeze": "frozen_image",
    "rollback": "frame_order",
    "stale": "stale",
    "jpeg": "jpeg_truncated",
    "limit": "gimbal_limit",
    "camera": "camera_disconnect",
    "wifi": "robot_timeout",
    "kill": "device_watchdog",
    "ui": "ui_timeout",
    "lost_ack": "robot_timeout",
    "late_packet": "stop",
    "reboot": "robot_reboot",
}


def failure(name):
    rows = baseline(2100)
    for t in range(2200, 3200, 100):
        f = frame(t, "FORWARD", dx=45 if name == "limit" else 0)
        row = {"ms": t, "frame": f}
        if name == "freeze":
            f["content_id"] = rows[21]["frame"]["content_id"]
        if t == 2200:
            if name == "occlusion":
                f["people"][0][2][2] = 0
            elif name == "second_person":
                f["people"].append(frame(t, dx=30)["people"][0])
            elif name == "rollback":
                f["seq"] -= 10
            elif name == "stale":
                f["request_ms"] -= 300
            else:
                row["events"] = [
                    {
                        "jpeg": "jpeg_truncated",
                        "camera": "disconnect",
                        "limit": "pan_at_limit",
                        "wifi": "wifi_down",
                        "kill": "kill",
                        "ui": "ui_hang",
                        "lost_ack": "drop_ack",
                        "late_packet": "delay",
                        "reboot": "reboot",
                        "freeze": "freeze",
                    }[name]
                ]
        rows.append(row)
        if name == "late_packet" and t == 2200:
            rows.append({"ms": 2220, "events": ["stop"]})
    return rows


def dropped():
    return (
        baseline(2100)
        + [
            {"ms": 2500, "events": ["reconnect"], "frame": frame(2500, "FORWARD", 2)},
            {"ms": 2520, "frame": frame(2300, "FORWARD")},
        ]
        + [{"ms": t, "frame": frame(t, "FORWARD", 2)} for t in range(2600, 3400, 100)]
    )
