"""Traffic chooses legal turns with a bounded random share."""
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sim.demand import TURN_RANDOMNESS, turn_probabilities  # noqa: E402


def test_random_turn_share_keeps_rare_legal_turns_active():
    probabilities = turn_probabilities([0.75, 0.15, 0.10])
    assert np.isclose(probabilities.sum(), 1)
    assert probabilities[0] < 0.75
    assert probabilities[1] > 0.15
    assert probabilities[2] > 0.10
    assert np.all(probabilities >= TURN_RANDOMNESS / 3)


def test_turn_probabilities_handle_missing_counts_and_single_route():
    assert np.allclose(turn_probabilities([0, 0]), [0.5, 0.5])
    assert np.allclose(turn_probabilities([1]), [1])

