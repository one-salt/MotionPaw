import json
from dataclasses import replace

import pytest

from motionpaw.__main__ import main
from motionpaw.core import MOVE, Frame, Latest, settings
from motionpaw.gimbal import Gimbal
from motionpaw.robot import Packet, VirtualDog
from motionpaw.samples import baseline, demo, failure, frame
from motionpaw.simulation import Simulation, read_rows, save
from motionpaw.vision import Keypoints


def events(rows, kind="transition"):
    return [e for e in Simulation().run(rows) if e["event"] == kind]


def reasons(rows):
    return [e["reason"] for e in events(rows)]


@pytest.mark.parametrize("action", sorted(MOVE))
def test_threshold_and_first_release(action):
    rows = baseline(action=action)
    assert [(e["ms"], e["action"]) for e in events(rows, "device_start")] == [(2100, action)]
    assert [e["ms"] for e in events(rows, "device_zero")] == [2300]
    assert [e["ms"] for e in events(rows, "command") if e["action"] in MOVE] == [2100, 2200]
    assert [e["ms"] for e in events(rows, "command") if e["action"] == "STOP"][:3] == [
        2300,
        2400,
        2500,
    ]


def test_demo_reconnect():
    assert [(e["ms"], e["action"]) for e in events(demo(), "device_start")] == [
        (2100, "FORWARD"),
        (3400, "FORWARD"),
        (6400, "RIGHT"),
    ]
    assert [e["ms"] for e in events(demo(), "device_zero")] == [2300, 3800, 6600]
    assert [(e["ms"], e["reason"]) for e in events(demo(), "reject")] == [(3920, "obsolete")]
    assert [(e["ms"], e["state"]) for e in events(demo()) if 3800 <= e["ms"] < 6400] == [
        (3800, "STOPPED"),
        (4000, "PREVIEW"),
        (5300, "TRACKING"),
        (5900, "READY"),
    ]


def test_repeat_seq_twenty_times():
    rows = baseline(1700)
    for t in range(1800, 3800, 100):
        rows.append({"ms": t, "frame": frame(t, "FORWARD") | {"seq": 86}})
    assert "frame_order" in reasons(rows)
    assert not events(rows, "device_start")


def test_same_capture_id():
    rows = baseline(2100) + [{"ms": 2200, "frame": frame(2200, "FORWARD") | {"capture_id": 106}}]
    assert "frame_order" in reasons(rows)


@pytest.mark.parametrize(
    "gesture,reason",
    [("STOP", "gesture_stop"), ("UNKNOWN", "gesture_changed"), ("LEFT", "gesture_changed")],
)
def test_transition_during_motion(gesture, reason):
    rows = baseline(2100) + [{"ms": 2200, "frame": frame(2200, gesture)}]
    assert reason in reasons(rows)
    assert events(rows, "device_zero")[0]["ms"] == 2200


@pytest.mark.parametrize(
    "event", ["stop", "physical_stop", "blur", "gimbal_error", "takeover", "exit"]
)
def test_stop_precedence(event):
    rows = baseline(2100) + [
        {"ms": 2200, "frame": frame(2200), "events": [event, "reset", "enable"]}
    ]
    assert reasons(rows)[-1] == event
    assert events(rows)[-1]["state"] == "STOPPED"


def test_timeout_beats_fresh_frame():
    rows = baseline(2100) + [{"ms": 2400, "frame": frame(2400, "FORWARD")}]
    assert reasons(rows)[-1] == "source_timeout"
    assert events(rows, "device_zero")[0]["ms"] == 2400


def test_source_time_includes_inference():
    rows = baseline(2100) + [{"ms": 2300, "frame": frame(2120, "FORWARD")}, {"ms": 2500}]
    assert events(rows, "device_zero")[0]["ms"] == 2420


def test_late_frame_in_stopped_preview_does_not_disconnect():
    rows = baseline(2100) + [
        {"ms": 2200, "events": ["blur"], "frame": frame(2200)},
        {"ms": 2300, "frame": frame(2300, "FORWARD")},
        {"ms": 2500, "frame": frame(2200, "FORWARD")},
        {"ms": 2520, "frame": frame(2520, "FORWARD")},
    ]
    sim = Simulation()
    log = sim.run(rows)
    assert reasons(rows)[-1] == "blur"
    assert any(e["event"] == "reject" and e["reason"] == "stale" for e in log)
    assert sim.pc.camera
    assert sim.pc.state == "STOPPED"
    assert any(e["event"] == "pose" and e["seq"] == frame(2520)["seq"] for e in log)


def test_late_frame_in_idle_preview_is_dropped_without_stopping():
    # No `select` yet: PREVIEW is only displaying video, with no control armed.
    rows = [{"ms": t, "frame": frame(t)} for t in range(0, 2101, 100)]
    rows += [
        {"ms": 2220, "frame": frame(1900)},
        {"ms": 2240, "frame": frame(2240)},
    ]
    sim = Simulation()
    log = sim.run(rows)
    assert any(e["event"] == "reject" and e["reason"] == "stale" for e in log)
    # Simulation appends an explicit `exit` after the last row; nothing else
    # is allowed to stop the idle preview during the run.
    assert reasons(rows) == ["self_check", "exit"]
    assert sim.pc.camera
    assert any(e["event"] == "pose" and e["seq"] == frame(2240)["seq"] for e in log)


def test_late_frame_while_moving_still_stops():
    rows = baseline(2100) + [{"ms": 2200, "frame": frame(1900, "FORWARD")}]
    sim = Simulation()
    log = sim.run(rows)
    assert reasons(rows)[-1] == "stale"
    assert sim.pc.state == "STOPPED"
    assert events(rows, "device_zero")[0]["ms"] == 2200


def test_source_timeout_stops_but_fresh_frames_can_return():
    rows = baseline(2100) + [{"ms": 2460, "frame": frame(2460, "FORWARD")}]
    sim = Simulation()
    log = sim.run(rows)
    assert reasons(rows)[-1] == "source_timeout"
    assert events(rows, "device_zero")[0]["ms"] == 2400
    assert sim.pc.camera
    assert sim.pc.state == "STOPPED"
    assert any(e["event"] == "pose" and e["seq"] == frame(2460)["seq"] for e in log)


def test_epoch_fence():
    rows = baseline() + [{"ms": 2400, "frame": frame(2400, "FORWARD") | {"epoch": 0}}]
    assert events(rows, "reject")[0]["reason"] == "obsolete"
    assert len(events(rows, "device_start")) == 1


def test_no_selection_no_grant():
    rows = baseline()
    rows[0].pop("events")
    assert "enabled" not in reasons(rows)
    rows = baseline()
    rows[16].pop("events")
    rows[14]["events"] = ["enable"]
    assert "enabled" not in reasons(rows)


def test_unknown_clears_confirmation():
    rows = baseline()
    rows[19]["frame"] = frame(1900, "UNKNOWN")
    assert not events(rows, "device_start")
    assert "gesture_stop" not in reasons(rows)


def test_three_samples_and_gap():
    rows = baseline(1700) + [{"ms": t, "frame": frame(t, "FORWARD")} for t in [1900, 2100]]
    assert len(events(rows, "device_start")) == 1
    rows[18] = {"ms": 1920, "frame": frame(1920, "FORWARD")}
    assert not events(rows, "device_start")


def test_time_limits():
    rows = baseline(2100) + [
        {"ms": t, "frame": frame(t, "FORWARD")} for t in range(2200, 3600, 100)
    ]
    assert [e["ms"] for e in events(rows, "device_zero")] == [3100]
    assert "motion_limit" in reasons(rows)
    rows = baseline(1600) + [{"ms": t, "frame": frame(t, dy=20)} for t in range(1700, 11700, 100)]
    assert "ready_timeout" in reasons(rows)


def test_exact_ready_timeout_beats_candidate():
    rows = baseline(1600) + [
        {"ms": t, "frame": frame(t, "NEUTRAL" if t < 11200 else "FORWARD", dy=20)}
        for t in range(1700, 11700, 100)
    ]
    assert "ready_timeout" in reasons(rows)
    assert not events(rows, "device_start")


def test_manual_hold_and_release():
    rows = baseline(2100) + [
        {"ms": 2120, "events": ["takeover"]},
        {"ms": 2320, "events": ["reset", "manual_arm"], "frame": frame(2320)},
    ]
    rows += [{"ms": t, "press": "LEFT", "frame": frame(t, "RIGHT")} for t in range(2340, 2500, 20)]
    rows.append({"ms": 2500})
    assert [e["action"] for e in events(rows, "device_start")] == ["FORWARD", "LEFT"]
    assert events(rows, "device_zero")[-1]["ms"] == 2500
    assert reasons(rows)[-1] == "manual_release"


def test_robot_timeout_auto_recovers_after_link_returns_without_rearming():
    rows = failure("wifi") + [{"ms": 3200, "events": ["wifi_up", "enable"], "frame": frame(3200)}]
    log = Simulation().run(rows)
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    assert any(reason == "robot_timeout" and state == "STOPPED" for _, state, reason in transitions)
    assert (3200, "PREVIEW", "source_recovered") in transitions
    starts = [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]
    assert starts == [(2100, "FORWARD")]


@pytest.mark.parametrize(
    "kind,reason", [("jump", "operator_jump"), ("lost", "target_lost"), ("scale", "operator_jump")]
)
def test_identity(kind, reason):
    f = frame(2200, dx=55 if kind == "jump" else 0)
    if kind == "lost":
        f["people"] = []
    if kind == "scale":
        f["people"][0][0][0] += 40
    assert reasons(baseline(2100) + [{"ms": 2200, "frame": f}])[-1] == reason


def test_device_contract():
    dog = VirtualDog(lambda *a, **k: None)
    arm = Packet("ARM", 1, 0, 1, 0, "HOLD")
    reply = dog.apply(arm, 0)
    packet = Packet("UPDATE", 1, reply["session"], 2, reply["next_token"], "LEFT")
    assert dog.apply(packet, 100)["ok"]
    assert not dog.apply(replace(packet, seq=3), 110)["ok"]
    next_packet = replace(packet, token=dog.token, seq=3)
    assert not dog.apply(replace(next_packet, action="RIGHT"), 120)["ok"]
    assert dog.apply(replace(packet, op="STATUS"), 200)["ok"]
    assert dog.apply(next_packet, 250)["reason"] == "expired_token"
    dog.tick(449)
    assert dog.action == "LEFT"
    dog.tick(450)
    assert dog.action == "STOP" and not dog.session
    assert not dog.apply(next_packet, 460)["ok"]
    assert dog.apply(replace(arm, seq=4), 480)["ok"]
    assert not dog.apply(next_packet, 500)["ok"]


def test_no_motion_on_ack_mismatch():
    sim = Simulation()
    apply = sim.dog.apply

    def mismatch(packet, now):
        return apply(packet, now) | {"ack_seq": 999}

    sim.dog.apply = mismatch
    log = sim.run(baseline())
    assert any(e.get("reason") == "invalid_ack" for e in log)
    assert not any(e["event"] == "device_start" for e in log)


def test_angles_and_hold():
    config = settings()
    g = Gimbal(config["gimbal"])
    vision = Keypoints(config["vision"])
    for t in (0, 200):
        g.update(vision.infer(Frame(**frame(t, dx=48, dy=60), epoch=0), t))
    assert g.angles == pytest.approx([1.35, 1.4925])
    old = g.angles.copy()
    g.hold()
    g.update(vision.infer(Frame(**frame(220, dy=20), epoch=0), 220))
    assert g.angles == old
    assert not any(g.active)


def test_slots():
    slot = Latest()
    slot.put(1)
    slot.put(2)
    assert slot.take() == 2 and slot.take() is None and slot.overwrites == 1


@pytest.mark.parametrize("name", ["bench", "live", "replay"])
def test_disabled_modes(name, tmp_path):
    with pytest.raises(SystemExit) as exc:
        main(["--mode", name, "--out", str(tmp_path)])
    assert exc.value.code == 2 and not list(tmp_path.iterdir())


def test_replay_recorded_log(tmp_path):
    sim = Simulation()
    log = sim.run(demo())
    directory = save(sim, "sim", tmp_path)
    assert json.loads((directory / "config.json").read_text())["simulated"]
    assert Simulation().run(read_rows(directory / "events.jsonl")) == log


def test_input_errors():
    for rows in [[], [{"ms": 0}, {"ms": 0}], [{"ms": -1}], [{"ms": 10}]]:
        with pytest.raises(ValueError):
            Simulation().run(rows)


def test_invalid_frame_metadata():
    rows = baseline(2100) + [{"ms": 2200, "frame": frame(2200, "FORWARD") | {"seq": float("nan")}}]
    assert reasons(rows)[-1] == "frame_metadata"
    assert events(rows, "device_zero")[0]["ms"] == 2200


def test_safety_config(tmp_path):
    from motionpaw.core import ROOT

    path = tmp_path / "unsafe.toml"
    path.write_text((ROOT / "config.toml").read_text().replace("fresh_ms = 300", "fresh_ms = 310"))
    with pytest.raises(ValueError, match="fresh_ms"):
        settings(path)


def test_manual_authorization_is_separate():
    rows = baseline(2100) + [
        {"ms": 2120, "events": ["takeover"]},
        {"ms": 2320, "events": ["reset"], "frame": frame(2320)},
        {"ms": 2340, "press": "LEFT"},
    ]
    assert "manual_arm" not in reasons(rows)
    assert len(events(rows, "device_start")) == 1


def test_hand_only_control_can_arm_after_explicit_enable():
    cfg = settings()
    cfg["control"]["hand_auto"] = False
    rows = []
    for t in range(0, 1600, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL")})
    rows.append(
        {
            "ms": 1600,
            "events": ["hand_enable"],
            "frame": frame(1600, "NEUTRAL"),
            "hands": [{"finger_count": 1, "finger_stable": True}],
        }
    )
    for t in range(1700, 2200, 100):
        rows.append(
            {
                "ms": t,
                "frame": frame(t, "NEUTRAL"),
                "hands": [{"finger_count": 1, "finger_stable": True}],
            }
        )
    starts = [e for e in Simulation(cfg).run(rows) if e["event"] == "device_start"]
    assert starts and starts[0]["action"] == "FORWARD"


def test_hand_only_action_survives_short_detection_gap():
    cfg = settings()
    cfg["control"]["hand_auto"] = False
    rows = []
    for t in range(0, 1600, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL")})
    rows.append(
        {
            "ms": 1600,
            "events": ["hand_enable"],
            "frame": frame(1600, "NEUTRAL"),
            "hands": [{"finger_count": 1, "finger_stable": True}],
        }
    )
    for t in range(1700, 2400, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL")})
    log = Simulation(cfg).run(rows)
    starts = [e for e in log if e["event"] == "device_start"]
    assert starts and starts[0]["action"] == "FORWARD"
    assert not any(e.get("reason") == "target_lost" for e in log)


def test_hand_enable_click_between_camera_frames_is_not_lost():
    """A click lands on a scheduler tick, not necessarily on a frame tick."""
    cfg = settings()
    cfg["control"]["hand_auto"] = False
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    hand = [{"finger_count": 1, "finger_stable": True}]
    rows.append({"ms": 1600, "frame": frame(1600, "NEUTRAL"), "hands": hand})
    rows.append({"ms": 1620, "events": ["hand_enable"]})
    for t in range(1720, 2500, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand})
    starts = [e for e in Simulation(cfg).run(rows) if e["event"] == "device_start"]
    assert starts and starts[0]["action"] == "FORWARD"


def test_hand_enable_request_expires_without_a_fresh_pose():
    cfg = settings()
    cfg["control"]["hand_auto"] = False
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    rows.append({"ms": 1600, "frame": frame(1600, "NEUTRAL")})
    rows.append({"ms": 1620, "events": ["hand_enable"]})
    hand = [{"finger_count": 1, "finger_stable": True}]
    for t in range(2720, 3300, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand})
    assert not [e for e in Simulation(cfg).run(rows) if e["event"] == "device_start"]


def test_stable_finger_auto_starts_hand_control_by_default():
    rows = []
    for t in range(0, 1600, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL")})
    hand = [{"finger_count": 1, "finger_stable": True}]
    for t in range(1600, 2400, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand})
    log = Simulation().run(rows)
    starts = [e for e in log if e["event"] == "device_start"]
    assert starts and starts[0]["action"] == "FORWARD"
    assert any(
        e["event"] == "transition" and e["state"] == "READY" and e["reason"] == "enabled"
        for e in log
    )


def test_unconfirmed_finger_geometry_does_not_auto_start_hand_control():
    rows = []
    for t in range(0, 2400, 100):
        rows.append(
            {
                "ms": t,
                "frame": frame(t, "NEUTRAL"),
                "hands": [{"finger_count": 1, "finger_stable": False}],
            }
        )
    assert not events(rows, "device_start")


@pytest.mark.parametrize(
    "count, action",
    [(1, "FORWARD"), (2, "LEFT"), (3, "RIGHT"), (4, "BACKWARD")],
)
def test_ready_finger_auto_starts_immediately_without_stability_wait(count, action):
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    hand = [{"finger_count": count, "finger_ready": True, "finger_stable": False}]
    rows.append({"ms": 1600, "frame": frame(1600, "NEUTRAL"), "hands": hand})
    log = Simulation().run(rows)
    starts = [e for e in log if e["event"] == "device_start"]
    assert [(e["ms"], e["action"]) for e in starts] == [(1600, action)]
    assert any(
        e["event"] == "transition" and e["state"] == "MOVING" and e["reason"] == "hand_immediate"
        for e in log
    )
    assert not any(e["event"] == "candidate" for e in log)


def test_hand_only_must_be_boolean(tmp_path):
    from motionpaw.core import ROOT

    path = tmp_path / "invalid-hand-only.toml"
    path.write_text(
        (ROOT / "config.toml").read_text().replace("hand_only = false", 'hand_only = "yes"')
    )
    with pytest.raises(ValueError, match="hand_only"):
        settings(path)


def test_arm_gestures_must_be_boolean(tmp_path):
    from motionpaw.core import ROOT

    path = tmp_path / "invalid-arm-gestures.toml"
    path.write_text(
        (ROOT / "config.toml").read_text().replace("arm_gestures = false", 'arm_gestures = "yes"')
    )
    with pytest.raises(ValueError, match="arm_gestures"):
        settings(path)


def test_arm_gestures_can_be_disabled_while_hand_actions_still_start():
    cfg = settings()
    # The default restores the pose skeleton / camera-tracking UI while arm
    # gestures remain display-only: they cannot arm or veto finger control.
    assert cfg["control"]["hand_only"] is False
    assert cfg["control"]["arm_gestures"] is False
    assert cfg["vision"]["live_fps"] == 12
    logs = Simulation(arm_gestures=False).run(baseline(action="FORWARD"))
    assert not [e for e in logs if e["event"] == "device_start"]
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    hand = [{"finger_count": 2, "finger_ready": True}]
    rows.append({"ms": 1600, "frame": frame(1600, "NEUTRAL"), "hands": hand})
    logs = Simulation(arm_gestures=False).run(rows)
    starts = [e for e in logs if e["event"] == "device_start"]
    assert [(e["ms"], e["action"]) for e in starts] == [(1600, "LEFT")]


@pytest.mark.parametrize("people", [0, 2])
def test_finger_action_not_vetoed_by_upper_body_error_when_arm_gestures_disabled(people):
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1400, 100)]
    noisy = frame(1400, "STOP")
    points = noisy["people"][0]
    noisy["people"] = [] if people == 0 else [points, points]
    hand = [{"finger_count": 2, "finger_ready": True, "finger_stable": False}]
    rows.append({"ms": 1400, "frame": noisy, "hands": hand})
    rows.extend(
        {"ms": t, "frame": frame(t, "STOP"), "hands": hand}
        for t in range(1500, 2300, 100)
    )
    log = Simulation(arm_gestures=False).run(rows)
    errors = [e["error"] for e in log if e["event"] == "pose" and e["ms"] >= 1400]
    assert errors and set(errors) == {""}
    starts = [e for e in log if e["event"] == "device_start"]
    assert [(e["ms"], e["action"]) for e in starts] == [(1400, "LEFT")]
    assert any(e["event"] == "hand_action" and e.get("source") == "hand_only" for e in log)
    assert not [
        e
        for e in log
        if e["event"] == "transition"
        and e.get("state") == "STOPPED"
        and (e.get("reason") in ("target_lost", "multiple_people", "gesture_stop"))
    ]
    # A neutral/high-arm pose is display-only, so its STOP cannot end the hold.
    assert any(
        e["event"] == "command" and e.get("action") == "LEFT" for e in log
    )


def test_finger_action_starts_immediately_while_tracking_with_arm_gestures_disabled():
    rows = []
    for t in range(0, 3000, 20):
        row = {"ms": t, "frame": frame(t, "NEUTRAL")}
        if t == 0:
            row["events"] = ["select"]
        if t >= 1600:
            row["hands"] = [{"finger_count": 2, "finger_ready": True, "finger_stable": False}]
        rows.append(row)
    logs = Simulation(arm_gestures=False).run(rows)
    states = [(e["ms"], e["state"], e["reason"]) for e in logs if e["event"] == "transition"]
    assert states[:3] == [
        (0, "PREVIEW", "self_check"),
        (1000, "TRACKING", "locked"),
        (1600, "READY", "enabled"),
    ]
    assert any(
        (e["ms"], e["state"], e["reason"]) == (1600, "MOVING", "hand_immediate")
        for e in logs
        if e["event"] == "transition"
    )
    assert [(e["ms"], e["action"]) for e in logs if e["event"] == "device_start"][0] == (1600, "LEFT")


def test_stop_gesture_in_idle_preview_does_not_latch_stopped():
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 900, 100)]
    rows.append({"ms": 900, "frame": frame(900, "STOP")})
    hand = [{"finger_count": 1, "finger_stable": True}]
    rows.extend(
        {"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand}
        for t in range(1000, 2600, 100)
    )
    log = Simulation().run(rows)
    assert "gesture_stop" not in [e["reason"] for e in log if e["event"] == "transition"]
    starts = [e for e in log if e["event"] == "device_start"]
    assert starts and starts[0]["action"] == "FORWARD"
    assert not [e for e in log if e["event"] == "command" and e["action"] == "STOP" and e["ms"] == 900]


def test_auto_hand_rearms_after_manual_reset_without_hand_enable_button():
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    hand = [{"finger_count": 1, "finger_stable": True}]
    rows.extend(
        {"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand}
        for t in range(1600, 2300, 100)
    )
    rows.append({"ms": 2300, "frame": frame(2300, "NEUTRAL"), "hands": hand, "events": ["blur"]})
    rows.append({"ms": 2320, "events": ["focus", "reset"]})
    rows.extend(
        {"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand}
        for t in range(2400, 3300, 100)
    )
    log = Simulation().run(rows)
    starts = [e for e in log if e["event"] == "device_start"]
    assert len(starts) >= 2
    assert any(e["event"] == "transition" and e["state"] == "STOPPED" for e in log)
    assert any(e["event"] == "transition" and e["state"] == "PREVIEW" for e in log)


def test_hand_auto_false_disables_finger_auto_start():
    cfg = settings()
    cfg["control"]["hand_auto"] = False
    rows = []
    hand = [{"finger_count": 1, "finger_stable": True}]
    for t in range(0, 2400, 100):
        rows.append({"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand})
    log = Simulation(cfg).run(rows)
    assert not [e for e in log if e["event"] == "device_start"]


def test_blur_in_idle_preview_keeps_preview_and_blocks_auto_until_focus():
    hand = [{"finger_count": 1, "finger_stable": True}]
    rows = []
    for t in range(0, 1800, 100):
        row = {"ms": t, "frame": frame(t, "NEUTRAL")}
        if t >= 200:
            row["hands"] = hand
        if t == 100:
            row["events"] = ["blur"]
        if t == 900:
            row["events"] = ["focus"]
        rows.append(row)
    sim = Simulation()
    log = sim.run(rows)
    starts = [e for e in log if e["event"] == "device_start"]
    assert starts and starts[0]["ms"] >= 900
    assert not [e for e in starts if e["ms"] < 900]
    assert not [e for e in log if e["event"] == "transition" and e["reason"] == "blur"]


def test_explicit_hand_enable_while_unfocused_is_ignored():
    cfg = settings()
    cfg["control"]["hand_auto"] = False
    hand = [{"finger_count": 1, "finger_stable": True}]
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    rows[1]["events"] = ["blur"]
    rows[2].update(hands=hand, events=["hand_enable"])
    for row in rows[3:]:
        row["hands"] = hand
    log = Simulation(cfg).run(rows)
    assert not [e for e in log if e["event"] == "device_start"]
    assert not [e for e in log if e["event"] == "transition" and e["reason"] == "blur"]


def test_hand_auto_must_be_boolean(tmp_path):
    from motionpaw.core import ROOT

    path = tmp_path / "invalid-auto.toml"
    path.write_text(
        (ROOT / "config.toml").read_text().replace("hand_auto = true", 'hand_auto = "yes"')
    )
    with pytest.raises(ValueError, match="hand_auto"):
        settings(path)


def test_reset_click_between_camera_frames_is_not_lost():
    rows = baseline(2100) + [
        {"ms": 2200, "events": ["blur"]},
        {"ms": 2220, "events": ["focus"]},
        {"ms": 2240, "events": ["reset"]},
    ]
    rows.extend({"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(2260, 2800, 20))
    assert any(e["reason"] == "reset" for e in events(rows, "transition"))


def test_source_timeout_auto_recovers_to_preview_without_rearming():
    rows = baseline(2100) + [
        {"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(2460, 3101, 100)
    ]
    log = Simulation().run(rows)
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    starts = [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]
    assert (2400, "STOPPED", "source_timeout") in transitions
    assert (2600, "PREVIEW", "source_recovered") in transitions
    assert [(e["ms"], e["state"]) for e in log if e["event"] == "device_zero"] == [(2400, "STOPPED")]
    assert starts == [(2100, "FORWARD")]
    assert not any(e.get("reason") == "reset" for e in log if e["event"] == "transition")


def test_camera_disconnect_auto_recovers_only_after_fresh_stream_is_healthy():
    rows = baseline(2100) + [
        {"ms": 2400, "events": ["disconnect"]},
        {"ms": 2420, "frame": frame(2420, "NEUTRAL")},
        {"ms": 2440, "frame": frame(2440, "NEUTRAL")},
        {"ms": 2460, "events": ["reconnect"]},
        {"ms": 2480, "frame": frame(2480, "NEUTRAL", stream=2)},
        {"ms": 2500, "frame": frame(2500, "NEUTRAL", stream=2)},
        {"ms": 2520, "frame": frame(2520, "NEUTRAL", stream=2)},
        {"ms": 2540, "frame": frame(2540, "NEUTRAL", stream=2)},
        {"ms": 2700, "frame": frame(2700, "NEUTRAL", stream=2)},
    ]
    log = Simulation().run(rows)
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    assert (2400, "STOPPED", "camera_disconnect") in transitions
    recovered = [e for e in log if e["event"] == "transition" and e["reason"] == "source_recovered"]
    assert recovered and recovered[-1]["state"] == "PREVIEW"
    assert not any(e.get("reason") == "reset" for e in log if e["event"] == "transition")
    assert [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"] == [(2100, "FORWARD")]


def test_jpeg_hiccup_auto_recovers_without_rearming():
    rows = baseline(2100) + [
        {"ms": 2400, "events": ["jpeg_truncated"]},
        {"ms": 2460, "events": ["reconnect"]},
        {"ms": 2480, "frame": frame(2480, "NEUTRAL", stream=2)},
        {"ms": 2500, "frame": frame(2500, "NEUTRAL", stream=2)},
        {"ms": 2520, "frame": frame(2520, "NEUTRAL", stream=2)},
        {"ms": 2540, "frame": frame(2540, "NEUTRAL", stream=2)},
        {"ms": 2700, "frame": frame(2700, "NEUTRAL", stream=2)},
    ]
    log = Simulation().run(rows)
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    assert (2400, "STOPPED", "jpeg_truncated") in transitions
    recovered = [e for e in log if e["event"] == "transition" and e["reason"] == "source_recovered"]
    assert recovered and recovered[-1]["state"] == "PREVIEW"
    assert [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"] == [(2100, "FORWARD")]


def test_hand_gesture_restarts_after_auto_recovery_without_reset():
    rows = baseline(2100) + [
        {"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(2460, 2701, 100)
    ]
    hand = [{"finger_count": 2, "finger_ready": True, "finger_stable": False}]
    rows.extend(
        {"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand}
        for t in range(2700, 3601, 100)
    )
    log = Simulation().run(rows)
    starts = [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    assert starts == [(2100, "FORWARD"), (2700, "LEFT")]
    assert (2600, "PREVIEW", "source_recovered") in transitions
    assert (2700, "READY", "enabled") in transitions
    assert (2700, "MOVING", "hand_immediate") in transitions
    assert not any(e.get("reason") == "reset" for e in log if e["event"] == "transition")


def test_explicit_stop_during_recovery_wait_keeps_manual_reset():
    rows = baseline(2100) + [
        {"ms": 2460, "frame": frame(2460, "NEUTRAL"), "events": ["stop"]},
        {"ms": 2560, "frame": frame(2560, "NEUTRAL")},
        {"ms": 2700, "frame": frame(2700, "NEUTRAL")},
        {"ms": 2900, "frame": frame(2900, "NEUTRAL")},
    ]
    sim = Simulation()
    log = sim.run(rows)
    assert not any(e.get("reason") == "source_recovered" for e in log if e["event"] == "transition")
    assert sim.pc.state == "STOPPED"


def test_ui_heartbeat_hiccup_auto_recovers_to_preview():
    rows = []
    for t in range(0, 1900, 100):
        row = {"ms": t, "frame": frame(t, "NEUTRAL")}
        if t == 1000:
            row["events"] = ["ui_hang"]
        if t == 1500:
            row["events"] = ["ui_resume"]
        rows.append(row)
    log = Simulation().run(rows)
    transitions = [(e["ms"], e["state"], e["reason"]) for e in log if e["event"] == "transition"]
    assert (1300, "STOPPED", "ui_timeout") in transitions
    assert (1600, "PREVIEW", "source_recovered") in transitions
    assert not [e for e in log if e["event"] == "device_start"]
    assert not any(e.get("reason") == "reset" for e in log if e["event"] == "transition")


def test_ui_heartbeat_resume_requires_a_new_hand_gesture_to_move():
    rows = []
    for t in range(0, 2200, 100):
        row = {"ms": t, "frame": frame(t, "NEUTRAL")}
        if t == 1000:
            row["events"] = ["ui_hang"]
        if t == 1500:
            row["events"] = ["ui_resume"]
        rows.append(row)
    hand = [{"finger_count": 2, "finger_ready": True, "finger_stable": False}]
    rows.extend(
        {"ms": t, "frame": frame(t, "NEUTRAL"), "hands": hand} for t in range(2200, 2601, 100)
    )
    log = Simulation().run(rows)
    starts = [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]
    assert starts == [(2200, "LEFT")]
    assert not [e for e in log if e["event"] == "device_start" and e["ms"] < 2200]


def test_unconfirmed_hand_frame_cannot_start_motion_while_command_is_immediate():
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    rows.append(
        {
            "ms": 1600,
            "frame": frame(1600, "NEUTRAL"),
            "hands": [{"finger_count": 2, "finger_ready": True, "finger_command": None}],
        }
    )
    rows.append(
        {
            "ms": 1700,
            "frame": frame(1700, "NEUTRAL"),
            "hands": [{"finger_count": 1, "finger_ready": True, "finger_command": 1}],
        }
    )
    log = Simulation(arm_gestures=False).run(rows)
    starts = [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"]
    assert starts == [(1700, "FORWARD")]


def test_pending_hand_switch_holds_previous_direction_until_command_confirms():
    rows = [{"ms": t, "frame": frame(t, "NEUTRAL")} for t in range(0, 1600, 100)]
    rows.append(
        {
            "ms": 1600,
            "frame": frame(1600, "NEUTRAL"),
            "hands": [{"finger_count": 1, "finger_ready": True, "finger_command": 1}],
        }
    )
    rows.append(
        {
            "ms": 1700,
            "frame": frame(1700, "NEUTRAL"),
            "hands": [{"finger_count": 2, "finger_ready": True, "finger_command": None}],
        }
    )
    rows.append(
        {
            "ms": 1800,
            "frame": frame(1800, "NEUTRAL"),
            "hands": [{"finger_count": 2, "finger_ready": True, "finger_command": 2}],
        }
    )
    sim = Simulation(arm_gestures=False)
    sim.link.can_retarget_action = True
    log = sim.run(rows)
    assert [(e["ms"], e["action"]) for e in log if e["event"] == "device_start"] == [
        (1600, "FORWARD")
    ]
    assert [(e["ms"], e["action"]) for e in log if e["event"] == "hand_action_changed"] == [
        (1800, "LEFT")
    ]
    # While waiting for the vote the held FORWARD command is still emitted;
    # the strict simulator only rejects replacing the already in-flight action
    # at 1800 with invalid_ack (WavegoLink supports atomic retarget).
    assert any(
        e["event"] == "hand_hold" and e["action"] == "FORWARD" and e["ms"] == 1700 for e in log
    )
    assert not [
        e
        for e in log
        if e["event"] == "transition" and e["ms"] == 1700 and e.get("reason") == "gesture_changed"
    ]
