import pytest

from tieline.scoring import decay, strongest_path, tie_strengths


def test_decay_halves_at_half_life():
    assert decay(4.0, age_days=180, half_life_days=180) == pytest.approx(2.0)


def test_decay_zero_half_life_means_no_decay():
    assert decay(4.0, age_days=1000, half_life_days=0) == 4.0


def test_explicit_relations_outweigh_co_mentions():
    evidence = [
        ("a", "b", "explicit", 0),
        ("a", "c", "co_mention", 0),
    ]
    s = tie_strengths(evidence, explicit_weight=3, co_mention_weight=1, half_life_days=0)
    assert s[("a", "b")] == 3
    assert s[("a", "c")] == 1


def test_strengths_accumulate_and_are_undirected():
    evidence = [("b", "a", "co_mention", 0), ("a", "b", "co_mention", 0)]
    s = tie_strengths(evidence, explicit_weight=3, co_mention_weight=1, half_life_days=0)
    assert s == {("a", "b"): 2}


def test_strongest_path_prefers_strong_ties():
    strengths = {("a", "b"): 0.1, ("b", "d"): 0.1, ("a", "c"): 5, ("c", "d"): 5}
    assert strongest_path(strengths, "a", "d") == ["a", "c", "d"]


def test_strongest_path_none_when_disconnected():
    assert strongest_path({("a", "b"): 1}, "a", "z") is None


def test_strongest_path_to_self():
    assert strongest_path({}, "a", "a") == ["a"]
