"""Provably fair RNG using commit-reveal.

1. Before any bet, the server draws ``server_seed`` (256-bit CSPRNG) and publishes
   ``commitment = SHA256(server_seed)``.
2. Players contribute their own ``client_seed`` with each bet. When the round locks, all bet
   seeds are folded into one ``client_seed`` -> the server could not have known it when it
   committed, and no single player controls it.
3. ``result = uniform_int(HMAC_SHA256(server_seed, f"{client_seed}:{nonce}:{cursor}"))``
4. After settlement ``server_seed`` is revealed; anyone can recompute steps 1-3.

``uniform_int`` uses rejection sampling so results are exactly uniform (no modulo bias).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

ROLL_SPACE = 10_000  # dice results are 0..9999


def new_server_seed() -> str:
    return secrets.token_hex(32)


def new_client_seed() -> str:
    return secrets.token_hex(16)


def commit(server_seed: str) -> str:
    return hashlib.sha256(server_seed.encode()).hexdigest()


def combine_client_seeds(round_id: object, seeds: Iterable[str]) -> str:
    """Deterministically fold the per-bet client seeds (in bet order) into one round seed."""
    h = hashlib.sha256(str(round_id).encode())
    for s in seeds:
        h.update(b"\x00")
        h.update(s.encode())
    return h.hexdigest()


def _u32_stream(server_seed: str, client_seed: str, nonce: int) -> Iterator[int]:
    key = server_seed.encode()
    cursor = 0
    while True:
        digest = hmac.new(key, f"{client_seed}:{nonce}:{cursor}".encode(), hashlib.sha256).digest()
        for i in range(0, len(digest), 4):
            yield int.from_bytes(digest[i : i + 4], "big")
        cursor += 1


def uniform_int(server_seed: str, client_seed: str, nonce: int, n: int) -> int:
    if not 0 < n <= 2**32:
        raise ValueError("n must be in (0, 2**32]")
    limit = (2**32 // n) * n  # accept only values in a range that is a multiple of n
    for x in _u32_stream(server_seed, client_seed, nonce):
        if x < limit:
            return x % n
    raise AssertionError("unreachable")  # pragma: no cover


def roll(server_seed: str, client_seed: str, nonce: int = 0) -> int:
    return uniform_int(server_seed, client_seed, nonce, ROLL_SPACE)


@dataclass(frozen=True)
class Verification:
    commitment_ok: bool
    client_seed_ok: bool
    result_ok: bool
    recomputed_result: int

    @property
    def ok(self) -> bool:
        return self.commitment_ok and self.client_seed_ok and self.result_ok


def verify(
    *,
    server_seed: str,
    server_seed_hash: str,
    client_seed: str,
    nonce: int,
    result: int,
    round_id: object | None = None,
    bet_client_seeds: Iterable[str] | None = None,
) -> Verification:
    recomputed = roll(server_seed, client_seed, nonce)
    client_ok = True
    if round_id is not None and bet_client_seeds is not None:
        client_ok = hmac.compare_digest(combine_client_seeds(round_id, bet_client_seeds), client_seed)
    return Verification(
        commitment_ok=hmac.compare_digest(commit(server_seed), server_seed_hash),
        client_seed_ok=client_ok,
        result_ok=recomputed == result,
        recomputed_result=recomputed,
    )
