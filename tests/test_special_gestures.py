import time

import pytest

from motionpaw.robot import AutoWavegoLink, SPECIAL_ACTIONS, SPECIAL_TIMEOUT, WavegoLink
from motionpaw.samples import frame
from motionpaw.simulation import Simulation


def pack(action):
    return {"T": 112, **SPECIAL_ACTIONS[action]}


def wait_job(link):
    job = link.special_job
    limit = time.monotonic() + 2
    while not job["done"]:
        assert time.monotonic() < limit
        time.sleep(0.002)
    return job


def test_wavego_special_commands_use_async_one_shot_timeout():
    log = []
    sent = []
    link = WavegoLink(lambda event, **data: log.append({"event": event, **data}), "http:192.168.137.56")

    def send(command, timeout=None):
        sent.append((command, timeout))
        return f"ack:{command['func']}"

    link._send = send
    for action in ("HANDSHAKE", "JUMP"):
        assert link.start_special(100, action) is None
        assert link.special_pending
        job = wait_job(link)
        assert job["error"] is None
        assert job["reply"] == ("ack:2" if action == "HANDSHAKE" else "ack:3")
        assert link.tick(120) is None
        assert not link.special_pending
        assert link.online
        assert link.action == "STOP"  # handshake/jump is not a holding gait

    assert sent == [
        ({"T": 112, "func": 2}, SPECIAL_TIMEOUT),
        ({"T": 112, "func": 3}, SPECIAL_TIMEOUT),
    ]
    commands = [e for e in log if e["event"] == "command"]
    replies = [e for e in log if e["event"] == "response"]
    assert [(e["action"], e["one_shot"], e["valid_until_ms"]) for e in commands] == [
        ("HANDSHAKE", True, None),
        ("JUMP", True, None),
    ]
    assert [e["command_seq"] for e in commands] == [1, 2]
    assert [e["response_type"] for e in replies] == ["hardware_ack", "hardware_ack"]
    assert [e["ack"]["reply"] for e in replies] == ["ack:2", "ack:3"]


def test_wavego_special_is_single_flight_and_timeout_stops_the_link():
    log = []
    release = {"event": None}
    link = WavegoLink(lambda event, **data: log.append({"event": event, **data}), "http:192.168.137.56")

    def send(command, timeout=None):
        import threading

        release["event"] = threading.Event()
        assert release["event"].wait(2)
        return "ack"

    link._send = send
    assert link.start_special(0, "HANDSHAKE") is None
    assert release["event"] is not None or link.special_pending
    limit = time.monotonic() + 2
    while release["event"] is None:
        assert time.monotonic() < limit
        time.sleep(0.001)
    assert link.start_special(10, "JUMP") == "special_busy"
    release["event"].set()
    wait_job(link)
    assert link.tick(20) is None

    def offline(command, timeout=None):
        raise OSError("link down")

    link._send = offline
    before = len(log)
    assert link.start_special(30, "JUMP") is None
    wait_job(link)
    assert link.tick(40) == "robot_timeout"
    assert not link.online
    assert link.last_error == "link down"
    # A command is only announced after a successful device reply; a timeout
    # is a no_reply response for the sequence number reserved by start_special.
    assert [e["event"] for e in log[before:]] == ["response"]
    assert log[before]["response_type"] == "no_reply"
    assert log[before]["one_shot"] is True


def test_auto_link_propagates_async_special_timeout(monkeypatch):
    import motionpaw.robot as robot

    log = []
    link = AutoWavegoLink(lambda event, **data: log.append({"event": event, **data}), timeout=0.01,
                          discover=lambda: "192.168.137.56")
    link.endpoint = "http:192.168.137.56"
    link.online = True
    link.discovery_grace_ms = 50

    def offline(command, timeout=None):
        raise OSError("link down")

    link._send = offline
    assert link.start_special(0, "HANDSHAKE") is None
    wait_job(link)
    assert link.tick(10) == "robot_timeout"
    assert not link.online


def hand_row(t, *gestures):
    hands = [{"gesture": g} for g in gestures]
    return {"ms": t, "frame": frame(t, "NEUTRAL"), **({"hands": hands} if hands else {})}


def hand_events(log, kind="hand_action"):
    return [e for e in log if e["event"] == kind]


@pytest.mark.parametrize(("label", "action"), [("Closed_Fist", "HANDSHAKE"), ("Thumb_Up", "JUMP")])
def test_one_shot_special_fires_immediately_once_and_rearms_after_release(label, action):
    rows = [hand_row(t) for t in range(0, 1000, 100)]
    rows += [hand_row(t, label) for t in range(1000, 2000, 100)]
    rows += [hand_row(t) for t in range(2000, 2700, 100)]
    rows += [hand_row(2700, label)]
    log = Simulation(arm_gestures=False).run(rows)

    commands = [e for e in log if e["event"] == "command" and e.get("one_shot")]
    assert [(e["ms"], e["action"], e["one_shot"]) for e in commands] == [
        (1000, action, True),
        (2700, action, True),
    ]
    assert all(e["valid_until_ms"] is None for e in commands)
    assert [(e["ms"], e["source"], e["action"]) for e in hand_events(log)] == [
        (1000, "one_shot", action),
        (2700, "one_shot", action),
    ]
    assert not [e for e in log if e["event"] == "transition" and 0 < e["ms"] < 2720]
    assert not hand_events(log, "device_start")


def test_thumb_down_stops_immediately_during_finger_drive():
    rows = [hand_row(t) for t in range(0, 900, 100)]
    rows += [
        {"ms": 1000, "frame": frame(1000, "NEUTRAL"),
         "hands": [{"finger_count": 1, "finger_ready": True}]},
        {"ms": 1120, "frame": frame(1120, "NEUTRAL"),
         "hands": [{"gesture": "Thumb_Down", "finger_count": 1, "finger_ready": True}]},
        hand_row(1200),
        hand_row(1300),
    ]
    log = Simulation(arm_gestures=False).run(rows)

    starts = [e for e in log if e["event"] == "device_start"]
    assert [(e["ms"], e["action"]) for e in starts] == [(1000, "FORWARD")]
    transitions = [e for e in log if e["event"] == "transition" and e["ms"] >= 1000]
    assert (transitions[-1]["ms"], transitions[-1]["state"], transitions[-1]["reason"]) == (
        1120, "STOPPED", "thumb_down"
    )
    # The dedicated stop is a latched state transition, followed by STOP.
    emitted = [e for e in log if e["event"] in ("hand_action", "device_start", "device_zero")
               and e["ms"] >= 1120]
    assert [(e["event"], e.get("action")) for e in emitted] == [("device_zero", "STOP")]
    assert all(e["action"] == "STOP" for e in log
               if e["event"] == "command" and e["ms"] >= 1120)


def test_thumb_down_in_idle_latches_until_manual_reset():
    rows = [hand_row(t) for t in range(0, 800, 100)]
    rows += [hand_row(1000, "Thumb_Down")]
    rows += [hand_row(t) for t in range(1100, 1800, 100)]
    log = Simulation(arm_gestures=False).run(rows)
    transitions = [e for e in log if e["event"] == "transition" and e["ms"] >= 1000]
    assert [(e["ms"], e["state"], e["reason"]) for e in transitions] == [
        (1000, "STOPPED", "thumb_down")
    ]
    assert not [e for e in log if e["event"] == "command" and e["action"] != "STOP"]
    assert not [e for e in log if e["event"] == "hand_action"]


def test_special_gestures_do_not_fire_while_link_offline_or_window_unfocused():
    rows = [hand_row(t) for t in range(0, 800, 100)]
    rows += [hand_row(t, "Closed_Fist") for t in range(800, 1300, 100)]
    rows[8] = {**hand_row(800, "Closed_Fist"), "events": ["wifi_down"]}
    rows += [hand_row(t) for t in range(1300, 1700, 100)]
    rows += [hand_row(t, "Thumb_Up") for t in range(1700, 2200, 100)]
    rows[17] = {**hand_row(1700, "Thumb_Up"), "events": ["blur"]}
    rows += [hand_row(t) for t in range(2200, 2600, 100)]
    log = Simulation(arm_gestures=False).run(rows)
    assert not [e for e in log if e.get("one_shot")]
    assert not [e for e in log if e["event"] == "hand_action" and e.get("source") == "one_shot"]
    assert all(e["action"] == "STOP" for e in log if e["event"] == "command")
