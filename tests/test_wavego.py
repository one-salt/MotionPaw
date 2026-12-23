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

def test_discovery_picks_matching_host(monkeypatch):
    import motionpaw.robot as robot

    def probe(host, timeout):
        return host if host == "192.168.137.49" else None

    monkeypatch.setattr(robot, "_probe_wavego", probe)
    assert robot.discover_wavego(prefix="192.168.137.") == "192.168.137.49"


def test_wavego_link_retries_safe_stop_after_outage():
    link = WavegoLink(lambda *args, **kwargs: None, "http:192.168.137.56")
    reachable = {"value": False}
    sent = []

    def attempt(command):
        sent.append(command)
        if not reachable["value"]:
            raise OSError("network temporarily down")
        return "ok"

    link._send = attempt
    assert link.issue(0, "ARM", "HOLD") == "robot_timeout"
    link.stop(0)  # STOP + the two scheduled retries all fail while offline
    for now in (100, 200):
        link.tick(now)
    assert not link.online and not link.retries
    before = len(sent)
    reachable["value"] = True
    link.tick(700)
    assert link.online
    assert link.action == "STOP"
    assert len(sent) == before + 1
    assert sent[-1] == {"T": 111, "FB": 0, "LR": 0}
