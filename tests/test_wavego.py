import time

from motionpaw.robot import AutoWavegoLink, WavegoLink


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


def _auto_link():
    found = {"host": "192.168.137.56"}
    reachable = {"value": True}
    sent = []
    link = AutoWavegoLink(lambda *args, **kwargs: None, timeout=0.02, discover=lambda: found["host"])
    link.discovery_grace_ms = 50
    link.discovery_interval_ms = 80

    def send(command):
        sent.append((link.endpoint, command))
        if not reachable["value"]:
            raise OSError("temporarily offline")
        return "ok"

    link._send = send
    return link, found, reachable, sent


def _pump(link, now, predicate):
    limit = time.monotonic() + 2
    while not predicate():
        assert time.monotonic() < limit
        link.tick(now)
        time.sleep(0.005)


def test_auto_link_discovers_late_robot_and_follows_new_dhcp_address():
    link, found, reachable, sent = _auto_link()
    stop = {"T": 111, "FB": 0, "LR": 0}

    # No robot at startup: scanning is asynchronous and never blocks tick().
    found["host"] = None
    link.tick(0)
    started = time.monotonic()
    while link.discovering:
        link.tick(0)
        assert time.monotonic() - started < 2
        assert not sent
        time.sleep(0.005)
    assert sent == []
    assert link.endpoint == ""
    assert not link.online
    assert link.discovery_failures == 1

    # The robot appears later: the next scheduled scan discovers it and
    # confirms the address with STOP before claiming the link is online.
    found["host"] = "192.168.137.56"
    _pump(link, 80, lambda: link.endpoint == "http:192.168.137.56" and link.online)
    assert sent[-1] == ("http:192.168.137.56", stop)

    # A later command times out; the old lease is stale.  After the grace
    # period the link rescans in the background and follows the new DHCP IP.
    reachable["value"] = False
    link._try_stop(100)
    assert not link.online
    link.tick(100)
    assert not link.discovering
    found["host"] = "192.168.137.244"
    reachable["value"] = True
    link.tick(160)
    assert link.discovering
    _pump(link, 180, lambda: link.endpoint == "http:192.168.137.244" and link.online)
    assert ("http:192.168.137.244", stop) == sent[-1]
    assert link.discovery_failures == 1
