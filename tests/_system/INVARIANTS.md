# System invariants

#### INV-001 — Bounded context collector defaults

The local wrapper must default to Focused and permanently exclude the
high-volume per-brand BKB JSON/logo tree and both historical labeled-sample
trees. An explicit Include does not override global collector exclusions.

- TestId: `TC-INV-001-001` (Required Static).
- Evidence: local script static contract inspection; global engine pruning
  and actual Windows collection are NOT_VERIFIED by this test.

#### INV-002 — Frozen BIR research inference cannot certify identity

Use only verified training code and checkpoint bytes, the exact frozen BKB, and
explicit local model configuration. Research CatBoost decisions must remain
non-authoritative; missing DINOv2 assets cannot cause network model downloads,
model-level `MATCHED`, or a BKB staging side effect.

- TestIds: `TC-INV-002-001` to `TC-INV-002-005` — Required offline unit.
- TestIds: `TC-INV-002-006` and `TC-INV-002-007` — Advisory checkpoint tests;
  run only when the untracked frozen BIR files, CatBoost, NumPy and Pillow are
  available. A skip is NOT verification of trained-model inference.

#### INV-003 — Canonical native test batch output

The existing runner reports one real test-batch summary, retains failures and
blocked Required cases in the canonical log, and never promotes missing evidence
or per-case progress to PASS. A skip's text cannot change a documented gate.

- TestId: `TC-INV-003-001` — Required Unit; exercise native unittest pass, fail,
  documented Advisory skip and Required blocked cases without per-case spam.
