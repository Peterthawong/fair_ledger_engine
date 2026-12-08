from __future__ import annotations

import collections

import pytest

from licensed_gaming import dice, rng
from licensed_gaming.simulation import chi2_critical, chi_square_statistic, simulate_dice


def test_commit_and_verify_roundtrip() -> None:
    seed = rng.new_server_seed()
    commitment = rng.commit(seed)
    bet_seeds = ["alice", "bob", "carol"]
    client = rng.combine_client_seeds("round-1", bet_seeds)
    result = rng.roll(seed, client, 0)

    v = rng.verify(
        server_seed=seed, server_seed_hash=commitment, client_seed=client, nonce=0, result=result,
        round_id="round-1", bet_client_seeds=bet_seeds,
    )
    assert v.ok


def test_verify_detects_tampering() -> None:
    seed = rng.new_server_seed()
    commitment = rng.commit(seed)
    result = rng.roll(seed, "c", 0)

    assert not rng.verify(server_seed=rng.new_server_seed(), server_seed_hash=commitment, client_seed="c", nonce=0,
                          result=result).commitment_ok
    assert not rng.verify(server_seed=seed, server_seed_hash=commitment, client_seed="c", nonce=0,
                          result=(result + 1) % rng.ROLL_SPACE).result_ok
    assert not rng.verify(server_seed=seed, server_seed_hash=commitment, client_seed="c", nonce=0, result=result,
                          round_id="r", bet_client_seeds=["x"]).client_seed_ok


def test_roll_is_deterministic_and_input_sensitive() -> None:
    seed = "a" * 64
    assert rng.roll(seed, "client", 7) == rng.roll(seed, "client", 7)
    outcomes = {rng.roll(seed, "client", n) for n in range(50)}
    assert len(outcomes) > 40  # different nonces -> different results


def test_client_seed_order_matters() -> None:
    assert rng.combine_client_seeds("r", ["a", "b"]) != rng.combine_client_seeds("r", ["b", "a"])
    assert rng.combine_client_seeds("r1", ["a"]) != rng.combine_client_seeds("r2", ["a"])


@pytest.mark.slow
def test_roll_distribution_is_uniform_chi_square() -> None:
    seed = rng.new_server_seed()
    samples = [rng.roll(seed, "chi2", i) for i in range(200_000)]
    assert min(samples) >= 0 and max(samples) < rng.ROLL_SPACE
    stat = chi_square_statistic(samples, rng.ROLL_SPACE, bins=100)
    assert stat < chi2_critical(99), f"chi2={stat:.1f} exceeds p=0.001 critical value"


def test_uniform_int_has_no_modulo_bias_for_awkward_n() -> None:
    # n=3 does not divide 2**32; naive `x % 3` would be (very slightly) biased.
    seed = rng.new_server_seed()
    counts = collections.Counter(rng.uniform_int(seed, "c", i, 3) for i in range(60_000))
    stat = chi_square_statistic([k for k, c in counts.items() for _ in range(c)], 3, 3)
    assert stat < chi2_critical(2)


@pytest.mark.slow
@pytest.mark.parametrize("target", [500, 5_000, 9_000])
def test_simulated_rtp_matches_house_edge(target: int) -> None:
    report = simulate_dice(150_000, target=target, stake=10_000, house_edge_bp=100)
    assert report.expected_rtp == pytest.approx(0.99, abs=1e-3)
    # within 4 standard errors of the theoretical RTP
    assert abs(report.rtp - report.expected_rtp) < 4 * report.rtp_std_error
    assert abs(report.win_rate - report.expected_win_rate) < 0.01


def test_dice_multiplier_and_payout() -> None:
    assert dice.multiplier_bp(5_000, 100) == 19_800  # 1.98x
    assert dice.payout_for(100, 19_800) == 198
    assert dice.payout_for(1, 10_421) == 1  # never pays less than the stake on a win
    assert dice.is_win(4_999, 5_000) and not dice.is_win(5_000, 5_000)
    with pytest.raises(Exception):
        dice.multiplier_bp(9_999, 100)
