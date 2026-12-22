from motionpaw.robot import WavegoLink


def test_wavego_link_uses_documented_integer_forward_and_stop():
    sent = []
    link = WavegoLink(lambda *args, **kwargs: None, "http:192.168.4.1")
    link._send = lambda command: sent.append(command) or "ok"
    assert link.issue(0, "ARM", "HOLD") is None
    assert link.issue(10, "UPDATE", "FORWARD", 1000) is None
    link.stop(20)
    assert sent == [
        {"T": 111, "FB": 0, "LR": 0},
        {"T": 111, "FB": 1, "LR": 0},
        {"T": 111, "FB": 0, "LR": 0},
    ]
    assert all(isinstance(v, int) for command in sent for v in command.values())
