# RNG technical description (for test-lab submission)

This document describes the random number generation used by `licensed_gaming`. It is written to support an RNG evaluation by an accredited test lab (e.g. GLI-19, iTech Labs, BMM, eCOGRA). It is **not** a certification itself. The operator must obtain certification for the exact build and configuration it deploys.

## 1. Entropy source

* `server_seed = secrets.token_hex(32)`: 256 bits from the OS CSPRNG (`getrandom(2)` on Linux) via Python's `secrets` module.
* A fresh server seed is drawn for every round. Seeds are never reused.

## 2. Commitment (before any bet)

```
server_seed_hash = SHA-256( ascii(server_seed) )          # hex
```

The hash is published when the round opens (`round.opened` event, `GET /v1/rounds/{id}`). The seed itself is stored server-side and is not exposed by any API until the round is settled or cancelled.

## 3. Client seed (fixed at lock)

Each bet carries a player-chosen `client_seed` (1-64 chars `[A-Za-z0-9_-]`, random if omitted). When the round locks:

```
h = SHA-256()
h.update(ascii(round_id))
for each bet ordered by (created_at, id):
    h.update(0x00); h.update(ascii(bet.client_seed))
client_seed = hex(h)
```

The server committed before any player seed existed, and no single player controls the combined seed.

## 4. Outcome derivation

```
stream(cursor) = HMAC-SHA256(key = ascii(server_seed), msg = ascii(f"{client_seed}:{nonce}:{cursor}"))
                 split into eight 32-bit big-endian unsigned integers, cursor = 0, 1, 2, ...
limit  = floor(2^32 / n) * n
result = first x in stream with x < limit, then x mod n
```

For dice `n = 10000` and `nonce = 0` (one outcome per round). Rejection sampling removes modulo bias, so every value in `[0, n)` has probability exactly `1/n`. The rejection probability for `n = 10000` is 6.98e-7 per draw.

## 5. Game mapping (dice)

* Win if `result < target`, with `target` in `[100, 9500]`.
* `multiplier_bp = (10000 - house_edge_bp) * 10000 // target`
* `payout = max(stake, stake * multiplier_bp // 10000)`
* Theoretical RTP = `target/10000 * multiplier`, which equals `1 - house_edge` before integer flooring. The default edge is 1.00%, so RTP is about 99.00%.

## 6. Reveal and verification

On settle, `server_seed` is published (`round.settled` event, `GET /v1/rounds/{id}/verify`), together with the ordered list of bet client seeds. Anyone can recompute steps 2-4. `verify` also reports `commitment_ok`, `client_seed_ok` and `result_ok`.

## 7. Test vectors

These are pinned by `tests/test_rng_vectors.py`. Vector 1 was cross-checked with OpenSSL:
`printf 'client:0:0' | openssl dgst -sha256 -hmac 000…0` → first word `0xfe7c1367` = 4269544295 → `4269544295 mod 10000 = 4295`.

| server_seed | client_seed | nonce | SHA-256(server_seed) | result |
|---|---|---|---|---|
| `"0"×64` | `client` | 0 | `60e05bd1b195af2f94112fa7197a5c88289058840ce7c6df9693756bc6250f55` | 4295 |
| `"a"×64` | `client` | 0 | `ffe054fe7ae0cb6dc65c3af9b61d5209f439851db43d0ba5997337df154668eb` | 9701 |
| `"a"×64` | `client` | 1 | (same) | 7182 |
| `"0123456789abcdef"×4` | `alice-lucky` | 42 | `a8ae6e6ee929abea3afcfc5258c8ccd6f85273e0d4626d26c7279f3250f77c8e` | 5801 |

`combine_client_seeds("00000000-0000-0000-0000-000000000001", ["alice", "bob"])` = `6bb0f3b40d35d98be80c00e9aa9f660e3536f725d38202eff9c66249b96803ea`

## 8. Statistical self-tests shipped with the code

* Chi-square uniformity over 200,000 rolls in 100 bins, at p = 0.001 (`tests/test_rng_fairness.py`).
* No modulo bias for a non-power-of-two `n` (n = 3).
* Monte-Carlo RTP within 4 standard errors of theory for targets 500 / 5000 / 9000.
* CLI: `python -m licensed_gaming.simulation --rounds 1000000 --target 5000`

These are smoke tests. Labs run their own batteries (e.g. Diehard, NIST SP 800-22, TestU01) on raw output. To export raw output for a lab, call `rng.uniform_int` over a range of nonces.

## 9. Operational controls the operator must provide

* Encrypt `gaming_rounds.server_seed` at rest (KMS) and restrict DB access. The column is plaintext in this template.
* Pin and hash the deployed build, because certification covers a specific version.
* Keep `ledger_entries`, `outbox_events` and `gaming_*` tables immutable and retained for the period the licence requires.
* Configure `FLE_GAMING_ALLOWED_COUNTRIES` to the licence footprint and keep `TH` (and any other non-licensed market) in `FLE_GAMING_BLOCKED_COUNTRIES`.
