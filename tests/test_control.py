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
        (4200, "PREVIEW"),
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
    assert [e["ms"] for e in events(rows, "device_zero")] == [2900]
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


def test_recovery_requires_explicit_reset():
    rows = failure("wifi") + [{"ms": 3200, "events": ["wifi_up", "enable"], "frame": frame(3200)}]
    assert events(rows)[-1]["state"] == "STOPPED"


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
