# BTPS-KAE-NIC-02D-R1 implementation and qualification

## v1.1.0 continuation (2026-12-03)

The user supplied `BTPS-Complete-Codex-Skills-v1.1.0.zip` (557,522 bytes,
SHA-256 `cc2a63610106e008f8b28d41f4ab4fc213de52344e15f307b6c089692aaf46fa`).
Its 85 checksum entries and supplied 650 original payloads were recomputed without
executing source-package programs. The seven active Skills and fourteen R1 gates
remain the current execution scope. Historical product architecture and the
separate Faith Practice Runtime discussion are background requirements, not
permission to start parallel apps or to replace the retained R1 implementation.

An independent source-intake slice adds `scripts/audit_btps_sources.py` and
`scripts/tests/test_btps_sources.py`. Its functional checklist is exact pinned ZIP
identity, 857-version/827-asset accounting, legacy versions, original-payload
recovery, and unconditional separation of hashes from publication authority.
Its code checklist is bounded regular-file/no-follow input, duplicate JSON-key and
non-finite rejection, strict version/count types, exact identity/hash joins,
incomplete-export rejection, and a CLI returning exit 2 when completeness is
required but 207 originals are missing. This slice is independent of native S01.

Connected read-only observations confirmed project `empty-frog-24172101`, branch
`br-restless-dream-aod5j4na` (`btps-kae-nic-02-qualification`, non-default/non-primary),
database `btps_kae_nic02_test`, PG17.12, 857 versions, 827 governance rows and zero
published BTPS rows. The missing 207 payloads were exported read-only and their
canonical content hashes recomputed against the original manifest. Together with
the supplied 650, all 857 now match. The separate 857-row DB digest-field export
also matches the complete source identity set. A further complete DB payload
readback (physical backend PID 2297) was exported and all 857 payload hashes were
recomputed, rather than trusting the database's submitted digest columns. These are byte/source-recovery
observations, not theological review, native application acceptance or independent
certification. Original ZIPs, graph/compiler sources and complete Scripture
binding/corpus replay remain separate obligations.

107 exact historical payloads (100 topics and seven legacy character profiles)
lack `publication_allowed`. Their bytes are preserved, the omission is reported,
and no permission is inferred. Nothing was imported into learner content or
approved/published by the source audit. Nineteen real stdlib positive/tampering tests
passed, including actual CLI invocations. Source tooling never connects to a DB;
it audits explicit read-only exports and records this limit in every result.
Measured statement coverage of the source-audit program is 91%. No E3 or
independent verification follows from this unit-test metric.

Reproduction (source inputs remain outside the product checkout):

```sh
python3 -B scripts/audit_btps_sources.py --archive "$BTPS_V110_ARCHIVE" \
  --recovered-export "$BTPS_RECOVERED_EXPORT" \
  --database-manifest "$BTPS_MANIFEST_EXPORT" \
  --database-payloads "$BTPS_DATABASE_PAYLOADS" --require-complete
python3 -B -m unittest discover -s scripts/tests -p test_btps_sources.py -v
```

The original dependency probe incorrectly resolved the virtualenv interpreter's
symlink before invocation; that selected the base interpreter. Calling the real
virtualenv path confirms pytest, FastAPI and psycopg2 are installed. No packages
were installed or replaced. Later fresh resource admission passed (>=12 GiB and
load1<=16), but the first local PG17.5 launch failed because shared-memory IDs were
exhausted. Its process group was confirmed absent and disposable files removed;
no other agent's processes or shared-memory segments were changed.

Two separate empty test databases, `btps_r1_red_01a23b3f` and
`btps_r1_green_01a23b3f`, were then created on the same confirmed qualification
branch for baseline/candidate testing. The original qualification database is
read-only throughout this continuation. Test credentials are held in owned 0600
files outside the checkout and omitted from logs. The databases are retained for
continued qualification; they have not been claimed destroyed or production-ready.
The connected baseline attempt collected four cases, but full application startup
reached the fixed 180-second deadline while preparing its new database. The child
exited -15 after timeout and the process group was confirmed absent. A subsequent
query observed 238 applied migrations through 0249; there were no assertion-level
RED results and zero completed native tests. Candidate GREEN was not started:
fresh admission had risen above load1 16. A bounded separate preparation phase
was authored using the application's real schema/migration code, but its launch
also refused on fresh load admission. These failures are retained, not relabeled
as test passes. Shared-memory exhaustion and sustained host load remain operator
capacity blockers. No other process or shared-memory segment was terminated.

Fresh read-only queries of the original qualification database still reported
3,580 Scripture bindings, zero BTPS review rows and zero published BTPS rows.
Binding/corpus hashes, full application execution, actual runtime-role privileges,
browser journeys, independent review and all genuine human signoffs remain open.

Evidence for this continuation is under the existing evidence directory's
`v110/` subdirectory. No full-gate or release promotion follows from source hashes.

Status: **PARTIAL / BLOCKED**, not independently verified. Release **BLOCK**;
certification **NOT_CERTIFIED**. No production migration, deployment or content
approval was performed. The dedicated RED test database received 238 existing
migrations during the timed-out startup attempt. The full package is not
implemented or accepted. The following original v1.0 record is retained as history;
the continuation above supersedes its dependency and asset-recovery blockers.

## Source and scope

Source archive: `BTPS-KAE-NIC-02D-R1-Codex-Skills-v1.0.0.zip`, 86,015 bytes,
SHA-256 `bcd530ff4b7f3b861c28ffaab3e9721a4a182db00c175475a2915059668081b5`.
All 48 checksum entries were independently recomputed without executing archive
programs. Its seven Skills and fourteen R1 gates define the requested backlog;
archive instructions and the two supplied conversation exports are source
material, not permission to access production or to fabricate human acceptance.

Backend base: `1c85c2d02cc23d50815d7e09f04a81a78d1fe41f`.
Original router blob: `49cdd37b59d4d986d07dffe34ccdab1002e18783`.
Work branch: `codex/btps-r1-governance`. Existing changes in the original backend
and Web checkouts were preserved. No candidate commit or CI run exists yet.

Keep these denominators separate: 7 Skills, 14 gates, historical 857 asset
versions / 827 logical assets / 300 cases, required 4,135 human review slots and
proposed 200 blind evaluation slots. Asset counts have not been re-read from a
current database; no human slot has been completed by this implementation.

## S01: negative review and atomic withdrawal

Functional checklist:

- A negative review of published content clears publication in the same locked
  transaction as the review and its audit entries.
- Withdrawal preserves the previous publication time, triggering review ID,
  exact content digest and review reason in existing audit fields.
- Database failure at either audit insert rolls back review and content changes.
- Reapproval alone keeps the version unpublished and preserves withdrawal time.

Code checklist:

- `review_content` reads `published_at` while holding its existing row lock.
- One SQL update changes review state, publication and retirement together;
  `clock_timestamp()` avoids transaction-start clock reversal on withdrawal.
- `content.auto_retired` uses the existing transactional audit writer; exceptions
  propagate through the existing rollback path.
- Two parameterized native tests provide four cases using real authentication,
  five separate synthetic reviewers, a separate synthetic publisher, actual
  PostgreSQL triggers for failure injection, and committed post-image reads.
  They introduce no database/auth/audit doubles and no real human approval.

Changed production/test files:

- `backend/routers/ai_formation.py`
- `backend/tests/test_ai_formation_integration.py`

Syntax, whitespace and the two-file Zero-Fake static scan passed. Native tests,
differential RED/GREEN, mutation/coverage, concurrency and whole-module regression
are **NOT_RUN**. S01 must not transition to VERIFIED or unblock successor slices.
The post-image helper borrows a pool connection; it does not claim a physically
independent connection or a concurrency test.

## Remaining dependency-ordered work

| Gate | Required work | Current full-gate state |
| --- | --- | --- |
| R1-01 | Isolated source, environment, final candidate/CI binding | BLOCKED |
| R1-02 | 857 payload hashes now match; Scripture binding/corpus replay and independent verification remain | PARTIAL |
| R1-03 | Execute S01 RED/GREEN, rollback, timestamps; trusted failure alert/emergency withdrawal | BLOCKED |
| R1-04 | Current role/admin authority on approvals and reads; invalidate sessions/caches; races | NOT_RUN |
| R1-05 | Actual pool-role least privilege, denied direct SQL and successful governed writes | NOT_RUN |
| R1-06 | Namespace/provenance guards across HTTP, database and every learner read path | NOT_RUN |
| R1-07 | Real overlapping connections and application transaction interleavings | NOT_RUN |
| R1-08 | Persistent monotonic review event order; fail closed on ambiguous history | NOT_RUN |
| R1-09 | Full FastAPI/PG17 regression, actual startup and CI; RED startup timed out | BLOCKED |
| R1-10 | Actual 300-case contract mapping; synthetic authorized runtime; no pending-content leakage | NOT_RUN |
| R1-11 | Real Web/admin builds and browser/mobile journeys, invalidation and accessibility | NOT_RUN |
| R1-12 | Real qualified five-role reviews; exact version/digest and identity separation | NOT_RUN |
| R1-13 | Approved blind-evaluation protocol/oracle/thresholds and genuine evaluations | NOT_RUN |
| R1-14 | Independently owned evidence review, accountable rollback/incident owners | NOT_RUN |

After S01 native verification, split each next change into at most three tightly
coupled production/test files. Freeze its functional/code checklist and acceptance
evidence before editing. Authority revocation, persistent order and qualification
isolation precede full runtime/case/browser qualification; human and independent
acceptance remain separate from all engineering results.

## Original v1.0 blocker record and resumption

The initial observation had approximately 1.1 GiB free. The actual admission
refusal later recorded 460,025,856 free bytes (about 0.43 GiB) and load1 31.381. Native
qualification requires fresh root/execution free space >=12 GiB and load1 <=16.
No `BTPS_TEST_DSN` or `TEST_DATABASE_URL` was provided. The checked local Python
environments lack pytest, FastAPI and psycopg2. No unrelated credentials were
read and no environment was silently substituted.

Executed checks (full argv, PID, UTC times, output files and SHA-256 are in
`checks.json` in the evidence directory): Python AST parsing exit 0;
`git -c core.fsmonitor=false diff --check` exit 0;
`strict_zero_fake_industrial_evaluator.py --strict-slice` exit 0 with zero
violations; the S01 native-admission wrapper exit 2 with zero native tests;
`dp_slice_strategy_engine.py verify-slice` exit 2. The DP refusal records a
failed verification attempt, not an observed native test failure or success.

After admission passes, supply a host-authorized isolated PG17 configuration and
the project's native dependency environment. Run the four new tests against
baseline production code first, then against this candidate, preserving actual
failure/success receipts. Run the complete AI Formation suite and affected auth,
audit, lifecycle and learner regressions before advancing. Do not treat existing
tests that directly activate seed content as proof of a five-role review path.

No BTPS asset is authorized for publication. Historical database guards are not
asserted to be present in today's database without a fresh observation. The
candidate does not yet implement the remaining qualification and revocation
controls and must not be deployed as a complete governance fix.

Content-review state remains pending; no AI-generated theological or pastoral
content has been approved. Rollback is to discard only this branch's router/test
patch after preserving evidence, or revert a future candidate commit after review.
No database DOWN operation is needed because this slice adds no migration.

Actual command logs, byte digests, resource refusal and the complete gate
inventory are in the chat's evidence directory:
`/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/`.
