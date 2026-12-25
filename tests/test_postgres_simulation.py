import pytest

from mandor.postgres_simulation import DualWriteMismatch, DualWriteSimulator


def test_dual_write_matches_canonical_digest():
    simulator = DualWriteSimulator()
    receipt = simulator.write("row-1", {"value": 1, "name": "fixture"})
    assert receipt.digest and simulator.read_equal("row-1")


def test_mismatch_rolls_back_both_replicas():
    simulator = DualWriteSimulator()
    simulator.write("row-1", {"value": 1})
    with pytest.raises(DualWriteMismatch):
        simulator.write("row-2", {"value": 2}, inject_mismatch=True)
    assert "row-2" not in simulator.sqlite.rows
    assert "row-2" not in simulator.postgres.rows
    assert simulator.read_equal("row-1")
