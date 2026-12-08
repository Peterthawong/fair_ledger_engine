"""Offline simulation / statistical checks of the RNG and game economics.

Run: ``python -m licensed_gaming.simulation --rounds 200000 --target 5000``
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

from . import dice, rng


@dataclass(frozen=True)
class SimulationReport:
    rounds: int
    target: int
    stake: int
    wins: int
    total_staked: int
    total_paid: int
    rtp: float
    expected_rtp: float
    win_rate: float
    expected_win_rate: float
    rtp_std_error: float


def simulate_dice(
    rounds: int,
    *,
    target: int = 5_000,
    stake: int = 100,
    house_edge_bp: int = 100,
    server_seed: str | None = None,
    client_seed: str = "simulation",
) -> SimulationReport:
    """Play ``rounds`` independent rounds with one server seed and incrementing nonce."""
    server_seed = server_seed or rng.new_server_seed()
    mult = dice.multiplier_bp(target, house_edge_bp)
    payout = dice.payout_for(stake, mult)
    wins = sum(1 for nonce in range(rounds) if dice.is_win(rng.roll(server_seed, client_seed, nonce), target))
    p = target / rng.ROLL_SPACE
    total_staked = rounds * stake
    total_paid = wins * payout
    # Each round's return is payout/stake with prob p else 0 -> std of mean
    per_round_std = (payout / stake) * math.sqrt(p * (1 - p))
    return SimulationReport(
        rounds=rounds,
        target=target,
        stake=stake,
        wins=wins,
        total_staked=total_staked,
        total_paid=total_paid,
        rtp=total_paid / total_staked,
        expected_rtp=p * payout / stake,
        win_rate=wins / rounds,
        expected_win_rate=p,
        rtp_std_error=per_round_std / math.sqrt(rounds),
    )


def chi_square_statistic(samples: Sequence[int], n: int, bins: int) -> float:
    """Pearson chi-square of ``samples`` (values in [0, n)) against a uniform distribution."""
    if n % bins:
        raise ValueError("n must be divisible by bins")
    width = n // bins
    counts = [0] * bins
    for s in samples:
        counts[s // width] += 1
    expected = len(samples) / bins
    return sum((c - expected) ** 2 / expected for c in counts)


def chi2_critical(dof: int, z: float = 3.09) -> float:
    """Wilson-Hilferty approximation of the chi-square upper quantile (z=3.09 -> p=0.001)."""
    k = 2 / (9 * dof)
    return dof * (1 - k + z * math.sqrt(k)) ** 3


def main() -> None:  # pragma: no cover - CLI
    parser = argparse.ArgumentParser(description="Dice RTP / fairness simulation")
    parser.add_argument("--rounds", type=int, default=100_000)
    parser.add_argument("--target", type=int, default=5_000)
    parser.add_argument("--stake", type=int, default=100)
    parser.add_argument("--house-edge-bp", type=int, default=100)
    args = parser.parse_args()
    report = simulate_dice(args.rounds, target=args.target, stake=args.stake, house_edge_bp=args.house_edge_bp)
    for k, v in asdict(report).items():
        print(f"{k:>18}: {v}")
    seed = rng.new_server_seed()
    samples = [rng.roll(seed, "chi2", i) for i in range(args.rounds)]
    stat = chi_square_statistic(samples, rng.ROLL_SPACE, 100)
    print(f"{'chi2(99 dof)':>18}: {stat:.2f} (critical@0.001 = {chi2_critical(99):.2f})")


if __name__ == "__main__":  # pragma: no cover
    main()
