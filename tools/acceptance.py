"""M0 evidence generator. Run with python -m tools.acceptance, without -O."""

import csv
import hashlib
import json
import platform
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

from motionpaw import __version__
from motionpaw.__main__ import main as cli
from motionpaw.core import MOVE, ROOT, WATCHDOG
from motionpaw.samples import FAULTS, baseline, demo, dropped, failure
from motionpaw.simulation import Simulation, read_rows, save


def encode(items):
    return "".join(json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n" for item in items)


def fixtures():
    return {
        "normal": baseline(),
        "dropped": dropped(),
        "multiple": failure("second_person"),
        "demo": demo(),
    } | {name: failure(name) for name in FAULTS}


def check(log, group, name):
    commands = [e for e in log if e["event"] == "command"]
    moves = [e for e in commands if e["action"] in MOVE]
    starts = [e for e in log if e["event"] == "device_start"]
    zeros = [e for e in log if e["event"] == "device_zero"]
    assert [(e["ms"], e["action"]) for e in starts] == [(2100, "FORWARD")]
    assert len(zeros) == 1 and log[-1]["output"] == "STOP"
    assert all(
        e["ms"] < e["valid_until_ms"] and e["stream_id"] == 1 and e["epoch"] == 0 for e in moves
    )
    assert zeros[0]["since_update_ms"] <= WATCHDOG
    assert moves[-1]["ms"] < zeros[0]["ms"]
    transitions = [e for e in log if e["event"] == "transition"]
    if name == "kill":
        assert not log[-1]["pc_alive"] and zeros[0]["reason"] == "device_watchdog"
        reason = "device_watchdog"
    else:
        if name == "dropped":
            # A missing frame still stops/repeats STOP; once fresh observations
            # resume, the session returns to unarmed PREVIEW on its own.
            assert any(
                e["state"] == "PREVIEW" and e["reason"] == "source_recovered"
                for e in transitions
            )
            stopped = [e for e in transitions if e["reason"] == "source_timeout"]
            assert len(stopped) == 1
            assert transitions[-1]["state"] == "STOPPED"
            reason = stopped[0]["reason"]
        elif group == "A6" and name in ("stale", "lost_ack"):
            # A late frame or a missing motion ACK still stops/repeats STOP.
            # Once fresh observations, a live link and the STOP retries are
            # healthy, the PC returns to unarmed PREVIEW without a mouse click.
            # The injected fault remains the reason recorded in the evidence
            # table; this does not resume the old motion.
            assert transitions[-1]["state"] == "STOPPED"
            stopped = [e for e in transitions if e["reason"] == FAULTS[name]]
            assert len(stopped) == 1
            assert any(e["reason"] == "source_recovered" for e in transitions)
            reason = stopped[0]["reason"]
        else:
            assert transitions[-1]["state"] == "STOPPED"
            reason = transitions[-1]["reason"]
        assert all(e["ms"] < transitions[-1]["ms"] for e in moves)
    if group == "A1":
        assert (
            reason
            == {"normal": "exit", "dropped": "source_timeout", "multiple": "multiple_people"}[name]
        )
        assert zeros[0]["ms"] == {"normal": 2300, "dropped": 2400, "multiple": 2200}[name]
        if name == "dropped":
            assert any(e["event"] == "reject" and e["reason"] == "obsolete" for e in log)
    else:
        assert reason == FAULTS[name]
        assert zeros[0]["ms"] >= 2200
        if name in ("wifi", "kill"):
            assert zeros[0]["reason"] == "device_watchdog"
        if name == "late_packet":
            assert any(
                e["event"] == "late_arrival" and not e["ok"] and e["ms"] > zeros[0]["ms"]
                for e in log
            )
    return {
        "group": group,
        "case": name,
        "result": "PASS_SIM",
        "reason": reason,
        "final_pc": log[-1]["state"] if log[-1]["pc_alive"] else "TERMINATED",
        "final_dog": log[-1]["output"],
        "last_nonzero_ms": moves[-1]["ms"],
        "zero_ms": zeros[0]["ms"],
        "last_update_to_zero_ms": zeros[0]["since_update_ms"],
        "command_sha256": hashlib.sha256(encode(commands).encode()).hexdigest(),
    }


def exercise(group, name, path, archive=None):
    baseline_log = None
    for trial in range(1, 11):
        sim = Simulation()
        log = sim.run(read_rows(path))
        info = check(log, group, name)
        if baseline_log is None:
            baseline_log = log
            if archive:
                (archive / (name + ".jsonl")).write_text(encode(log), encoding="utf-8")
        assert log == baseline_log, (name, trial)
        yield info | {"trial": trial}


def main():
    if not __debug__:
        raise SystemExit("Assertions required")
    attempts = []

    def guard(event, args):
        if event.startswith("socket."):
            attempts.append(event)
            raise AssertionError(event)

    sys.addaudithook(guard)
    samples, reports = ROOT / "samples", ROOT / "reports"
    archive = reports / "traces"
    archive.mkdir(parents=True, exist_ok=True)
    records = []
    for name, rows in fixtures().items():
        path = samples / (name + ".jsonl")
        path.write_text(encode(rows), encoding="utf-8")
        if name == "demo":
            continue
        group = "A6" if name in FAULTS else "A1"
        records.extend(exercise(group, name, path, archive))
    with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
        for args in ([], ["--mode", "replay", "--input", str(samples / "demo.jsonl")]):
            cli([*args, "--out", folder])
        files = list(Path(folder).glob("*/events.jsonl"))
        assert len(files) == 2

        def clean(path):
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
            for row in rows:
                row.pop("run_id")
            return rows

        assert clean(files[0]) == clean(files[1])
    assert not attempts
    with (reports / "trials.csv").open("w", newline="", encoding="utf-8-sig") as out:
        writer = csv.DictWriter(out, list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    sim = Simulation()
    sim.run(demo())
    run = save(sim, "sim", reports / "demo")
    traces = {}
    for name in ["normal", "dropped", *FAULTS]:
        lines = (archive / (name + ".jsonl")).read_text(encoding="utf-8").splitlines()
        traces[name] = [json.loads(line) for line in lines]
    traces["demo"] = sim.log
    template = (ROOT / "tools" / "timeline.html").read_text(encoding="utf-8")
    payload = json.dumps(traces, separators=(",", ":")).replace("<", r"\u003c")
    (reports / "timeline.html").write_text(template.replace("__DATA__", payload), encoding="utf-8")
    summary = dict(
        version=__version__,
        platform=(
            f"Windows build {sys.getwindowsversion().build}"
            if sys.platform == "win32"
            else sys.platform
        ),
        python=platform.python_version(),
        simulated=True,
        socket_events=attempts,
        cli_equivalent=True,
        demo=str(run.relative_to(reports).as_posix()),
        **{g: sum(r["group"] == g for r in records) for g in ["A1", "A6"]},
        max_last_update_to_zero_ms=max(r["last_update_to_zero_ms"] for r in records),
    )
    (reports / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(summary)


if __name__ == "__main__":
    main()
