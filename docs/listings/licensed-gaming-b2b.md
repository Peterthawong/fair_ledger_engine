# One-pager: Licensed Gaming (B2B, licensed operators only)

> Not for public marketplaces. Send it only to operators whose licence you have verified. Replace everything in `[brackets]`.

## Provably fair dice engine with built-in player protection

**For:** online gaming operators licensed in the jurisdictions they serve.
**Model:** software licence. The operator hosts and operates it, holds player funds, and owns regulatory compliance. `[Your company]` does not operate games or process player money.

### Fairness you can prove

* Commit-reveal RNG.
  * Seeds: a 256-bit server seed from the OS CSPRNG, plus player-contributed client seeds.
  * Outcome: HMAC-SHA256 with rejection sampling, so there is no modulo bias.
* A public verify endpoint lets any player recompute any settled round.
* A complete RNG technical description with pinned, OpenSSL-cross-checked test vectors, ready for submission to an accredited test lab (`docs/RNG_CERTIFICATION.md`).
* Statistical self-tests ship with the code: chi-square uniformity, a modulo-bias check, and RTP simulation within 4 standard errors.

### Player protection and jurisdiction controls

* **KYC gate.** No bets or deposits until the operator's KYC provider marks the player verified.
* **Geo-blocking that fails closed.** Both the edge country header and the KYC country are checked. Unknown and Tor locations are blocked, and an allow-list matches your licence footprint.
* **Limits.** Max stake, rolling loss limit (open bets count as full exposure, enforced under a row lock) and deposit limit.
* **Self-exclusion** that can only be extended. Players can only lower their own limits.

### Money integrity

* Double-entry ledger with exactly-once postings (Ledger Core).
* The full potential payout is escrowed at bet time, so settlement can never fail for lack of funds.
* Reconciliation endpoint, an immutable entry history, and a transactional outbox for audit and event streams.

### Tested

[68] automated tests for this package plus [25] for Ledger Core, all run on PostgreSQL in CI.

### What the operator provides

* Certification of the deployed build by an accredited lab.
* KYC/AML provider integration.
* Payment-provider integration.
* Hosting with encrypted secrets.
* Any supplier registration its regulator requires of us. We will cooperate with due diligence.

**Contact:** [name] · [email] · [company registration]

---

*Supply is conditional on verification of the operator's licence. We do not supply operators serving jurisdictions where they are not licensed. Thailand is blocked by default.*
