"""The K schedule: how far a Vote moves each Arena Model's Rating as its
Vote count grows."""

import pytest

from models.battle import VoteResult
from service import rating


@pytest.mark.parametrize(
    "vote_count, k",
    [(0, 32), (29, 32), (30, 8), (99, 8), (100, 4), (5000, 4)],
)
def test_k_shrinks_as_an_arena_model_gathers_votes(vote_count, k):
    assert rating.k_factor(vote_count) == k


def test_each_side_moves_by_its_own_k():
    # Equal Ratings: the winner was expected to score 0.5.
    assert rating.new_ratings(1000.0, 1000.0, VoteResult.A, k_a=4, k_b=32) == (1002.0, 984.0)
    assert rating.new_ratings(1000.0, 1000.0, VoteResult.B, k_a=4, k_b=32) == (998.0, 1016.0)
