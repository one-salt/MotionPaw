import pytest

from motionpaw.core import ROOT
from motionpaw.samples import FAULTS
from motionpaw.simulation import read_rows
from tools.acceptance import exercise, fixtures


@pytest.mark.parametrize("case", ["normal", "dropped", "multiple", *FAULTS])
def test_replay(case, monkeypatch):
    def blocked(*args, **kwargs):
        pytest.fail("network activity")

    monkeypatch.setattr("socket.socket", blocked)
    monkeypatch.setattr("socket.getaddrinfo", blocked)
    path = ROOT / "samples" / (case + ".jsonl")
    assert list(read_rows(path)) == fixtures()[case]
    assert len(list(exercise("A6" if case in FAULTS else "A1", case, path))) == 10
