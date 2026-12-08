"""Pinned vectors from docs/RNG_CERTIFICATION.md. If these change, certification is invalidated."""

from __future__ import annotations

import pytest

from licensed_gaming import rng

VECTORS = [
    ("0" * 64, "client", 0, "60e05bd1b195af2f94112fa7197a5c88289058840ce7c6df9693756bc6250f55", 4295),
    ("a" * 64, "client", 0, "ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb", 9701),
    ("a" * 64, "client", 1, "ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb", 7182),
    ("0123456789abcdef" * 4, "alice-lucky", 42,
     "a8ae6e6ee929abea3afcfc5258c8ccd6f85273e0d4626d26c7279f3250f77c8e", 5801),
]


@pytest.mark.parametrize("seed,client,nonce,commitment,result", VECTORS)
def test_vectors(seed: str, client: str, nonce: int, commitment: str, result: int) -> None:
    assert rng.commit(seed) == commitment
    assert rng.roll(seed, client, nonce) == result


def test_combined_client_seed_vector() -> None:
    assert (
        rng.combine_client_seeds("00000000-0000-0000-0000-000000000001", ["alice", "bob"])
        == "6bb0f3b40d35d98be80c00e9aa9f660e3536f725d38202eff9c66249b96803ea"
    )
