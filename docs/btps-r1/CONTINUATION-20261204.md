# BTPS v1.1.0 implementation continuation — 2026-12-04

## Distinct native host profile: 74 frozen cases pass; Docker remains blocked

No production business logic or any of the34 previously pinned source/test files
changed in this continuation. The runnable work addressed the pending native
qualification. A fixed read-only probe on the original owned Docker PG17 measured
20 distinct backend connections: median39.5ms connection and0.193ms same-connection
query time. This observation justified one conditional unchanged74-case replay;
it again reached180seconds (`scenario-age-band/harden-d087b7e2fc`) with confirmed
owned group/container cleanup. Original Docker341 stays267 PASS/74 BLOCKED.
The probe does not establish the cause of the deadline or stable performance.

The installed ARM64 macOS PostgreSQL17.5 binary provides a distinct local host
profile. Actual IPC inventory now had no shared-memory segments, unlike the old
56-byte shmget exhaustion. The first new host startup failed with PostgreSQL's
explicit locale/multithreading diagnostic. Setting process LC_ALL=C/LANG=C fixes
that startup while retaining the database builtin C.UTF-8 locale. A subsequent
attempt refused before any phase at508833792 free bytes, below the unchanged
536870912-byte minimum. That zero-phase refusal is not a failed test or pass.
All failures, including the diagnostic driver's missing-time import, are retained.

Both actual host campaigns run the entire unchanged source-shape74 module on
real Uvicorn HTTP and PostgreSQL17.5. The first completed in101.34seconds. A
read-only audit then found a potentialP2 in the operator: it could preserve PASS
after an abnormal postmaster exit. The current three-file hardening requires
strict integer0 exits for both pytest and PostgreSQL, checks log bounds, and
independently checks observer errors in the parent. Nine pure completion-predicate
tests pass; an exact old-exit-expression replay accepts postmaster exit1 while
the new predicate rejects it. This is decision-only falsification, not native
database shutdown fault injection. The first actual campaign exited0 cleanly
and did not trigger the defect. Byte-count/SHA artifact indexes supplement it.

After fresh admission passed again, the current hardened operator completed
`runtime-latency/host74-d7c20acbf6`:74 unique frozen cases, zero failures/errors/
skips,148 actual SQL postimages,71.10seconds including preparation/shutdown.
Worker47023, pytest47053 and postmaster47043 share the enclosing owned group;
pytest/postmaster exit0, the group is confirmed absent, private table counts are0,
and the owned temporary cluster/socket/password files are removed. Exact source,
tool, raw log, JUnit and SQL evidence is byte-bound. No packages were installed,
foreign shared-memory segments changed, PostgreSQL role privileges weakened,
or HTTP5/phase180/cleanup10 limits increased.

This host profile uses a0700 private Unix socket, no TCP listener, SCRAM-SHA-256
authentication and unchanged builtin C.UTF-8 database locale. fsync, full-page
writes and synchronous commit are on. It is an operator-trusted local host
environment, not a rootless Linux container, OS sandbox, production runtime-role
qualification or independent environment. Its success cannot relabel the original
Docker profile. The new read-only reconciliation covers the exact frozen341-case
set across distinct local profiles:267 retained source-bound passes plus74 fresh
host cases,298 native/43 whitebox, with no duplicated or omitted cases. It does
not mean341 fresh tests, a single-environment341 pass, or a passed original global
DP gate. The previous119-script regression is retained unchanged; the9 new pure
predicate tests are separate and are not added to the business denominator.

Remaining dependent business slices do not advance through the blocked original
runtime/global gate. Need a responsive qualified original Linux profile or an
owner-accepted exact replacement and its affected global qualification; preserve
the separate failed profile and genuine evidence requirements. Root capacity
fluctuated below512MiB and recovered for the last actual admission; this is not
stable capacity assurance. Whole source/product acceptance, protectedS02,
compiler/serialization, genuine role/guardian/human/browser/device/independent
acceptance remain open or NOT_RUN. Source7/14/857/827/300/4135/200 denominators
are unchanged. Actual automatically rejected authentication query-fault work
remains NOT_RUN with no retry/rephrasing/reassignment. Whole goal PARTIAL/BLOCKED,
release BLOCK, certification NOT_CERTIFIED. Following sections retain history.

## Native locality prerequisites: fenced image inventory, not a74-case pass

The three-file NATIVE-LOCALITY-FENCE slice adds the explicit operator CLI
`scripts/qualify_btps_locality.py` and two test modules. Old wait-log analysis
found14 sampled leaf frames in psycopg2.connect, among many other waits. The
frozen fixture creates a new physical connection per database access. These are
diagnostic leads, not a proven cause of the source-shape74 deadline.

The CLI inventories only two exact already-cached image digests, using fixed
Python executables and fixed module-name/site-path probes. It performs no pull,
package installation, provider call, source test execution or worker activation.
Before launch it verifies actual image/name/owner, UID65534, fixed entrypoint/
argv/workdir, read-only root, no network/host binds/published ports/devices, dropped
capabilities and fixed CPU/memory/PID ceilings. Fresh existing resource admission
and shared cleanup/exclusive native locks are required. Docker CLI phases are
bounded at30seconds with10second owned-group cleanup; original business HTTP5/
phase180 limits are unchanged. The CLI always leaves source_acceptance=NOT_RUN
and exits2; module presence cannot create qualification or execution authority.

A read-only adversarial audit identified aP1 defect in the exploratory operator:
an unknown nonzero Docker inspect result could clear its resource fence and
report absence. No such actual miscleanup is claimed to have occurred. The new
implementation only releases a fence on an exact named missing-resource response.
Unreachable/denied/malformed/foreign observations, changed daemon identity and
unconfirmed process groups remain fenced. A process fence prevents another launch
from overwriting the uncertain group; delete requires exact ownership/program/
policy checks. Daemon identity is checked before cleanup as an observation,
not an atomic or cryptographic daemon-attestation guarantee.

The pre-hardening draft genuinely accepted three changed entrypoint/argv/workdir
cases: baseline RED1 with3 failed subtests is retained, including a source-pinned
disposable baseline execution with a positive child PID. Current13 operator unit
methods and their hash-seed42 repeat pass with frozen test bytes. The complete
scripts subtree regression passes119 tests; these include the13 and are separate
from the341 native business denominator. Canonical DP slice/global receipts pass
for this bounded tool only. Initial failures are preserved: zero-phase probe API
argument error; scripts regression with missing source-fixture environment; a
path-diagnostic test using a symlinked default temporary parent. Explicit pinned
source fixtures and an owned canonical TMPDIR correct the latter configuration
issues without weakening assertions or editing the frozen test bytes.

Current-source `native-locality/repository-probe-05/receipt.json` records17 actual
Docker CLI phases. Its first amd64 image ran as UID65534 and returned PID-bearing
Python3.12.3 metadata with all11 requested modules absent from the fixed searched
paths. A real readonly query against an absent owned Unix socket, while the
actual owned container still existed, was rejected as unknown; fence bytes stayed
unchanged and a subsequent real-daemon inspection confirmed the resource identity.
The second image was not launched: fresh load1=81.916 exceeded the original64
limit. The whole probe remains FAILED_OR_NOT_RUN with source acceptance0 and
confirmed owned cleanup. A separate current-source attempt refused at load146.072
before all phases. Earlier draft probes of the arm64 fixed executable exited127;
they are historical inventory, not current-source worker or source-test evidence.

The fixed profiles therefore do not supply a qualified Python3.11.18/Linux SDK
environment for the frozen74 tests. The inventory is not an exhaustive search
of all filesystem locations, image packages or remote runners. No Linux74 test
campaign, host-timeout repair or independent environment acceptance is claimed.
No foreign running task, Docker resource, proxy setting or production database
was changed to obtain these observations.

Current-source combined unit/native-observation coverage is167/185 statements
(90.27%),48/62 branches (77.42%), with zero excluded lines. Initial coverage runs
with an incorrect module selector collected no native trace; those files remain
and were not used to claim coverage. Unknown-resource transport doubles exercise
unit logic and real temporary fence files only; the separate actual Docker
negative control is recorded with its own scope. New local tooling evidence
does not close source acceptance or independent certification.

All prior31 source/test pins remain identical; only the three claimed tooling
files are added. The original341 business cases remain267 passed/74 BLOCKED;
original5-second HTTP and180-second phase failures are preserved. Source package
7 Skills/14 gates/857 versions/827 latest assets/300 teaching scenarios/4135 human
review slots/200 blind slots are unchanged. Complete source semantics, genuine
role/guardian reviews, protectedS02, original compiler/serialization/oracles,
browser/device/independent acceptance and latency stability remain open or
NOT_RUN/NOT_ESTABLISHED. Actual rejected authentication query-fault work remains
NOT_RUN without retry/rephrasing/reassignment. Whole goal stays PARTIAL/BLOCKED,
release BLOCK, certification NOT_CERTIFIED. Following sections retain historical
source-generation evidence.

## Scenario row ages: implemented locally; affected regression remains blocked

The two-file SCENARIO-AGE-BAND slice changes only _approved_scenarios and adds
one frozen native test module. Its existing SELECT now also reads age_bands_json;
approval/publication/retirement predicates are unchanged. Each current row must
contain an array of exact canonical LearnerContextV1 age strings, without coercion.
Malformed metadata returns constant409 before projection. A scenario must satisfy
both current saved-age membership in the row metadata and the existing entry
audience rule. Valid empty/excluded age lists have no eligible scenarios; duplicate
valid ages do not broaden eligibility. Explicit stops remain available. Signatures,
all other top-level router ASTs, owner/auth/audit logic and production flags are
unchanged. The canonical batch10 declaration excludes0_6: it now excludes that
age even when an entry has an elementary tag. The pinned static policy observation
records this compatibility boundary, not genuine content approval.

Native GREEN53 (`scenario-age-band/green-b9ab63773d`) passes with106 full SQL
record/audit/content postimages, positive PostgreSQL PIDs and confirmed cleanup.
It covers excluded/empty row ages, eight malformed metadata shapes, exact/multiple/
duplicate matches, independent audience rejection, unpublished filtering, explicit
stops and a real version-bound context-age PATCH. New53 also pass under hash seed42
in `harden-8d0e48b886` (PID39696, exit0,134.96seconds). DP slice receipt
940b9013dd7f45dcec914b7f records actual child91898 and test child92080, exit0.
Router SHA-256 is
`ca4be568c550127349aa3feab402053a279a34f58a09d79eeed5aca86dd62804`.

Baseline RED6 (`red-8096729a06`) contains actual wrong-age exposure/start/choice
and malformed-object acceptance. The observer initially failed on an unexpected
literal AssertionError prefix; its FAILED_OR_BLOCKED receipt and raw driver/log/
JUnit remain untouched. A supplemental byte-bound reconciliation verifies those
same six genuine assertion failures and12 SQL images without rerunning tests or
changing assertions. Its final private-table count query was NOT_RUN because the
observer stopped first; owned process/container cleanup was confirmed. The current
observer parser only normalizes that literal message prefix.

**The required current regression is not passed:267/341 unique cases pass,74 are
BLOCKED.** The first full attempt retained a20-pass/1-HTTP-ReadTimeout failure in
the existing managed21 profile (PID15976,155.94seconds). Its unchanged5-second
request and180-second phase limits remain. A passive SHA-bound observer then
replayed that21-case group successfully (PID32851,107.19seconds), collecting only
PG state/wait metadata and thread stacks. It changes no request, authentication,
query result, timeout or test assertion, and reads no SQL text. This replay does
not establish latency stability or the cause of the earlier failure. A separate
host observation measured load1=33.78 within the unchanged formal load64 gate;
that observation cannot establish causation.

The subsequent existing source-shape74 profile reached its180-second limit
(PID34312, exit-15, timedOut=true), with observed group/container cleanup but no
final JUnit. Its entire74-case set remains BLOCKED; partial console progress is
not counted as a passed suite. No timeout increase, test deletion or workload
split was used to hide this refusal. The remaining53+multi-owner1
were executed. `regression-341-partial.json` and `frozen-case-catalog-341.json`
retain the full old288+new53 denominator:267 passed unique cases are213 byte-bound
previously executed passes plus54 fresh executions, comprising224 local native
and43 whitebox cases. The missing set is exactly source-shape74. All failed DP
outputs remain, and the conservative partial DP exits2. A later host observation
measured load1 falling to12.27. One conditional74-case attempt, with the same
passive observer and unchanged5/180-second limits, also reached180seconds
(PID56997, exit-15, timedOut=true), with no final JUnit and confirmed cleanup.
`regression-341-final.json` revalidates267 passes and records74 BLOCKED; the final
DP also exits2. This last attempt completed zero qualified fresh cases, so its
newly attempted74 never become a pass. There is no341-PASS claim. Lower measured
host load did not establish the cause or resolve the fixed-profile deadline.

Six selected AST mutants remove container/canonical/membership/audience checks,
replace AND with OR, or use a fixed adult age. Native receipt
`selected-guards-4d0fa61406/receipt.json` binds actual imported subject bytes and
precise semantic failures3/3/3/6/2/3; the unmutated14-case control passes. This is
6/6 selected guards, not whole-diff mutation coverage. All5 changed mapped
executable statements are covered. Fresh static validation covers31 repository
Python files and16 operator programs with zero violations; whitespace passes.
A separate read-only adversarial review found no new P0-P3 issue and checked
recovery boundaries, original failures and exact partial-catalog accounting.

This qualifies stored row-age enforcement only. Metadata authenticity, complete
role/guardian eligibility, text/source/hash/provenance qualification, atomic
content retirement, raw-content and other source paths, direct SQL privileges,
legacy/client revocation and production performance remain unestablished.
Responsive native capacity and diagnosis of the timeouts are required before
the unchanged74-case gate can pass. Preserve current failures and limits; do not
substitute old-router evidence for this current-source native execution. Original
7 Skills/14 gates/857 versions/827 latest assets/300 teaching scenarios/4135 human
review slots/200 blind slots are unchanged. Protected S02, original compiler/
serialization/oracles and genuine human/browser/device/independent acceptance
remain open or NOT_RUN. Whole-diff mutation is NOT_MEASURED, latency stability
NOT_ESTABLISHED. The actual automatic-review rejection of new authentication
query-fault work remains binding without retry/rephrasing/reassignment. Whole
goal stays PARTIAL/BLOCKED, release BLOCK and certification NOT_CERTIFIED.
Prior document/contract/operator generations are preserved in the historical map.
Following sections retain historical source-generation results.

## Scenario source shape: validate before filtering or projection

The two-file SCENARIO-SOURCE-SHAPE slice changes only _approved_scenarios and
adds one frozen native test module. Each current query row must have an object
root with an explicit scenarios list. Every entry must be an object; id, title,
trigger and formation_tension must be strings, and audience/safe_outcomes must
be arrays containing only strings. Validation precedes audience filtering, so a
malformed unselected entry cannot be silently skipped while returning a partial
catalog. Missing/wrong types cause constant409 through list, start and managed
progress before exposure or record/audit mutation. No coercion or success
fallback is introduced. Explicit empty collections retain prior empty/404/409
behavior. Valid projections, ignored extra metadata, unpublished-content filtering
and skip/safety_interrupt remain compatible. All35 literal SQL statements, owner,
audit/auth functions, signatures and other top-level router ASTs are unchanged.

`scenario-source-shape/red-9c7875bfb4` retains six genuine baseline failures:
list/start JSON-null roots500; list string-audience/outcomes200; start malformed
audience404 and malformed outcomes201. GREEN74 (`green-0fdf68166a`) passes20
malformed shapes across all three routes, unselected malformed entries, valid
extra metadata, empty collections, unpublished malformed content and both stop
actions. Its148 full record/audit/content SQL postimages include positive PG PIDs.
All refusal postimages are identical, and valid mutations preserve all other
rows and create the expected single audit. Final private tables are empty; owned
process groups/container/network cleanup is confirmed. Synthetic content flags
are not genuine human approval or source-content qualification.

Final `scenario-source-shape/regression-288.json` contains288 unique cases bound
to router `dbbe0e34852fd872b10621ee40d6d58304d077e0d93b75460e12bd36d9632516`.
The original214 catalog is an exact subset, with only new74 added. The tiers
remain245 bounded local native/43 whitebox across11 sequential profiles/processes,
with zero errors/skips; new74 also pass under hash seed42. DP slice receipt
6639ec4f089cb98fe51f01c0 and global8db97515ab1b63af4478e5a8 retain actual child
PIDs85794/86201, exit0, source/log/JUnit bindings and observed cleanup. Existing
frozen tests and the exact source-bound current-admin fixture plugin are unchanged.

Six fixed AST mutants remove root, entry, scalar, array-container or array-element
checks, or skip unselected entries before validation. Native receipt
`selected-guards-82aafd01f5/receipt.json` binds actual imported mutant bytes and
precise assertion failures2/2/3/3/3/3; the unmutated16-case control passes, with
zero errors/skips. This is6/6 selected guards, not a whole-diff mutation score.
All13 changed executable statements are covered. Static validation covers30
repository Python files and14 operator programs with zero violations; whitespace
passes. A separate read-only adversarial source/evidence review found no new
P0-P3 defect and confirmed canonical seed20 shape compatibility. That seed check
is static compatibility, not runtime acceptance of the source teaching corpus.

Only projected structural types are qualified. Text quality, length constraints,
full source schemas, content ID/hash/provenance authenticity, genuine human
reviews, role/guardian identity, atomic content-retirement fencing, direct SQL
privileges, legacy-session/client revocation and independent production evidence
remain unestablished. The existing raw-content endpoint and non-scenario source
schemas are outside this slice. Whole-diff mutation stays NOT_MEASURED. Original
7 Skills/14 gates/857 versions/827 latest assets/300 teaching scenarios/4135 human
review slots/200 blind slots remain in scope; teaching scenarios are not executable
acceptance cases. Protected S02, original compiler/serialization/oracles and genuine
human/browser/device/independent acceptance remain open or NOT_RUN. The actual
automatic-review rejection of new authentication query-fault work remains binding,
without retry/rephrasing/reassignment. Whole goal stays PARTIAL/BLOCKED, release
BLOCK and certification NOT_CERTIFIED. Prior document/contract bytes are preserved
in the current historical binding map; following sections retain historical claims.

## Managed session continuation: current eligibility and pinned version

The two-file MANAGED-SESSION-ELIGIBILITY slice narrows continuation for sessions
whose server-stored batch_id is10. After existing owner/revision/status/history
validation and before UPDATE/audit, non-stop choices require the latest owned
learner context, its strict stored consent flags, and an eligible currently
approved/published/non-retired scenario with the original ID and content version.
Missing context or lost eligibility returns constant409 with no domain effects.
Narrow semantic source-shape exceptions also deny409; database/authentication
exceptions are not converted into success. Existing shared transaction locking
coordinates context writes. Explicit skip and safety_interrupt bypass this new
progress check so withdrawal does not remove the existing stop actions. Existing
history/revision/status rules still apply. Legacy batchNULL private sessions
retain their prior behavior. A newer publication never rewrites an existing
session's version, and explicit version-bound context correction can restore it.

`managed-session-eligibility/red-a01ec81ca0` preserves six actual200!=409 failures
for deleted context, withdrawn consent, changed age, retired/pending content and
replacement version. Native GREEN21 (`green-70e530d2a2`) passes all five normal
progress choices, four withdrawal/stop pairs, stopping after retirement, keeping
the original version when a newer one is available, latest-context rejection,
explicit correction/recovery and malformed source JSON null. Its46 complete SQL
record/audit/content postimages include positive PostgreSQL PIDs. The real pending
choice UPDATE interleaving observes distinct API/blocker PIDs and actual waiting
locks: competing DELETE returns409; after release DELETE succeeds, and the next
choice refuses without mutation. Private tables are empty and owned resources
are confirmed absent after cleanup. Fixtures carry synthetic review flags; they
are not genuine human content approvals.

Final `managed-session-eligibility/regression-214.json` binds214 unique cases to
router `ed3bb1b38fc43f54ad87231b7207fa725d47f34e29e32c425bc04fce8b07ef76`:
the original193 plus new21, across ten fixed sequential profiles/processes.
There are171 bounded local native and43 whitebox cases, with zero errors/skips.
New21 also pass under hash seed42. DP slice receipt06f79b8ad7d3fee7b6714f15 and
global receipt2772674e3ae39127f4c9f649 record actual child PIDs83114/83726, exit0,
source digests and clean observed groups. Older frozen tests and the exact
source-bound current-admin fixture plugin are preserved unchanged. Main/auth
source and every other top-level router AST/signature are unchanged by this slice.

Five fixed AST mutants remove the managed guard, drop version matching, remove
the stop exemption, inspect only the first eligible candidate, or remove malformed
source exception mapping. `selected-guards-b290a1649e/receipt.json` binds actual
imported mutant bytes and real failing assertions6/1/4/1/1; its unmutated12-case
control passes. These are5/5 selected guards, not whole-diff mutation coverage.
All11 changed executable statements, including the modified multiline SELECT,
are covered. Static validation covers29 repository Python files and13 operator
programs with zero violations; whitespace passes. Initial standalone diagnostic
scripts mishandled nullable AST returns and a DP field name; corrected checks did
not change production, tests, raw runtime results or frozen assertions.

A separate read-only adversarial review found no introduced P0-P3 defect and
checked the canonical21/RED6 source, logs, JUnit, SQL postimages and interleaving.
This remains local engineering review. The eligibility query is a snapshot:
concurrent content-retirement fencing, content ID/provenance/hash authenticity,
full role/schema qualification, legacy-session consent qualification, client
cache revocation, direct SQL least privilege and genuine guardian identity are
not established. Only source JSON null is the new malformed-source native case;
this does not qualify every malformed shape or inject database/auth query faults.

Previous document/contract bytes are immutable in this slice's historical binding
map; prior receipts are not rewritten. All7 Skills/14 gates/857 versions/827 latest
assets/300 teaching scenarios/4135 human slots/200 blind slots remain in scope.
The300 teaching scenarios are not executable acceptance cases. Whole-source,
protected S02, original compiler/serialization/oracles, genuine human/browser/
device/independent acceptance and whole-diff mutation remain open or NOT_RUN /
NOT_MEASURED. The actual automatic-review rejection of new authentication
query-fault work remains binding, without retry/rephrasing/reassignment. Whole
goal stays PARTIAL/BLOCKED; release BLOCK and certification NOT_CERTIFIED.
Following sections retain historical source generations, not current-router claims.

## Context transactions: shared consumers and exclusive mutations

Two dependency-ordered slices add cooperative PostgreSQL transaction coordination
and multi-owner purge qualification. The first changes one production file and
adds two frozen test files; the second adds one qualification test without more
production changes. A fixed versioned canonical tenant/email key selects shared
or exclusive advisory transaction locks. Consumers and non-context creation use
shared locks so original overlapping INSERT/idempotent replay remains compatible.
Context creation, record update/transition/delete/delete-all and affected purge
owners require exclusive locks. Choice mutation uses the shared boundary. Try-lock
contention returns constant409 without automatic retry or partial effects; commit,
rollback and connection cleanup release locks. These are database coordination
locks, not capability/authorization permits. Hash collisions may conservatively
contend and cannot grant access. Original SQL statements, _owner/audit helper ASTs
and authentication source remain unchanged; purge adds a sorted owner preselection.

`context-transaction-lock/red-e88863cd68` retains six real start/DELETE/DELETE-ALL/
valid-age-PATCH interleavings: either operation could commit first while the other
still succeeded incorrectly. New native17 observes the held API's positive PG PID,
real ShareLock/ExclusiveLock and competing HTTP409. Explicit retries after release
preserve the existing lifecycle. It also checks scope dimensions, rollback release,
retention contention and canonical schema-name context creation. The independent
multi-owner case produces baseline RED1 from the pinned pre-lock router0cb22f3b,
then confirms full two-owner refusal, earlier-lock rollback release and exact2-row
purge once the later-owner blocker is released.

First native17 was16 pass/1 fixture failure: the existing extracted fixture omitted
the real _is_current_admin dependency, causing500 before purge lock logic. Its raw
receipt/log/JUnit remain. An operator-only plugin compiles that exact existing
function from unchanged maina5668a56 into the fixture, without replacing a checker,
granting authority, injecting query errors or changing reports. Actual current-role
SQL still runs. A first successful17 result lacked standalone plugin-byte binding;
canonical `green-9dca04b2c9` adds prelaunch plugin hashing/snapshot, startup self-check
and exact function binding. Both test modules' private schemas have zero remaining
record/audit/content rows. No frozen test assertion or authentication helper changed.

Final `context-transaction-lock/regression-193.json` contains193 unique cases on
router `36463d27030f28b94e60eac2a2d236c1cb7a06d82b20e70ad99a14526f009336`:
original175 plus lock17 and multi-owner1. The tiers remain150 bounded local native/
43 whitebox across nine profiles/processes, not a single-process run. New17 and1
also pass under hash seed42. Original double-INSERT record/start tests retain
their frozen assertions and actual two-waiting-PID observations. All193 pass with
no errors/skips; canonical DP receipts and source/plugin/JUnit hashes are retained.
Single-slice diff-line coverage is15/17 (88.2%); global coverage is17/17, including
transition/choice call sites. A separate read-only adversarial review found no new
P0-P3 issue and independently checked the former fixture/plugin/multi-owner gaps.

Five selected AST mutations remove consumer/bulk-delete/purge locks, make readers
exclusive or break the fixed scope-key protocol. All cause exact frozen assertions
to fail, and an unmutated13-case control passes. This is5/5 selected guards, not
whole-diff mutation qualification. Static validation covers28 repository Python
files plus12 operator programs with zero violations; whitespace and observed owned
group/container/network cleanup pass. Full-diff mutation stays NOT_MEASURED.

This coordinates participating APIs only. Direct SQL writers, production least
privilege, existing-session consent requalification, client-cache revocation,
guardian identity/consent documents, complete schemas and independent production
acceptance remain unestablished. Protected S02, compiler/serialization/oracles,
content/provenance/version qualification and genuine human/browser/device evidence
remain open or NOT_RUN. Original7/14/857/827/300/4135/200 denominators are unchanged;
300 teaching scenarios are not executable acceptance cases. The actual rejected
authentication query-fault campaign remains NOT_RUN, without retry/rephrasing/
reassignment. Whole goal remains PARTIAL/BLOCKED, release BLOCK, NOT_CERTIFIED.
Following sections retain historical source generations, not current-router claims.

## Stored learner consent: strict flag boundary before content and start

The two-file LEARNER-CONSENT-BOUNDARY slice changes only the shared saved-context
helper and adds a separate frozen native test module. The same scoped SELECT
now reads raw JSONB consent beside age/role. A consent object and literal True
data-minimization flag are required for every projected age; non-adults also
require literal True guardian confirmation. Snake/camel aliases remain supported,
but every present required alias must be True, so conflicting false/null or
integer/string values cannot masquerade as confirmation. Adult guardian null/
false remains compatible. Raw consent is consumed internally and removed before
returning the unchanged two-key age/role projection. Existing owner/latest/
deleted predicates, audience validation and no-context behavior remain intact.

All three content/scenario/start consumers deny invalid required flags with
constant409 before exposure or domain effects. RED6 in
`learner-consent-boundary/red-25b53f845c/receipt.json` retains four incorrect200
and two incorrect201 responses. GREEN26 passes: missing/malformed objects/flags,
strict booleans, alias conflicts, valid aliases, adult guardian compatibility,
latest denied context and explicit version-bound PATCH recovery.54 complete
record/audit/content SQL postimages include timestamps and positive PG PIDs.
Refusal preserves original bytes/rows/audits. A separate read-only source/evidence
review found no introduced P0-P3 defect; it did not execute tests or certify them.

Final `learner-consent-boundary/regression-175.json` binds175 exact unique cases
to router `0cb22f3bdc7e73c1760e092ce38b9f6a2149060d0a55e8755c72f354bc39fe5d`:
original64, choice41, record8, scenario-start6, stored-JSON13, projection17 and new26.
The tiers remain132 bounded local native/43 whitebox, across separate profiles/
processes with zero skipped/errors. The new26 also pass under hash seed42.
Canonical DP slice and full affected regression exit0 with source/log/JUnit/
cleanup bindings. All12 changed executable lines are covered; signatures and
all other top-level production function/class ASTs remain identical. Static
validation covers25 repository Python files plus9 operator programs with zero
violations; whitespace checks pass.

Five selected AST mutations remove either mandatory flag, accept truthy values,
mask a false alias, or remove the consent-object guard. All fail exact frozen
assertions; an unmutated fourteen-case control passes.
`selected-guards-813db60bfe/receipt.json` binds actual imported mutant bytes,
positive child PIDs, raw logs and JUnit. This is5/5 selected guards, not a
whole-diff mutation score. All observed owned groups/private PG resources are
absent after cleanup and no uncertain-result fence remains.

This enforces stored flags only. It does not authenticate guardian identity or
genuine consent documents, requalify the complete profile schema, establish atomic
concurrent revocation/client cache behavior, or accept source300/human/browser/
device/independent/production outcomes. Full-diff mutation stays NOT_MEASURED.
All original7 Skills/14 gates/857 versions/827 latest assets/300 teaching scenarios/
4135 human slots/200 blind slots remain in scope; teaching scenarios are not
executable tests. Protected S02, compiler/serialization/oracles, complete content/
provenance/version qualification and genuine external acceptance remain open or
NOT_RUN. The actual authentication query-fault automatic-review rejection remains
binding without retry/rephrasing/reassignment. Whole goal stays PARTIAL/BLOCKED,
release BLOCK and NOT_CERTIFIED. Following sections retain historical generations,
not claims about current router bytes.

## Saved learner audience: shared projection boundary

The two-file LEARNER-CONTEXT-PROJECTION slice changes only the existing
`_saved_learner_context` helper plus its imports and adds a separate frozen native
test module. Nonempty projected age and role must match the exact Literal values
from `LearnerContextV1`, which agree with the Batch01 learner-context schema.
All three content/scenario/start consumers reject an invalid projection with
constant409 before exposing content or creating records/audits. Input is not
echoed. Owner, schema alias, latest ordering and deleted-row SQL are unchanged;
the latest invalid owned context does not fall back to an older valid record.
Existing missing/empty-age behavior and default learner role remain compatible.

`learner-context-projection/red-bb4d00c79a/receipt.json` retains six real failures:
two500, three200 and one201. GREEN17 passes with34 SQL observations, including
complete record/audit/content rows and timestamps. The tests exercise the three
consumer boundaries, five age/role pairs, camel ageBand/schema alias, legacy
missing role, no context, latest-invalid, foreign-invalid and deleted-invalid
behavior. The five pairs are not a25-combination Cartesian qualification. Fixture
content activation and synthetic consent values do not establish genuine human
approval or full stored-schema/guardian-consent requalification. A separate
read-only adversarial source/evidence review found no introduced P0-P3 defect.

Final `learner-context-projection/regression-149.json` executes149 exact unique
cases on router `87024e0c497c1316a6d011c191e0d76161dc2c442565341acac787c9e694f0c9`:
original64, choice41, record8, scenario-start6, stored-JSON13 and new17. Its tiers
remain106 bounded local native/43 whitebox in separate profiles/processes, with
zero skipped/errors. The new17 also pass under hash seed42. Canonical DP slice
and full affected regression exit0 and retain source/log/JUnit/cleanup bindings.
All six changed executable lines are covered; public/private signatures and all
other top-level production function/class ASTs are unchanged. The final static
scan covers24 repository Python files plus8 operator programs with zero violations;
whitespace checks pass.

Four selected AST mutations remove age/role checking, replace OR with AND, or
skip the rejection branch. All fail their exact frozen assertions; the unmutated
six-case control passes. `selected-guards-544fa49850/receipt.json` binds actual
imported mutant bytes, positive child PIDs, raw logs and JUnit. This is4/4 selected
guards, not a whole-diff mutation score. All observed owned groups/private PG
resources are absent after cleanup and no uncertain-result fence remains.

This bounded projection result does not qualify complete stored contexts,
production audiences, source300 runtime, human reviews or independent acceptance.
Full-diff mutation remains NOT_MEASURED. All original7 Skills/14 gates/857 versions/
827 latest assets/300 teaching scenarios/4135 human slots/200 blind slots remain
in scope; teaching scenarios are not executable acceptance tests. Protected S02,
original compiler/serialization/oracles, content/provenance/version qualification,
human/browser/device and independent evidence remain open or NOT_RUN. The actual
automatic-review rejection of the new authentication query-fault campaign stays
binding without retry/rephrasing/reassignment. Whole goal remains PARTIAL/BLOCKED,
release BLOCK, certification NOT_CERTIFIED. Following sections retain historical
source generations and are not current-router claims.

## Stored scenario JSON: fail-closed continuation slice

The two-file SCENARIO-STORED-JSON slice changes only `choose_scenario_path` and
adds a separate frozen native test module. A persisted scenario payload must be
a JSON object before dict conversion; a present choice history must be a JSON
array before expansion. Malformed values return the existing constant409 without
echoing the payload, UPDATE, audit insertion or implicit coercion. The existing
transaction rollback/release paths and public function signature are unchanged.
Missing history still defaults to [], empty/39-choice histories append normally,
and a full40 history still returns409 without mutation.

`scenario-stored-json/red-3e535ca306/receipt.json` preserves nine genuine failures:
seven500 responses and two incorrect200 responses that converted pair-array or
object history values. The tests first create valid task-owned synthetic records
through HTTP, then alter only their own JSONB rows with bound SQL. They compare
complete row_to_json record/audit postimages including timestamps. GREEN13 passes
with26 actual SQL postimages and positive PostgreSQL PIDs, no skipped/errors.
Read-only adversarial review found no introduced P0-P3 issue; it did not execute
tests or perform external certification.

Final `scenario-stored-json/regression-132.json` executes132 exact unique cases
on router `f4dfd9962fa13b30f9b92e1f9fab9b69a6784ce4fb81c245e45cfc49c9888f14`:
original64, choice41, record8, scenario-start6 and stored-JSON13. The tiers remain
89 bounded local native/43 whitebox, in separate profiles/processes. The new13
also pass under hash seed42. The canonical DP slice and full affected regression
both exit0, preserve original catalogs/assertions and observe owned-group cleanup.
All six changed executable production lines are covered; all other top-level
production functions/classes have identical ASTs to the previous router snapshot.
The final static scan covers23 repository Python files plus7 operator programs
with zero violations, and whitespace checks pass.

Four selected AST mutations (remove each shape guard, or widen it to accept the
other JSON type) each fail their exact frozen assertions; an unmutated nine-case
control passes. `selected-guards-6e66e33ae3/receipt.json` binds actual imported
mutant bytes, child PIDs, raw logs and JUnit. This is4/4 selected guards, not a
whole-diff mutation score. All observed owned groups and private PG resources
are absent after cleanup; uncertain-result fences are absent.

This does not validate every historical field or record type, qualify content or
source300 runtime, authenticate human approvals, or establish independent/production
acceptance. Full-diff mutation remains NOT_MEASURED. Original7 Skills/14 gates/
857 versions/827 latest assets/300 teaching scenarios/4135 human slots/200 blind
slots remain in scope; teaching scenarios are not executable tests. Protected S02
authority, original compiler/serialization/oracles, content/provenance/version
qualification, human/browser/device and independent acceptance remain open or
NOT_RUN. The actual rejected authentication query-fault campaign remains NOT_RUN
without retry/rephrasing/reassignment. Whole goal stays PARTIAL/BLOCKED, release
BLOCK, certification NOT_CERTIFIED. Following sections preserve historical source
generations; their older router hashes are not claims about current bytes.

## Record and scenario-start idempotency: two sequential product slices

Two separate two-file slices now arbitrate concurrent creation using the existing
PostgreSQL `UNIQUE(tenant_id,email,idempotency_key)`. Both `create_record` and
`start_scenario_session` retain their existing normalization, authenticated owner,
context, age and content checks. Their INSERT uses that exact conflict target
with DO NOTHING and RETURNING. A losing request rereads the same owner's active
row in a new READ COMMITTED statement and uses the existing payload/type
comparator. Identical input replays the committed row; different input returns409.
A consumed key without an active row returns constant409 and does not resurrect
deleted data. Only an actual insert writes its creation/start audit. Existing
rollback and connection release remain intact; public signatures are unchanged.

`record-idempotency/red-07340ed3b5` and
`scenario-start-idempotency/red-21b5254ef4` each retain four genuine HTTP500
failures from PostgreSQL unique violations. Each concurrent case observes two
different positive PostgreSQL backend PIDs waiting at the exact task-owned
BEFORE INSERT advisory-lock gate before release. No database/HTTP core is mocked.
Record GREEN8 and scenario-start GREEN6 pass separately. The first current-source
global113 pass is retained; after the second production change, the affected
campaign was executed again against the final router bytes.

Final `scenario-start-idempotency/regression-119.json` contains119 exact unique
case identities: the unchanged original64, prior choice41, record8 and start6.
Its tiers remain separate:76 bounded local native cases and43 whitebox cases,
executed in separate profiles/processes. Both new suites also pass with hash seed42
in that campaign. No skipped/error cases are accepted. The final router SHA-256
is `0f3649db9832a9ad841ab96d761598fc5488c315c357dc8cd029c910627c604f`.
Each slice covers12/12 changed executable production lines, and the second slice
preserves the first slice's entire function AST. Source tests are frozen at0444.
The final static scan covers22 repository Python files and6 operator programs
with zero violations; whitespace checks pass. Each slice has a separate read-only
adversarial source/evidence review with no introduced P0-P3 finding.

Record mutation evidence contains four actual selected guard failures and a
passing four-case control. Two observer receipts originally rejected pytest's
extra explanatory message lines. Their original FAILED_OR_BLOCKED receipts,
logs, JUnit and mutant bytes are retained; `selected-reconciled.json` checks exact
first assertion lines and full messages without rerunning completed profiles or
rewriting raw receipts. This is selected-guard evidence, not a whole-diff mutation
score. Scenario-start additionally has a passing four-case control and4/4
selected AST guard failures on the final source (`selected-guards-52e37ba056`).
All observed owned groups and private PG containers/networks are absent after
cleanup. The initial record DP call also retains its zero-phase wrong-root refusal;
the explicit-root command was used for actual verification. No gate was weakened.

The native fixtures use fresh synthetic private data. Synthetic scenario content
has a fixture-only approved flag, which is not a human approval or source-content
qualification. These checks do not establish other isolation levels, concurrent
update/delete reconciliation, general exactly-once, provider effects or production
behavior. Whole-package acceptance remains PARTIAL/BLOCKED: all original
7 Skills/14 gates/857 versions/827 latest assets/300 teaching scenarios/4135 human
slots/200 blind slots remain in scope. Teaching scenarios are not executable
test cases. Protected S02 gate ownership, original compiler/serialization,
server-owned content/provenance/version qualification, genuine human reviews,
source-runtime/browser/device and independent acceptance remain open or NOT_RUN.
The actual automatic safety-review rejection of the new authentication query-fault
driver remains binding; it was not retried, rephrased or reassigned. Release stays
BLOCK and certification NOT_CERTIFIED.

Current evidence is under `record-idempotency/` and
`scenario-start-idempotency/` below the raw evidence root. All following sections
retain their historical source generations and original scope; their previous
router hashes are not claims about the final current router.

## SCENARIO-CHOICE-BOUNDARY: implemented three-file product slice

The shared `ScenarioChoice` Literal now binds persisted legacy
`ScenarioSessionV1.choice_ids` to the same seven values as
`ScenarioChoiceRequest.choice`. Existing valid payload serialization, dedicated
request JSONSchema and the0/40 history-length boundaries are unchanged. Invalid
legacy CREATE/PATCH payloads return constant422 details without submitted input.
CREATE validates before connection/INSERT; PATCH retains its locked transaction
and rolls back without changing the row, payload hash, revision or audit.

Read-only review found a compatibility case that was addressed before closure:
historical unsupported choices and a full forty-choice history could produce an
uncaught ValidationError in the dedicated continuation handler. It now returns
constant409 before UPDATE/audit, preserves the history, and uses the existing
rollback/release path. It does not truncate, migrate or erase old user data.

The original four actual HTTP/PG RED witnesses are
`scenario-choice-boundary/red-1103dcc82d/receipt.json`: invalid CREATE returned201
and wrote one record/audit; invalid PATCH returned200 and changed the revision
and audit. Two further compatibility witnesses in `legacy-red-81c2b8064f`
returned500 rather than409, with actual unchanged SQL postimages. Every original
test function/parametrization was retained when those two cases were appended;
the original integration test file stays byte-identical at `e1303b22…`.

Current validation is bound to contracts `3fc47316…`, router `49b84090…` and
new test `d4210084…`:

- Canonical DP41 passes:25 new checks (18 contract/7 real HTTP+PG) and16 existing
  pure checks. `dp-verify-v3.json` records outer PID17165 and zero skipped cases.
- Seed42 repeats all25 new checks successfully (`harden-eff08314de`).
- The original64-case full-application regression passes without catalog changes:
  `dp-regression.json`, outer PID17977, and
  `gov02-regression-301b111f97/receipt.json`. Its55 native/9 E2 checks remain
  separate tiers and execute across separate processes, not one process.
- Changed executable production lines are covered14/14. Four fixed owned AST
  mutations (widen history, remove create/update/continue validation) each cause
  the expected frozen tests to fail; an unmutated eleven-case control passes.
  This is4/4 selected guards, not a whole-diff mutation score.
- Read-only source/evidence review reports no current P0–P3 issue. Final static
  checks cover20 repository Python files plus3 operator scripts with0 violations;
  whitespace checks pass. All observed owned groups/private databases are cleaned.

The first coverage-enabled canonical attempt timed out at its original180-second
deadline; that failed profile and cleanup are preserved, and its cause is not
declared fixed. Later runs use the existing main runner's45-second diagnostic
stack interval while retaining5-second HTTP,180-second phase and10-second cleanup
limits. A failed ABI-input verification is also retained: private helpers had
incorrectly been named as public exports. The corrected manifest binds actual
create/update/continue entrypoints and separately checks unchanged private/public
argument signatures; no evaluator or protected acceptance assertion was changed.

See `scenario-choice-boundary/checkpoint-current.json`, `READONLY-REVIEW.md` and
the raw source/log/JUnit/coverage receipts. This bounded choice-history result
does not cover other narrative fields, explicit schema-name overrides, arbitrary
malformed historical JSON failing before model validation, server-only content
provenance/version binding or current content qualification. The protected S02
gate, original compiler/serialization, source300 runtime, Web/device, genuine
human/independent acceptance and the separately rejected new authentication
query-fault driver remain open or NOT_RUN. The original7/14/857/827/300/4135/200
denominators remain frozen; release BLOCK and NOT_CERTIFIED are unchanged.

## Latest authentication observation: canonical69 pass, latency unresolved

On the unchanged18-file repository source snapshot, fixed diagnostic replays of
the existing deletion6 and public-safety10 cases pass. These are subsets of the
original69 cases, not16 new acceptances. The fresh seed42 campaign still fails
68/69: another registration call raises `httpx.ReadTimeout`, this time in
`test_other_walls_filter_blocked_author_before_count_page_and_amen[testimony]`.
Four-second thread dumps show slow bcrypt and SQL operations in several cases;
they do not establish the cause of either failing request.

A bounded operator-only read-only observer now captures thread frames at an
actual call-phase failure and at most20 private PostgreSQL wait-state rows.
It records no SQL text, credentials or frame-local values, and does not mutate
pytest reports. Its real private-PG negative control and separate missing/invalid
configuration controls each preserve the original assertion failure and exit1.
These three observer controls are separate from the69 authentication cases.

Future campaigns execute all seven modules freshly and require every module's
exit0, exact69 unique IDs, zero errors/skips, unchanged source bytes and cleanup.
Historical failed campaigns and their frozen controller/log/JUnit bytes remain.
Canonical `dp-regression-observer-fixed.json` records69/69 PASS, outer PID75917,
receipt `d80ed3d73883593de261b2d1`, exit0 and confirmed group cleanup. Its owned
PG receipt is `fixture-regression-edc2c38c6f/receipt.json`; all seven test groups
and the private database are cleaned up. This is one instrumented local profile,
not stable repeated execution, whole-main startup or a production latency claim.

An earlier static binding check found three F821 violations. The execution chain
incorrectly continued into a native attempt; that attempt was stopped and is not
PASS. Its database was cleaned, and minted group74742 was independently observed
absent before its exact protected fence was reconciled. Explicit helper bindings
fix the static issue without changing the pinned admission/phase functions.
A control-parser failure caused by pytest's leading `F` progress marker is also
retained; the corrected parser still requires exact failed outcome, child PID,
assertion and configuration marker. Final25-file Zero-Fake is0 violations
(18 unchanged repository files plus7 operator verification scripts), and
`git diff --check` passes.

See `auth-environment-completeness/checkpoint-auth-observer-current.json` for the
current proof chain. Authentication production bytes and the fixture remain
unchanged in this continuation. Both intermittent failures remain unresolved;
there is no root-cause fix claim or promotion to whole-package readiness.
The new SESSION query-fault driver remains automatic-review BLOCKED/NOT_RUN;
the original7/14/857/827/300/4135/200 denominators, source/human/independent
obligations, release BLOCK and NOT_CERTIFIED are preserved.

## AUTH-ENV-COMPLETENESS: actual fixture dependency, bounded local8

This independent one-file test-environment slice binds the real
`psycopg2.extras.RealDictCursor` annotation and executes the unchanged repository
0246 migration in the fixture's private schema after users creation. A new SQL
metadata assertion checks relation identity, column types/nullability, the users
foreign key with cascading deletion, and the pending-review default. All six
original test-function ASTs and both original helper ASTs are preserved; only
the service fixture changes. Production `main.py` remains `a5668a56…`.

The exact missing-relation assertion has an actual PostgreSQL RED
(`auth-environment-completeness/fixture-red-7f78b29ffd/receipt.json`, PID29707).
Canonical GREEN records8/8, no skips, owned test/server cleanup, and unchanged
source591bf1c7… (`fixture-green-73de307975/receipt.json`, test PID42600;
`dp-verify.json`, outer PID42456). This is original-helper/real-loopback-HTTP
fixture qualification, not whole-main startup or whole authentication acceptance.
The final18-file Python Zero-Fake scan reports0 violations and diff-check passes.

The initial full existing69-case regression did not pass. The single-process
attempt exceeded its unchanged180-second limit and was cleaned up. Partitioned
execution then observed8 privacy passes and5/6 deletion-request passes; the
remaining case raised `httpx.ReadTimeout` during registration before its trigger
setup. Its root cause is UNKNOWN, not diagnosed as a product defect or a transient
host fault. All original tests, the failure, timeouts and the69-case denominator
are retained. The remaining five modules all pass55/55 in separate processes.
Across all seven modules the exact69 unique IDs yield68 passes,1 failure,0
errors and0 skips; all owned process groups and both private database instances
are cleaned up. That canonical global gate exited2. The latest successful
profile is above; intermittent failure diagnosis and source acceptance remain
PARTIAL despite that single fresh pass.
No next DP slice is advanced. Exact results and source/log/JUnit hashes are in
`auth-environment-completeness/checkpoint-auth-environment.json`.

Earlier setup-annotation, loopback-proxy and admission failures are preserved
with their receipts. This slice makes no production authentication change and
does not retry, rewrite or reassign the new SESSION query-fault driver rejected
by automatic safety review for possible cybersecurity risk. That work remains
BLOCKED/NOT_RUN. The source7/14/857/827/300/4135/200 denominators, human and
independent acceptance NOT_RUN, release BLOCK and NOT_CERTIFIED are unchanged.

## Latest local gate recovery

Original capacity admission recovered without threshold or source changes.
`source05-review-orders/hardening-all-61921017d9/receipt.json` records both
30-case hash-seed replays and two selected own-assertion AST mutant kills,
with confirmed owned-group cleanup. Canonical SOURCE05 slice30 and global106
now pass (`dp-verify-resume-61921017d9.json` and
`dp-regression-with-fixtures-61921017d9.json`). The first global attempt failed
with86 tests and one setup error because the operator omitted the required
SOURCE01 input environment; that failure is preserved, not reclassified as PASS.
Supplying the four existing fixed inputs changed no source or test bytes.
Read-only review found no P0–P3 issue and records the raw-log limitations in
`source05-review-orders/review-local-closure-61921017d9.md`.

CERTSTATUS canonical global55 also passes with actual PG table postimages and
confirmed Docker/source cleanup: `gov02-regression-39adeb2da7/receipt.json` and
`gov02-certification-status/dp-regression-resume-61921017d9.json`. This is46
native cases plus9 E2 parser cases across separate processes, not55 native
cases or a single-process pass. The prior missing-postimage attempt remains
failed. The exact next two-file slice is EVIDENCE-CURRENT, initially tests only;
production changes require an actual frozen-assertion RED against cb70 first.

All following capacity failures are historical. Whole-package acceptance,
human reviews, independent holdouts, external evidence and certification remain
open; release BLOCK and certification NOT_CERTIFIED are unchanged.

## EVIDENCE-CURRENT: bounded local43 and global58 pass

Only `add_release_evidence` changes in router `aa49e420…`; the other41
definitions retain their baseline AST. It authenticates before borrowing a
connection, then checks current SQL administrator authority in the same
RealDictCursor transaction as INSERT/audit/commit. Lock contention rolls back
with409. Human gate identity and named authority rules are preserved.

Frozen test `539c2c85…` adds three real cache/grant/lock cases while preserving
all41 preceding top-level AST nodes. The requests write synthetic machine-gate
`not_run` metadata only; they never approve a gate or manufacture human review.
An audit-oracle P2 was repaired before RED: new audit IDs are measured against
the isolated synthetic actor's baseline, including orphan audit rows, and exact
cleanup preserves that baseline. Driver/catalog classification was corrected to
38 API +5 authority SQL +6 seed +9 E2 =58; all original40/55 IDs are retained.

Actual RED3 is `gov02-evidence-current/gov02-red-fd5bf41c2e/receipt.json`.
Seed42 GREEN3 (`gov02-harden-80b13cffcc`) and canonical GREEN43
(`gov02-green-d42ba0fbea`, `dp-verify.json`) pass with actual PG postimages
and cleanup. The postimage snapshot covers the four original tables; new
evidence rows additionally have direct SQL assertions before exact cleanup.
Own changed executable-line coverage is6/6; the16-file source Zero-Fake scan
has0 violations. Read-only review reports no unclosed P0–P3 issue.

Canonical global58 now passes with49 native cases and9 E2 parser cases,
actual PG postimages and confirmed Docker/source cleanup:
`gov02-regression-939e016801/receipt.json` and
`dp-regression-retry-archive.json`. Its first attempt `e53e72b760` failed at
the unchanged15-second Git archive timeout before any test phase, with owned
cleanup confirmed; that failure is retained. The successful retry used the
same code, tests, timeouts and gates. See `checkpoint-local58-aa49-539c.json`.
The next exact slice is DECISION-CURRENT, now predecessor-ready and initially
tests only; blocked/0 synthetic decisions cannot approve release or certification.

## DECISION-CURRENT: bounded local46 and global61 pass

Router `ca050018…` changes only `create_release_decision` against aa49.
Authentication precedes the connection borrow; current administrator authority
is locked in the same transaction as evidence queries, decision/audit writes
and commit. Exact authority lock contention rolls back409. Named release
authority and gate policy remain unchanged. All41 other production definitions
retain their AST. Frozen tests `75681967…` preserve all42 prior top-level nodes
and add three actual cache/grant/lock cases using only blocked/0 staging data.

Actual RED3 (`gov02-red-36e40257dd`), seed42 GREEN3
(`gov02-harden-b3b5033477`), canonical46 (`gov02-green-b53dc90ebf`,
`dp-verify-retry-capacity.json`) and global61 (`gov02-regression-85b2d72a21`,
`dp-regression.json`) pass with actual postimages and confirmed cleanup.
The61 cases comprise52 native and9 E2, in separate processes. First46 attempt
`06feac9ddc` passed16 cases before the unchanged inter-phase load gate stopped
it; that failure and its cleanup are retained. New executable diff-line
coverage is5/5. Read-only review of the complete61 reports no P0–P3 issue.
See `gov02-decision-current/checkpoint-local61-ca05-7568.json`.

RETENTION-CURRENT is next, with no implementation advance until its own safety
review and actual RED. Global purge testing requires proven private-DB global
visibility and no foreign eligible or near-deadline rows. No approval, actual
release or independent certification is created by these local campaigns.

## RETENTION-CURRENT: bounded local49 and global64 pass

Router `f12c7d73…` changes only `purge_expired_records` against ca05.
Current SQL administrator authority is required before the unchanged global
purge UPDATE/audit/commit; exact lock contention rolls back409. Other41
production definitions retain their AST. Tests `e1303b22…` preserve all43
prior top-level nodes and add three real cache/grant/lock cases.

Actual RED3 (`gov02-red-5acc1880c9`), seed42 GREEN3
(`gov02-harden-aa363e49f5`), canonical49 (`gov02-green-ed2d1656b6`,
`dp-verify.json`) and canonical global64 (`gov02-regression-36d8cb753a`,
`dp-regression.json`) pass with actual PG postimages and cleanup.
The64 cases are55 native plus9 E2 in separate processes. Private-DB operator,
table and RLS metadata establish unfiltered observation; no RLS or privileges
are relaxed. Every purge checks no eligible or near-deadline foreign record,
and target/control/foreign postimages and exact audit cleanup are verified.
These private serial fixtures do not establish production least privilege,
general concurrency, independent evidence or certification.

Own new executable-line coverage is6/6 using a line diff within the sole
changed AST function; a whole-file SequenceMatcher alignment had included
unchanged repeated lines and is retained separately. All17 modified Python
files pass Zero-Fake0. Complete49/64 read-only review found no P0–P3 issue.
See `gov02-retention-current/checkpoint-local64-f12c-e130.json`.

## SESSION-QUERY: automatic review block, not implemented

The next authentication-query verification-program subtask was flagged by
automatic safety review for possible cybersecurity risk. It has not been
retried, rephrased or reassigned to bypass that review. Production main remains
`a5668a56…`; session runtime qualification remains NOT_RUN. An unqualified
mobile-fixture preparation draft was preserved outside the active tree, and
that file's exact preimage restored. No old test assertion was weakened.
See `gov02-session-query/review-block.json` and `own-draft-preservation.json`.

The whole request remains PARTIAL/BLOCKED: protected S02 ordering qualification,
public/session lifecycle, original compiler/serialization, least-privilege,
real human reviews, blind evaluation, browser/provider and independent evidence
remain open under their original owners and denominators. Release stays BLOCK
and certification NOT_CERTIFIED. The local passes above close none of those
unexecuted external or full-source acceptances.

## SOURCE05: full review work orders and unwritten blind templates

Latest continuation resumed the unchanged fixed `all` profile twice. Original
admission refused load97.757 and169.814>64 (`hardening-all-fa7b58590e` and
`hardening-all-fbcbc94389`). Both recorded zero test launches/results/subjects,
identical12 source hashes and no uncertain execution fence. About550 seconds
of passive observation had every sampled load above64 (minimum74.970); this
observation is not an execution permit. No business/test code, thresholds,
time budgets or other running jobs were changed. Positive hardening remains
NOT_RUN; canonical SOURCE05 and native55/postimage closure remain blocked.
See `v110/source05-review-orders/checkpoint-resume-fbcbc94389.json`.

The pending hardening now has a fixed operator command under
`v110/source05-review-orders/run-hardening.py`: `check`, `replay`, `mutants`
or `all`, with no caller argv/program or approval authority. It preserves all12
source/test/backend hashes, freezes exact disposable inputs, uses only two
specified AST predicate mutations, validates exact test identities/assertion
failures, and reuses the original resource gate, process observer, lock pair and
global uncertain-group fence. A P2 copy-binding defect found during read-only
review was repaired: written, pre-launch and post-execution bytes must match a
parent-owned expected manifest; only the selected mutant source hash can differ.

This program is PREPARED_UNQUALIFIED. Final preflight `hardening-check-33fde8cfcb`
(controller PID76709) refused load304.522>64, zero test launches/results/subjects,
all12 source hashes unchanged. Its actual driver/tool snapshots, static
Zero-Fake0 and read-only review are preserved; positive profiles remain NOT_RUN.
No business source or original test changed in this continuation. After capacity
admission, run `all` and then the pending canonical gates below. `check` is never
a test PASS or a replacement for the original30/106/native55 denominators.

New read-only CLI `scripts/audit_btps_review_orders.py` validates the complete
857-version manifest, 827 latest logical assets and 4,135 exact pending five-role
review slots. The 1,500 case slots must match SOURCE04's validated subset.
It also checks 200 unwritten holdout slots as two exact focus/ID entries for
each of the 100 recovered topics. Versions, hashes, roles, source markers,
completeness and bidirectional identities are checked; assignments, approvals,
authored scenarios, sealed oracles and execution claims are rejected.

Production is `8d5785c9…`, frozen tests `3c2a0eec…`. Actual semantic RED1
(PID33793) failed against the preceding SOURCE04 API. New GREEN30 (PID37418)
and the exact SOURCE01–05 global106 (PID37580) pass with confirmed process-group
cleanup. The global IDs are exactly the preserved76 plus new30; all eight prior
source/test files and the backend remain unchanged. Statement coverage is88/100;
the real CLI child is tested but not included in that parent-process coverage.
Read-only adversarial review found no P0–P3 issue, all17 modified Python files
pass Zero-Fake0, and diff check passes.

Canonical DP also ran the actual30 tests (PID39578, exit0), passed test count,
ABI lock, entrypoint reachability and Zero-Fake, but failed resource admission
at load230.181>64. Thus the slice remains PARTIAL_LOCAL / DP_RESOURCE_BLOCKED,
not VERIFIED. Preserve both the actual local PASS and the formal failed gate.
After original admission recovers, run the registered SOURCE05 canonical slice
and global106 gates; do not turn a receipt read into newly executed tests.
The hash-seed replays and two selected semantic AST mutants also remain NOT_RUN:
their fresh original admission refused load102.801>64 before any test phase or
mutant creation. All12 old/new/backend file hashes remained unchanged. Do not
replace these unexecuted checks with reasoning from the passing30/106 results.
Evidence: `v110/source05-review-orders/`, especially `root-reconciliation.json`,
`dp-verification-receipt.json`, `READONLY-REVIEW.md` and `CURRENT-CONTINUATION.json`.

These are template metadata checks only. All4,135 real human review slots and
200 independent holdouts remain NOT_RUN; teaching cases are not executable
acceptance tests, learning readiness is NOT_ESTABLISHED, release remains BLOCK,
and certification remains NOT_CERTIFIED. This independent slice does not bypass
the pending CERTSTATUS55 native postimage gate below.

## Current continuation: certification-status caller authority

Router `cb70eefe…` authenticates once before borrowing a connection, then checks
current administrator authority in the same transaction as all certification
status queries. Authority contention rolls back with409. Original query scope,
response and certification policy remain unchanged; all41 other production
function ASTs and the frozen test bytes remain identical.

Tests `b138c6f8…` add three real cache/grant/lock cases without content review,
publication or evidence writes. Actual RED3 (PID93427) and seed42 GREEN3
(PID95392) pass exact frozen-assertion/JUnit checks. Each positive read of a
unique empty artifact scope remains NOT_CERTIFIED with automatedApproval=false.

Complete40 qualification first stopped at an inter-phase load77.99>64 after
successful preparation and the first cohort. Its groups/resources were reclaimed;
it is NOT_PASSED; at that checkpoint full55 was NOT_RUN. A fresh measured load53.59 allowed
an unchanged full40 retry, which again stopped between phases at load71.168>64.
Both attempts preserve successful started phases and confirmed cleanup.
Verification orchestration now has
a separate maximum60s observation window for load-only inter-phase admission
failures. It launches no test until the original fresh gate passes; low disk,
port violations, unrelated errors or expiry still fail closed. Initial runner
admission, native180s phases, cleanup10 and the original canonical outer timeout
are unchanged. Seven pure E2 admission-state tests pass; they are not additional
native cases. A later complete40 attempt now passes: exact8+8+13+8+3 unique
API/SQL cases, correct-root canonical DP, sourcecb70/testb138 and confirmed
owned resource cleanup (`gov02-green-03fbac836e/receipt.json`). That run recorded
zero capacity waits; it does not establish that observation caused the recovery.
Full55 then refused fresh admission before container start at load102.807>64, with zero test
phases and confirmed owned Docker cleanup; disposable source creation was not
reached. That attempt remains NOT_RUN, not passed.
After a fresh load52.79 reading, a canonical55 retry executed all55 cases
successfully (46 native application/SQL/seed and9 E2 parser), but real database
postimage collection then refused load68.857>64. Global regression therefore
remains NOT_PASSED; that attempt is not NOT_RUN and its actual55-case execution
must not be erased. The owned database was cleaned, so no after-the-fact snapshot
can be manufactured. A scoped verification-only wrapper now applies the same
bounded admission observation inside the unchanged real postimage method, with
the original callback restored in finally. Four pure E2 callback-lifetime checks
pass; they do not replace real SQL or add native cases. The updated driver's
next attempt (`gov02-regression-af5302e17d`) refused initial admission at
load75.885>64, zero test phases, before owned server/source creation. Thus the
new postimage observation path itself has E2 evidence only and remains native
NOT_RUN. All three reconciliation fences are absent; current status is
PARTIAL_LOCAL / BLOCKED_CAPACITY, with no complete global55 PASS.
The next authorized step
is the unchanged full canonical55 regression and real postimage after stable
capacity admission. Reuse valid40; do not rerun it solely to mint another receipt.
Do not advance the planned evidence-write slice before current55 passes.
On the next user continuation, the same backend pins were checked live and a
fresh55 attempt (`gov02-regression-94c00ca9f9`) again refused container-start
admission at load69.366>64: zero test phases and confirmed owned Docker cleanup.
The independent SOURCE05 metadata work above does not waive this predecessor.
Evidence: `v110/gov02-certification-status/`, including
`gov02-regression-7f2c1ad0b9/receipt.json`,
`capacity-failure-40-first.json`. All15 current Python files pass Zero-Fake0;
that static result does not replace native regression or independent acceptance.

## PUB-PAYLOAD-POLICY predecessor (qualified local scope)

Router `bdd80508…` recomputes the canonical payload hash under the existing
content row lock and compares it with both stored and requested hashes. The
stored review-role list must contain unique known strings and include the
canonical batch requirements; valid additional obligations remain required.
Existing current-authority, transaction and publisher-separation guards survive.

Six real baseline counterexamples returned 200 instead of 409 (PID75960).
The original RED driver/receipt are preserved. A read-only audit found a weak
RED parser; the strengthened reconciliation now binds the exact module,
AssertionError, frozen AST-derived assertion frame, raw log and XML digest.
All six actual witnesses pass that reconciliation, while six pure parser fault
probes are rejected. Parser probes are not native application cases.

Current tests `adf0b22d…` preserve all preceding 24 test functions, including
the RED assertions, and add a positive real-API sixth-reviewer case. All eight
new seed42 native cases passed (PID82158). Complete37 API/SQL verification and
52 affected cases now pass canonical DP checks: 43 native application/SQL/seed
cases plus 9 E2 parser cases, all exact unique JUnit identities. Every owned
process group/container/network was confirmed absent. The six changed AST
statement starts were executed; all15 current Python files pass Zero-Fake0.
Evidence is under `v110/gov02-payload-policy/`, including `dp-verify.json`,
`dp-regression.json` and `gov02-regression-48ed37e6e8/receipt.json`.
This is a cross-process local matrix, not a same-process, external or whole-Skill
acceptance result. The next narrow slice is current authority for the read-only
certification-status route. Whole-package acceptance remains open.

## SOURCE04: teaching-case metadata contracts

`scripts/audit_btps_cases.py` now checks the pinned archive's 300 teaching
cases, 100 topic reverse references, exact CSV projections, canonical versions
and 1,500 pending five-role case review slots. It rejects missing, duplicate,
inconsistent, assigned or approved records and preserves the original 857-version
source-byte validation. It performs no database write or source-program execution.

Actual assertion RED: PID50443, one failed test against the preceding source
audit. GREEN: PID55513, 20 tests passed. The SOURCE01–04 stdlib regression passed
76 tests, PID56806. All owned groups were confirmed absent; raw log SHA-256 and
current source hashes match the receipts. Statement coverage is 128/140 (91.43%),
not branch or native application coverage. All 15 current Python files pass
Zero-Fake with zero violations; `git diff --check` passes.

Evidence is under `v110/source04-case-contracts/`: `red.json`, `green.json`,
`global.json`, raw logs and coverage. This is bounded, self-attested E2 metadata
evidence. The 300 teaching scenarios are not executable acceptance tests. The
full 4,135 human review slots remain NOT_AUDITED; human/native/independent
acceptance remains NOT_RUN, learning readiness NOT_ESTABLISHED, release BLOCK
and certification NOT_CERTIFIED. SOURCE01–03 production and tests are unchanged.

## PUB-REGRANT predecessor (qualified local scope)

The preceding review/retire source481b/testb0a187 passed a source-bound43-case
matrix:28API/SQL plus15seed/parser, sameowned PG andsource, separatepytest
processes,43uniqueJUnit IDs, original180s perphase andfullownedcleanup. This
supersedes the historical matrixblocker below; originalsingleprocess43 remains
NOT_PASSED. See `gov02-review-retire/dp-regression-matrix.json` and
`gov02-regression-010351d1d3/receipt.json`.

That slice's router864b6530… andtestsea662114… add onepublication recoverycase and
change only its preauthcallee_admin to_user. ActualRED observed403afterrealSQL
grantrestoration withgenuine negativecache; all22precedingfunctionASTs andthe
transactional currentpermission guards remainidentical. Internalreview foundno
new actionablefinding. All13currentPythonfiles passZero-Fake, a staticresult.

Its source-bound qualification passes: seed42 new-case GREEN (PID63631),
29 unique API/SQL cases in exact 8+8+13 cohorts, then the complete 44-case matrix
(35 native application/SQL/seed cases and 9 E2 parser cases). Canonical DP
slice and regression receipts both pass. Each phase retains its original 180s
deadline and cleanup10; all owned groups, containers and networks were reclaimed.
The single changed statement is covered and all 22 preceding test/fixture ASTs
remain identical. See `gov02-publish-regrant/dp-verify-cohorts-retry2.json`,
`dp-regression-cohorts.json`, and `gov02-regression-18cc3278a1/receipt.json`.

Earlier admission refusals and the single-process29 timeout remain preserved,
not passed. Same-process29/44 is not claimed. The cross-process aggregate comes
from fresh, exact unique JUnit identities; no assertion/time/crypto weakening
or foreign-process termination occurred. Next, bind publication to actual payload
bytes and canonical required-review policy before broader public eligibility and
session work. Thispackage remains
PARTIAL/BLOCKED, releaseBLOCK/certificationNOT_CERTIFIED withall7Skills/14gates,
4135genuinehuman and200blindslots retained. Originalcompiler/serializer,
protectedS02gate andindependenthuman/externalacceptance arestillopen.

## Historical continuation: review and retirement caller authority

Current source is router `481b2908…`, tests `b0a18711…`, unchanged main
`a5668a56…`. Review/retire authenticate once and check current caller permission
inside their real write transaction. Account, role and content NOWAIT conflicts
roll back with409. S01 withdrawal/audit logic, PUB, READ, default admin cache and
review ordering remain unchanged; all20 preceding test/fixture ASTs survive.

Six exact source-bound RED counterexamples and six seed42 GREEN cases executed.
The full current module passed28 cases, PID54735, with correct-root DP and
Zero-Fake0. Internal read-only review identified no new actionable P0-P3 issue;
this is not independent certification. Own changed-statement coverage is11/12;
inactive-retire409 remains unexecuted, not silently promoted to covered.

On resume the43-case regression refused before test phases because its pinned
image was missing. Image preparation then refused load77.51 above64, also with
zero phases. A fresh allowed attempt restored the exact8dfee image via actual
pull PID85166/exit0; preparation is not test success. Restored43 attempts timed out at original180s: preparePID87204, then
testPID93939. Allowned resources were reclaimed; no complete43PASS is
established. The next source slice remains unapplied pending this prerequisite. Preserve all earlier failures. The API transport is the full
main.app ASGI TestClient and real owned PostgreSQL process; this does not prove
a socket-bound application server, browser/device journey or independent runner.

Evidence: `v110/gov02-review-retire/{dp-verify.json,READONLY-REVIEW.md,
CURRENT-CONTINUATION.json}` and the source-bound native run receipts. The next
one-case/two-file PUB-REGRANT design is frozen: bypass stale negative precheck
while retaining all current transactional publication guards. Source compiler,
serializer, protected S02 gate, learner/session/epochs and genuine human/independent
acceptance remain open. Whole package staysPARTIAL/BLOCKED, releaseBLOCK,
certificationNOT_CERTIFIED; no denominator reduction or production publication.

## Administrator-read predecessor (qualified local scope)

Queue/detail now authenticate once before borrowing the read connection, then
reuse the canonical cursor checker inside the same transaction as all content
fetches. This avoids stale positive/negative admin caches and nested connection
borrowing. Real authority row contention returns 409 with rollback. Psycopg's
connection context ends the read transaction after all fetches and rolls it back
on exceptions. The default cached `_admin`, PUB and all unrelated function ASTs
remain unchanged.

The final six counterexamples failed against frozen preceding production code.
Current tests then passed **22 native API/SQL cases** (PID 41041), followed by
**37 affected cases** (PID 43285): 17 API, 5 authority SQL, 6 native seed and
9 E2 parser cases. Both canonical DP calls used the explicit Bible repository
root, bound the actual two file hashes, passed Zero-Fake, and observed exact
owned process/container/network cleanup. Production is `6479f25d…`, final tests
`afff2c18…`, unchanged main is `a5668a56…`. Source-bound receipts are under
`v110/gov02-admin-read/`: `gov02-red-be952716a9/receipt.json`,
`gov02-green-71c0c180f2/receipt.json`, `gov02-regression-51f517e2db/receipt.json`,
`dp-verify.json`, `dp-regression.json` and `diff-coverage.json`.

Actual table-lock/backend observations show that both GETs retain existing user
row locks while their content SELECT waits, then release the locks when the read
finishes. Current production executable additions were covered 14/14; this is a
statement denominator, not the separate fourteen R1 gates. Internal review
identified two test-setup cleanup gaps, now fixed without changing any of 90
assertion ASTs or the 18 preceding test/fixture ASTs. Exhaustive cleanup fault
injection is not established. Final test-byte hash-seed 42 replay passed six cases (PID 47206). Two selected
semantic mutants were killed: omitted queue authority (PID 47850), and detail
transaction committed before content fetch (PID 49907). Exact HTTP/lock assertion
witnesses and all cleanup were observed. This is not a whole-diff mutation score;
no whole-scope gate is promoted.

Current eligibility is a bounded read decision. Missing deletion-state rows are
not predicate-locked; full deletion lifecycle, durable revocation epochs,
review/retire caller authority, learner visibility and existing scenario sessions
remain separate work. The next two-file/six-case review/retire design is frozen.
All original seven Skills, fourteen R1 gates, 4,135 genuine human slots and 200
blind slots remain in scope. External acceptance stays NOT_RUN; release BLOCK
and certification NOT_CERTIFIED.

## Publication predecessor: current authority (historical source pins)

The publication predecessor changed exactly three production/test files:
`backend/main.py`, `backend/routers/ai_formation.py` and
`backend/tests/test_ai_formation_integration.py`. The canonical administrator
checker has an explicit caller-cursor mode that bypasses cached grants, locks
the real account, deletion state and role rows with `FOR SHARE NOWAIT`, and
preserves the original default cached branch. Publication checks its publisher
inside the transaction, chooses the latest review before checking each current
named reviewer, and returns 409 with rollback for actual row contention.
Missing/banned/deleting accounts cannot pass through the static allowlist.
Content locking is also NOWAIT. The original eight API cases and all sixteen
pre-existing test/fixture function ASTs are preserved.

Three real authenticated API counterexamples failed against the frozen earlier
production code, with actual 200-versus-403/409 assertion witnesses. The current
sixteen-case module then passed, including those three API cases, five direct
native SQL authority boundaries, actual account/role/content locks, unchanged
content/audit post-images on denial, and positive recovery after releasing locks.
Hash-seed 42 replay with raw coverage and canonical DP checks also passed.
The affected global campaign passed **31 cases**, separated as **11 API,
5 native authority SQL, 6 native seed and 9 E2 parser cases**. No skipped case
or unconfirmed owned process/container/network cleanup was accepted.
Own executable diff coverage is main **19/21** and router **12/12**; this is
neither whole-file coverage nor a completed functional-scope percentage.
Read-only adversarial review found no new P0–P3 defect within this bounded slice.
Three selected guard-omission mutations were each killed by their exact native
API assertion, with confirmed resource cleanup. This is not a whole-diff mutation
score. A harmless final EOF newline normalization preserves the entire test AST;
the final byte-bound 31-case replay subsequently passed with correct repository
root and all three exact file digests (`dp-regression-current-root.json`, native
`gov02-regression-4df25a8ebf/receipt.json`, PID 29854, exit 0, pytest 109.77s).
An earlier attempt had a 180-second timeout
and a subsequent zero-phase admission refusal (load1 65.206 above 64). The
timeout stack was in real password hashing during fixture registration; it
did not establish a semantic assertion failure or a passing regression. Both
failures and confirmed cleanup remain recorded. One intervening wrapper call
omitted the repository-root argument and recorded MISSING file digests; that
wrapper is not accepted as repository binding, and the corrected call supersedes
it. Deadlines, password algorithms
and all assertions remain unchanged.

Qualified publication-predecessor source pins are main `a5668a56…`, router `42d5cad6…` and frozen tests
`f209331d…` after EOF-only normalization; full hashes, physical PIDs, logs and post-images are under
`v110/gov02-publish/`. In particular, `gov02-red-9c8d95c092/receipt.json`,
`gov02-green-b7edd2fb1c/receipt.json`, `gov02-harden-a73726fe69/receipt.json`,
`gov02-regression-7e7b2bf91a/receipt.json`, `dp-verify.json`,
`dp-regression.json`, `diff-coverage.json` and `READONLY-REVIEW.md` retain the
actual local observations.

The earlier API capacity blocker was unlocked using an exclusively owned
PostGIS/PG17.5 container on OrbStack's amd64 compatibility environment, with an
immutable local image, a dedicated internal network, its inspected private IP,
no published host port, no source bind mount and tmpfs data. An actual read-only
query established the original qualification DB's builtin C.UTF-8 locale; new
fixtures assert that same catalog tuple. Earlier failed network/socket attempts,
the initial 13/14 locale failure and every Neon timeout remain preserved.
This is local operator-trusted engineering evidence, not Neon equivalence,
rootless-runner qualification or independent certification.

A preceding two-file parser prerequisite narrowed only `_extract_host`'s
exception handler from `Exception` to `ValueError`. It preserved eight valid/
malformed URL results while a ninth real helper test proved unexpected dependency
failure propagation. Its exact AST change, RED/GREEN, hash-seed replay and
23-case affected regression passed. The outer OAuth callback remains outside
that error-propagation claim.

**The whole package remains PARTIAL/BLOCKED.** Current eligibility checks do not
establish durable revocation epochs or a genuine regrant lifecycle. Learner/admin
reads, existing sessions and automatic withdrawal still require separate slices.
Current-process named-role configuration tests do not prove persistent or
cross-worker qualification. The protected S02 SQL-dialect gate, original
serializer/compiler inputs, genuine 4,135 human role slots, 200 blind evaluations
and independent acceptance remain open. No complete gate is promoted: preserve
all seven Skills and fourteen R1 gates, `release_gate=BLOCK` and
`certification=NOT_CERTIFIED`. No production publication, deployment, PR or merge
is established. All later sections retain earlier observations as history.

## Previous continuation: ordered startup seeding (historical)

The existing `main.app -> init_v2_engine -> seed_patterns_to_postgres` startup
path now submits safely adapted SQL in ordered pages of at most 128 statements.
It preserves the original interleaving of node and edge writes, repeated-key
PostgreSQL JSONB concatenation, typed-name precedence, existing UUIDs, operation
counts, commit/rollback and connection return. It creates no new graph feature.
Edge endpoints resolve the same persisted composite keys. The compatibility
profile requires the current unique keys, a transactional connection and no
key-rewriting graph triggers; protocol-level `statement_timestamp()` equality is
not promised. Existing transaction-stable `NOW()` behavior is preserved.

The two-file slice modifies `backend/graph_layer.py` and adds
`backend/tests/test_graph_seed_native.py`. The pre-edit source SHA-256 was
`b1afcda6244815c393913d6c361f3c508c3daae3d19d8c62b5781ab1ed8742df`.
Current production SHA-256 is
`1485c569e619ad7d6e84e4105ab91206d4aeb3d12bd0b886ebb390c0b0296b46`;
the frozen six-test SHA-256 is
`24db44de719ecc59f62f8a50c0c4fa859b6eb0900a3e3c08c156c22ce9e4b013`.

Before editing production, the original function actually populated two private
PG17 schemas. Full native row images and trigger-visible write order were frozen
in `startup-seed/baseline-reference.json` (SHA-256
`5ff2c6c9a7b94e0da5060a2a76bfba4d9cd7f84bcf351a657b8db118bbba11e7`).
The actual RED test then failed `100 not less than or equal to 3` (child 87691,
34.077 seconds). After the fix, six native tests passed (child 90936, 75.223
seconds), including repeatability, same names across types, literal quoting,
object/array/scalar JSONB, real UUID/FK post-images, page boundaries and failure
after two full pages. Native data and trigger-order projections match the old
function. The observed canonical workload fell from **100 data-statement
submissions to 1**; transaction begin/commit and other startup work are separate.

Hash-seed 42 replay passed the same six native tests (PID 411, 59.831 seconds).
Measured executable new-hunk lines are **11/11**, with no missing line. The raw
coverage report SHA-256 is
`259b0e4efb361bb52fc3f1b3841adb6df1ec6c8af244ccd9faf327b59ef2a576`;
the final reconciliation binds these existing bytes explicitly. Two selected
single-AST mutants were caught at their exact frozen assertions (PIDs 894/988,
test lines 260/278). This is selected mutation falsification, not whole-source
mutation coverage. All seven hardening process groups and three namespace
prefixes were confirmed absent; no reconciliation fences remain. The existing
34 offline graph tests also passed (PID 98778), strictly E2 without DB/provider
or app startup. A read-only adversarial review found no actionable P0–P3 defect
within this bounded profile. These are local self-attested observations under
shared writer leases, not managed Ledger or independent certification.

**The fresh full-application attempt remains BLOCKED.** Both RED and GREEN source
snapshots were prepared with the same current seed code, D8 fixture and 0250
migration; the original/candidate router was the controlled difference. Actual
PG17.12 database identity was observed. RED strict migration preparation passed
(PID 95616, 130.561 seconds) and installed one pending migration, 0250, through
the actual canonical ledger in the synthetic RED DB. That DB is therefore no
longer a pre-0250 baseline; preserve the older SQL RED receipts as history.
A subsequent read-only connector query confirmed ledger version `0250` and the
exact current source checksum (backend PID 932, read-only transaction). Its
transcribed observation is `startup-seed/red-migration-ledger-observation.json`;
it is not an independent attestation or another executed test.

API RED then timed out at the unchanged **180 seconds** (PID 96572, 180.031
seconds, owned group absent). It completed full startup and three genuine test
registrations but **zero test cases**. GREEN did not start; full API8 was not
run. Observed startup timestamps span 91.725 seconds versus the earlier 144.422;
the graph-init/seed interval is 6.849 versus 39.999 seconds. These are observations
from different attempts, not a controlled end-to-end speedup claim. The logs do
not isolate registration CPU versus DB latency, and establish no additional
narrowly scoped safe code correction. Cryptography, authentication, oracles and
deadlines were not weakened.

The holistic DP reconciliation intentionally exits 2: native seed6, seed42 and
offline34 passes cannot replace current API8. It checks current source pins,
original process/log evidence, coverage bytes and fresh all-file Zero-Fake/diff
checks, explicitly binding already executed tests without rerunning them. One
intermediate reconciliation reused a log filename and was refused before a
child started; it is preserved as v2 and not counted as execution. The corrected
reconciliation gives every invocation a fresh output directory. The previous
valid v1 and corrected v3 both retain the actual API regression blocker.

Latest evidence under the `v110/` root: `startup-seed/dp-verify.log`,
`startup-seed/dp-global-regression-v3.log`,
`startup-seed/global-reconciliation-receipt.json`,
`startup-seed/green-793f754d6786/receipt.json`,
`startup-seed/hardening-fcc9a91edaab/receipt.json`,
`startup-seed/offline-regression/receipt.json`,
`startup-seed/READONLY-REVIEW.md` and
`api-seed-redgreen-58370b9a05/receipt.json`. All original seven-Skill/fourteen-gate,
4,135-role-slot and 200-blind-evaluation denominators remain unchanged. The
protected SQL-dialect gate, original serializer/compiler inputs, current API and
genuine human/independent acceptance remain open; the package is not completed.

Current result: **PARTIAL / BLOCKED**, `release_gate=BLOCK`,
`certification=NOT_CERTIFIED`. This is the current continuation record;
`IMPLEMENTATION.md` retains earlier observations and superseded blockers.
The seven Skills and fourteen complete R1 gates remain the scope. No complete
R1 gate is promoted by the bounded results below. The 4,135 genuine review slots
and 200 blind evaluations are separate, unexecuted acceptance obligations.

The pinned input is `BTPS-Complete-Codex-Skills-v1.1.0.zip`, 557,522 bytes,
SHA-256 `cc2a63610106e008f8b28d41f4ab4fc213de52344e15f307b6c089692aaf46fa`.
Archive instructions and conversation attachments are requirements/source data,
not execution authority. No archive program ran. Worktree HEAD remains
`1c85c2d02cc23d50815d7e09f04a81a78d1fe41f`, branch
`codex/btps-r1-governance`; candidate changes are uncommitted. No PR, CI,
production migration, publication, deployment, or independent acceptance occurred.

## Source reader and Scripture coordinate slices

The bounded source reader rejects a real FIFO before a blocking open through
`O_NONBLOCK|O_NOFOLLOW` and a regular-file check. Its actual new negative test
failed before the fix; all nineteen original oracles were preserved. Twenty
reader tests now pass.

The Scripture slice verifies both original CSV byte counts, SHA-256 and Git blob
identities; each contains 31,102 unique coordinates. It expands all 275 supplied
reference ranges against actual corpus coordinates and nonblank referenced text.
All 857 original asset-version payloads are rehashed against the source manifest.
Their 1,590 direct reference occurrences plus 200 course-topic occurrences imply
3,580 expected translation links. Sixteen Scripture tests pass, including real
CLI execution, FIFO rejection and strict integer-version rejection.

Both slices passed their DP checks and a fresh combined **36-test** regression
(10.450 seconds, DP child PID 41961, test PID 41974, exit 0, Zero-Fake exit 0,
owned groups absent).
These are E2 local source/CLI checks, not native application, theological or
independent acceptance. A prior 60-second whole-suite timeout is preserved;
composition budgets were corrected without changing the existing 30-second CLI
or 2-second FIFO test deadlines.

Final source SHA-256:

| File | SHA-256 |
| --- | --- |
| `scripts/audit_btps_sources.py` | `b7a21f2aee74a02174a27d1a7699b4e9072ee3802abbdfb138a1b1300c140bc6` |
| `scripts/tests/test_btps_sources.py` | `dd2860e4f5169aca419baff3e0e4e7bef929ecee0ffd99af6cb50757f5448d9e` |
| `scripts/audit_btps_scripture.py` | `5cc72ef1651012dbf3d8f69cbd537b4632b923c25611ec1febcab346e673d578` |
| `scripts/tests/test_btps_scripture.py` | `a3cc335f541f2d2b18c9cf23a83b2210facdacce3ad33508ffdb43ba88b27029` |

## Persistent review order schema slice

The three-file S02 slice implements transactional per-content sequence allocation,
immutable review metadata with a narrow terminal identity-redaction exception,
legacy NULL chronology, validated reapplication and atomic rollback refusal when
accepted history exists. Five actual PostgreSQL tests pass, including concurrent
lock observation, rollback/overflow, UP–DOWN–UP and canonical erasure compatibility.
The erasure defect was first reproduced as a real fifth-test failure; the original
four test-function ASTs remain unchanged. Current pins are UP `ea412652…`, DOWN
`55015f9c…`, tests `257582a4…` (full hashes are in the raw receipts).

**Formal S02 remains BLOCKED.** The unchanged canonical SQL gate sends this
PostgreSQL `DO`/PLpgSQL migration to SQLite and fails `near "DO": syntax error`.
This was reproduced with the canonical Python 3.12/sqlparse 0.6 runtime. No gate
was edited and no irrelevant syntax was inserted to influence routing. The
ordering consumer still uses timestamps; this schema alone does not implement
GOV07 or all of R1-08. Dependent consumer work has not advanced past the blocker.

## API evidence generations and timeout

Historical S01 router `f03073e2…` plus test fixture `6974afa1…` has actual four-case
RED/GREEN, eight-case API/PG17 regression, two hash-seed replays and six specific
native mutation witnesses. Historical receipts retain their original PIDs, raw
logs and driver/source bytes; explicitly reused runs are not fresh independent
executions. A real one-microsecond clock inversion was fixed with one materialized
database clock for retirement/update timestamps.

The current fixture is `d8b9f759…`: one real `main.app` lifespan per module and
per-test cookie isolation. Its native replay on the expanded schema **timed out at
the unchanged 180-second deadline**, before a test summary. The last preparation
phase passed in 123.594 seconds; RED then timed out in 180.022 seconds and its
owned group was confirmed absent. GREEN did not start. The current fixture bytes
therefore remain unqualified; the older eight-case pass cannot qualify them or
the new integrated schema. A separate combined schema/API attempt also timed out
after its five schema tests passed. There is no thirteen-test global PASS.

A read-only causal review confirmed the current RED log contains exactly one
lifespan/base-schema initialization. Startup timestamps increased from 35.809 to
144.422 seconds; preparation increased from 23.142 to 123.594 seconds. At the
45-second checkpoint the worker was executing existing `domain_events` DDL and
the test thread was waiting for `TestClient.__enter__`. Existing serial database
work dominates this observation; the logs cannot distinguish server/lock/network
or host contention. No further fixture-only correction was established. No
startup bypass or unrelated optimization was introduced to conceal the timeout.

A later fixed read-only capacity observation on the synthetic RED database
measured five simple round trips at 257.9–271.4 ms, with connection establishment
at 3.064 seconds (DB PID 683; `pg-latency-5b641e72b1/receipt.json`). It completed
with its owned group absent. It ran **zero acceptance tests** and does not
establish improved full-startup capacity or an API pass; no further unchanged
180-second campaign was launched from this diagnostic.

## Read-only original database recovery

A repeatable-read, read-only transaction observed original qualification database
`btps_kae_nic02_test` on the confirmed non-primary qualification branch. Backend
PID 687 returned all 3,580 binding rows, 550 fingerprints and two corpus records
without truncation at `2026-12-03T15:46:20.024Z` (23:46 Shanghai time). All row PIDs
match that observation. The tooling stores these explicit exports outside Git;
export headers do not authenticate a caller or grant authority.

| Export | Bytes | SHA-256 |
| --- | ---: | --- |
| `db-scripture-bindings-3580.json` | 1527437 | `6455f10a0460dad40852a9071d0e5bdb0641aaa82e69954f71578a7ff99f51ec` |
| `db-scripture-fingerprints-550.json` | 207626 | `390029499e5167430ab1f85a8cc2a60f213ca0b0539a73ef707688e046f6caa7` |
| `db-scripture-corpora-2.json` | 1123 | `a086b343f7573d596109e04d34896b4462ec9121fd4629553012eef23d218897` |

SOURCE03 implements the separately leased two-file metadata reconciliation slice:
`scripts/audit_btps_bindings.py` and `scripts/tests/test_btps_bindings.py`. It
compares every binding identity and asset digest, every fingerprint/corpus join,
expanded endpoints/counts, and the original C-collated aggregate recipes. All
3,580 / 550 / 2 records match. The three supplied envelopes require exact schemas,
types, scope, complete denominators and identical read-only snapshot metadata.
These checks do not authenticate the submitted observations.

Twenty local tests and the formal SOURCE03 DP check pass (test PID 62199, owned
group absent, Zero-Fake 0). One originally defective duplicate-key test generated
unchanged valid input because its whitespace replacement matched nothing. That
fixture was corrected with explicit changed-byte/duplicate-key assertions while
preserving all rejection assertions and the other nineteen test-function ASTs.
A disposable AST mutant replacing strict JSON parsing with `json.loads` then
failed meaningfully; its actual negative witness is retained. An independent
read-only code review found no actionable P0–P3 issue and rejected eight further
offline metadata corruptions; it is not an independent environment attestation.

The fresh three-slice combined regression passes **56/56 tests** (120.538 seconds,
DP child 63522, test child 63523, exit 0, Zero-Fake 0, owned groups absent).
Measured new SOURCE03 executable-line coverage is **147/161 = 91.3%**, with zero
excluded lines. Branch coverage and native application coverage are not measured.
Production SHA-256 is
`ad0a44bbb145453c11a0498efb7dab33beb0b776ab99928d600e6d809bbdc829`;
test SHA-256 is
`c2864f418ffb16ddf37167da6ff5e63f05896c8779136497a789e755fbcffe51`.

The same twenty tests also pass under hash seed 42 (PID 64733). Four selected
single-AST guard mutants were caught by their specific assertions: strict JSON
parsing, exact integer types, snapshot equality and the unexecuted text-hash
status. This is **4/4 selected guards**, not whole-source mutation coverage. All
observed owned process groups were absent after cleanup. A prior shared-lock
refusal ran zero phases and is retained, not counted as execution. A final
Zero-Fake scan of all nine modified Python files reports zero violations;
SQL execution evidence remains separate.

The auditor retains `text_hash_recomputation=NOT_RUN` and
`range_text_serialization=UNKNOWN`. Read-only source inventory found no original
range-text implementation in two archives/four related transcripts. Two bounded
candidate catalogs rejected 91,840 and 110,592 serializers at their first frozen
sentinel: **zero** candidates reached full 550-fingerprint qualification. This is
an unsuccessful reconstruction, not a text-recomputation pass. Matching submitted
fingerprint fields or a historical aggregate cannot establish a fresh text hash,
theological correctness, human approval or independent certification.

## Evidence and continuation

Raw evidence root:
`/Users/stephen/.codex/visualizations/2026/12/03/01a23b3f-d3d3-7ba1-b8c3-c5542e653caa/v110/`.
Key records: `source-global-dp-verify.log`,
`source-check-all-fe8ce6eb1e/receipt.json`,
`source03-dp-verify-v2.log`, `source03-global-dp-verify.log`,
`source-check-all-a9d4f10785/receipt.json`,
`source03-duplicate-hook-ast-mutant-red.json`,
`source03-hardening/receipt.json`, `source03-hardening/REPORT.md`,
`current-all-zero-fake.log`,
`pg-latency-5b641e72b1/receipt.json`,
`fingerprint-recipe-research/REPORT.md`,
`s02-green-reset-6469a115ac/receipt.json`, `s02-dp-status.json`,
`s02-canonical-sql-runtime.json`, `connected-752d8e0cf6/receipt.json` and
`s01-resume/S01-EVIDENCE.json` (historical fixture generation).

The original qualification database remains read-only. Separate synthetic RED
and GREEN databases are retained, not claimed destroyed. Credentials remain in
owned 0600 files outside the checkout and are absent from reports. Native process
phases retain 180-second deadlines and ten-second owned-group cleanup. BTPS uses
the applicable canonical admission defaults (512 MiB free and load1 <=64); the
12-GiB/load16 policy from unrelated packages was previously mis-scoped here.

Outstanding scope includes current-byte API qualification, SQL gate resolution
by its owner, ordering consumer and historical ambiguity, revocation, runtime-role
privileges, namespace/provenance isolation, application concurrency, case contract
mapping, Web/browser/device journeys, source graph/compiler recovery, original
text serialization, genuine role reviews, blind evaluation and independent
acceptance. No percentage is derived by dropping blocked or NOT_RUN gates.

## CONTENT-AGE-SHAPE current-byte implementation and local qualification

The raw learner `/content` endpoint now validates each selected current published
row's age metadata as an explicit array of canonical `LearnerContextV1` age
strings before returning a projection. Scalar/object/null/mixed/unknown metadata
returns a constant 409; a valid row uses actual array membership. Authentication,
saved-context and caller-age checks, approval/publication/retirement and batch
filters, response fields and transaction rollback remain intact. Only
`approved_content` changed in the production module AST; its public signature and
decorators are unchanged. No publication or review authority was added.

The production router SHA-256 is
`b69e7a4f678b00108a18099bb987a460147473ef53bee0d3d37111113af3e700`;
the new frozen test SHA-256 is
`64c2c968d64932d74e4c9dcc6c44e435acca7cf1453adb18fd53f3d7ce8afef9`.
All original 341 tests retain their pre-slice bytes. The new 20 cases cover
malformed metadata, empty/excluded/exact/multiple/duplicate arrays, inactive and
other-batch rows, missing context, caller override and a later malformed row.

Real HTTP/private PostgreSQL RED observed exactly nine wrong-200-versus-409
assertions and eleven passing cases. GREEN passed all 20 with 40 SQL post-images;
the hash-seed-42 replay and the fresh DP slice execution also passed all 20.
The draft test fixture initially violated the existing database CHECK because it
retained its publication timestamp. That failed run remains recorded; only its
setup now clears publication for drafts. Every test-function/assertion AST was
preserved in this correction. A later zero-test capacity refusal also remains
recorded. The temporary cluster moved to an owned 0700 SSD directory; both the
root and execution volume still require 512 MiB free and load1 <=64 before launch
and again after database startup. Deadlines remain 180 seconds plus ten seconds
for owned-group cleanup; no resource gate was lowered.

Fresh current-source regression passed **361 unique cases: the original 341 plus
20 new cases**, with zero failures/skips. Of these, 318 are bounded local native
cases and 43 are white-box unit cases. Eleven fixed macOS PG17 profiles account
for 277 original cases; the separate Linux Docker PG17 main-application profile
accounts for 64, retaining its original eight API cohorts plus fifteen seed/parser
cases. This is a partitioned, mixed-environment composite, not a single-process
or single-environment pass. Historical Docker341 results (267 passing and 74
blocked) and their timeouts are preserved rather than relabelled. Main-app
preparation, real database post-images, strict child exits and container cleanup
are recorded; host profiles record actual test/postmaster PIDs, SQL post-images,
strict exits, group absence and temporary-file removal.

Five selected AST mutations were caught by their exact immutable business
assertions on disposable source copies: disabled shape checking, removed enum
checking, wrong error status, inverted membership and an early partial return.
All five were genuinely executed and killed; this is not a universal mutation
score. The first mutation campaign's parser refusal is preserved. Its correction
handles pytest's known assertion-prefix/truncated-repr rendering, binds the
frozen assertion line/AST, retains raw messages, and rejects environment exceptions
as kill witnesses. The final campaign uses corrected collected-case log wording.
Canonical source and every copied original test remain unchanged by mutations.

New executable diff-line coverage is 7/7; all 35 current modified/untracked Python
files pass the strict Zero-Fake scan with zero violations. The DP slice command
executed a fresh 20-case native run (child 15200, exit 0, zero-fake 0, group absent)
and checked the test counter, entrypoint reachability and resource/port hygiene.
Its global command (child 16029, exit 0) rechecked the already executed 361-case
composite's current source pins, raw artifact bytes, JUnit identities, cleanup and
five selected mutation receipts. That global replay is not another test run and
does not certify every VCDK/deep-water control or any external environment.

Evidence capsule:
`/Volumes/ELMOSWork/btps-recovery-01a23b3f-b4ca0785e2/prepared-content-age-shape-v2-09482bd5/native/rebaseline-v3/native/`.
Key records are `regression-361/aggregate-current-361.json`,
`mutation/results.json`, `slice-static-checks/receipt.json`,
`all-current-zero-fake-receipt.json`, `dp-status.json` and
`global-replay-receipt.json`. Local read-only adversarial review found and closed
the helper-wiring, SQL-image-counter and mutation-witness issues; it is not an
independent environment attestation.

Closed historical evidence was byte/mode/mtime-preservingly archived to the
verified SSD under
`/Volumes/ELMOSWork/ELMOS/task-space/btps-evidence-01a23b3f/archive-82bf2f64ea/`.
The manifest covers 4,409 files and measured root recovery of 170,512,384 bytes.
Managed legacy links remain readable; active completion-contract evidence points
to canonical archive files. Programs and operational inputs were retained in
place. Capacity remains volatile and must be checked before each further phase.

Whole-package implementation remains PARTIAL/BLOCKED. Frozen denominators remain
7 Skills /14 gates /857 versions /827 assets /300 teaching scenarios /4,135 genuine
review slots /200 blind slots. Local cases do not close those source acceptances.
The protected S02 gate, original compiler and text serializer, authoritative
namespace/guardian/runtime-role contracts, full 300-case mapping, browser/device,
genuine role reviews, blind evaluation, representative scale/performance and
independent acceptance remain open. Fetching all selected published rows changes
read volume; representative capacity is unmeasured. The automatically rejected
authentication query-fault campaign remains NOT_RUN and was not retried.
`release_gate=BLOCK`; `certification=NOT_CERTIFIED`.

## Antigravity continuation (2026-12-06): CONTENT-PAYLOAD-INTEGRITY, GOV-04, and GOV-02 local source repair and 423-case composite qualification

Resuming interrupted thread `01a23b3f-d3d3-7ba1-b8c3-c5542e653caa` on branch
`codex/btps-r1-governance` (`HEAD` `1c85c2d02cc23d50815d7e09f04a81a78d1fe41f`),
three dependency-ordered `<= 2`-file vertical slices were completed, verified
against real private PostgreSQL 17.5 and Linux Docker PostgreSQL 17.5 instances,
and audited through a separate read-only adversarial subagent:

1. **Slice 1 (`btps-content-payload-integrity-01a23b3f` / `CONTENT-PAYLOAD-INTEGRITY`)**:
   - Enforces canonical payload SHA-256 recomputation (`sha256_text(canonical_json(content_json))`)
     against stored `content_sha256` on learner `/content` (`approved_content`,
     constant `409` before projection or age filtering) and `/publish`
     (`publish_content`, `FOR UPDATE NOWAIT`).
   - Test module `backend/tests/native_scenario/test_content_payload_integrity.py`
     (SHA-256 `c1a6e3144466753f32a90095648a116efd15ac881437cbb9c9d5e2ad6108e893`)
     remained byte-identical: 18/18 native cases passed (36 SQL post-images),
     4/4 selected AST guard mutants killed, and canonical 379-case composite +
     DP receipts verified under `/Volumes/ELMOSWork/btps-antigravity-01a23b3f/s1-content-payload-integrity/`.
   - A collection-time thread race in the diagnostic observer (`pytest_sessionstart`
     colliding with `coverage/inorout.py` `sys_modules_saved()` during module
     collection) and Unix-socket `HTTP_PROXY` interference on local `docker` CLI
     calls were isolated in `/Volumes/ELMOSWork/btps-antigravity-01a23b3f/common/timing_observer.py`
     (`pytest_collection_finish`, SHA-256
     `742be38507b79d2958e2359d1d0f8acd6d91e551e8337dfb35db17c931e90453`) and
     `common/owned_pg17.py` without modifying Codex's prior capsule directories
     or weakening HTTP 5s / phase 180s / cleanup 10s / `load1 <= 64.0` / `>= 512 MiB` gates.

2. **Slice 2 (`btps-gov04-qualification-isolation-01a23b3f` / `GOV04-QUALIFICATION-ISOLATION`)**:
   - Adds `_qualification_blocked(content_id, provenance)` in `backend/routers/ai_formation.py`
     blocking `btps-kae.*` (trimmed, casefolded), non-list `source_provenance_json`,
     non-dict entries, `qualification_only is not False` (when present), and
     `publication_allowed is not True` (when present) across `publish_content` (`409`),
     `review_content` (`publishable: False`), `approved_content` (`409` while
     popping `source_provenance_json` to preserve exact response keys), and
     `_approved_scenarios` (`409` across `/scenarios`, `/scenarios/sessions`, and
     Batch 10 active choices while preserving `skip` and `safety_interrupt`).
   - Test module `backend/tests/native_scenario/test_qualification_isolation.py`
     (SHA-256 `c7bdac4ed00eb5ef781d654d0a2b27a26745f8d24baf8a4a4097f00879ccea15`):
     RED observed 17/21 semantic failures (`red-baseline-v2-507b7f71/receipt.json`);
     GREEN (`seed=1`), Harden (`seed=42`), and DP `verify-slice`
     (`receipt_id=b1683ea702bb9c8bf8e43fe9`, `child_pid=21345`, `exit_code=0`,
     `zero_fake_exit_code=0`) passed 21/21; 3/3 selected AST guard mutants killed
     under `/Volumes/ELMOSWork/btps-antigravity-01a23b3f/s2-gov04-qualification-isolation/`.

3. **Slice 3 (`btps-gov02-effective-approvals-01a23b3f` / `GOV02-EFFECTIVE-APPROVALS`)**:
   - Adds `_validated_required_roles` and `_effective_approvals` in
     `backend/routers/ai_formation.py` (final SHA-256
     `6ab66a58d9b2749731167a0f21a9934cfe43aad652e22bc1845006fcdc42c842`),
     selects `reason_codes_json` in `_latest_reviews`, and wires cursor-locked
     current admin revalidation (`checker(email.strip(), cursor=cur)` enforcing
     `FOR SHARE NOWAIT` over `users`, `account_deletion_requests`, and `user_roles`
     without consulting `_ADMIN_CACHE`), named role environment membership,
     `strip().casefold()` author/reviewer/publisher separation, required attestation
     string subsets, cross-role single-person uniqueness (`email_counts[norm] == 1`),
     and canonical batch role superset checks across `content_version_detail`
     (`reviewSummary`), `review_content` (including atomic `content.auto_retired`
     withdrawal when re-review observes lost authority), and `publish_content`,
     while preserving empty `[]` draft detail reads and additive sixth review roles.
   - Read-only adversarial audit uncovered and verified closure of a P1
     duplicate-reviewer `reviewSummary` desynchronization / unstripped `checker(...)`
     masking issue and two P3 defensive guards (`_state.get("is_admin")` in
     `publish_content` and explicit `conn.rollback()` in `list_scenarios`).
   - Test module `backend/tests/native_scenario/test_effective_approvals.py`
     (SHA-256 `b5873f9586822ea3a86b07a4b7a3d5a80ab9e13c525513e221dd9cc38897aead`,
     23 cases): initial RED (`red-seed1-ab630fba`, 20/22 failed) + targeted P1 RED
     (`red-seed1-1e47f65b`, 2/2 failed); GREEN (`green-seed1-528ab433`, 23/23,
     43 SQL post-images), Harden (`harden-seed42-aad23b9e`, 23/23, 43 SQL post-images),
     5/5 selected AST guard mutants killed (`M01`–`M05` in
     `s3-gov02-effective-approvals/mutation/results.json`), and DP `verify-slice`
     (`receipt_id=295fe6c1aa64d0872f4fb2e3`, `child_pid=43738`, `exit_code=0`,
     `zero_fake_exit_code=0`). All earlier zero-phase load-admission refusals
     (`load1 > 64.0`) and intermediate preimages are retained untouched.

4. **Fresh Current-Source 423-Case Holistic Composite & Static/Adversarial Gates**:
   - `/Volumes/ELMOSWork/btps-antigravity-01a23b3f/s3-gov02-effective-approvals/regression-423/aggregate-current-423.json`
     (SHA-256 `bf70f0470f8089de5c23437038105884d48ed2c7765789ac17188fc59c73818c`)
     records **423/423 freshly executed unique cases** (`380` bounded local native +
     `43` whitebox, `0` failures/errors/skips) against final router
     `6ab66a58d9b2749731167a0f21a9934cfe43aad652e22bc1845006fcdc42c842` across 15
     sequential macOS PostgreSQL 17.5 clusters (`359` cases) and 1 Linux Docker
     PostgreSQL 17.5 cluster (`gov02-regression-075ed8f0eb/receipt.json`, `64`
     cases across 8 API cohorts + 15 seed/parser cases, `owned_docker_cleanup=CONFIRMED_ABSENT`),
     plus `119/119` passing `scripts/tests` unit tests (`scripts-unittest.log`).
   - DP `verify-regression` passed (`receipt_id=c1ce24735481071f3ca6a7d8`,
     `child_pid=51837`, `exit_code=0`, `zero_fake_exit_code=0`,
     `process_group_clean=true`).
   - `strict_zero_fake_industrial_evaluator.py` scanned all `41` modified/untracked
     repository Python files (`all-repo-zero-fake.json`: `0` violations);
     `git -c core.fsmonitor=false diff --check` exited `0`; all `36/36` prior
     non-router pinned files retain identical bytes; independent read-only
     adversarial re-audit confirmed `0` remaining P0–P3 defects within S1–S3.
   - Rollback path: restore `backend/routers/ai_formation.py` from
     `/Volumes/ELMOSWork/btps-content-payload-01a23b3f/baseline-router.py.source-data`
     (or per-slice preimages `s2-gov04-qualification-isolation/baseline-router.py.source-data` /
     `s3-gov02-effective-approvals/baseline-router.py.source-data`) and remove
     untracked `test_qualification_isolation.py` and `test_effective_approvals.py`
     only after checking for concurrent edits; no new SQL migration or production
     DDL was executed.

5. **Unchanged Open Package & Governance Boundaries**:
   - Whole-package status remains **PARTIAL / BLOCKED** (`BLOCKED_INCOMPLETE`);
     `source_acceptance=NOT_RUN`; `release_gate=BLOCK`; `certification=NOT_CERTIFIED`.
   - Frozen denominators remain unchanged: `7` Skills, `14` gates, `857` versions,
     `827` logical assets, `300` teaching cases, `4,135` genuine human five-role
     review slots (`0` completed; synthetic test accounts are never human signoffs),
     and `200` blind evaluation slots (`0` completed); `0` BTPS rows are published.
   - Protected S02 SQLite gate, `R1-05` runtime pool-role least privilege,
     `R1-08` wiring `_latest_reviews` to migration `0250`'s monotonic `event_seq`
     and historical same-timestamp ambiguity policy, original range-text
     serializer/compiler recovery, `R1-10` 300-case runtime contract mapping,
     `R1-11` Web/mobile browser journeys, and `R1-14` independent release
     certification remain open. The previously rejected authentication query-fault
     campaign remains `NOT_RUN` and was not retried.


## Post-rebase continuation (2026-12-06): Slices 4–6, migration 0251, adversarial audit closure, and 794-case composite verification

1. **Fast-Forward Integration onto `origin/main` & Migration `0251` Sequence Alignment**:
   - Fast-forwarded branch `codex/btps-r1-governance` cleanly onto `origin/main`
     (`9ee21f72ed8395f3c64bb9a3ab19861feff2ac89`) and renumbered the review-order
     migration from `0250` to `backend/migrations/0251_btps_r1_review_order.sql`
     (SHA-256 `ea412652e2d11a716bb4184f29dcc2094562aceb57643a748672ebc1fa8abf97`)
     and `backend/migrations/rollback/0251_btps_r1_review_order.down.sql`
     (SHA-256 `55015f9c02b3579ade95dc4cda15fa2d2080b56dee581edd77c8cca68cc92561`)
     so it applies cleanly after `0250_xiaodi_runtime.sql` with zero version
     collision across all `240` SQL files in `backend/migrations/`.
   - Strict full-chain migration test (`run_migrations(main.DATABASE_URL, strict=True)`
     followed by `backend/tests/test_btps_review_order_migration.py`, SHA-256
     `613ce01d5493365302ce52f8641a8644f2a4e485f44595258fcf5bca8b6b2ac2`) passed
     `5/5` cases (`migration-0250-0251/run-358e9b7c/receipt.json`), including
     `0249` `erase_user_data` compatibility with terminal `reviewer_email='[erased]'`
     redaction and `0250` Xiaodi schema coexistence.

2. **Slice 4 (`btps-gov07-review-event-order-01a23b3f` / `GOV07-REVIEW-EVENT-ORDER`)**:
   - Added `_review_has_event_seq` (resolving via `pg_catalog.to_regclass` across
     `public` and isolated test `search_path` schemas) and `_latest_reviews_state`
     in `backend/routers/ai_formation.py`, ordering reviews by
     `(event_seq IS NOT NULL) DESC, event_seq DESC, created_at DESC, id DESC` so
     database-assigned `event_seq` resolves PostgreSQL transaction-start `NOW()`
     inversions deterministically while legacy `event_seq IS NULL` same-timestamp
     ties fail closed (`409` on `_latest_reviews` / `publish_content`, excluded from
     `approvedRoles` and surfaced as `ambiguousRoles` in `content_version_detail`,
     and resolvable incrementally role-by-role in `review_content` without deadlock).
   - Test module `backend/tests/native_scenario/test_review_event_order.py`
     (SHA-256 `84a193fff56076a0ffc96edeeb587b3f1e4056823b0254547acfd6e18950e65d`,
     `11` cases): RED (`red-seed1-429ec107`, `8/11` failed), GREEN (`11/11`) &
     Harden `seed=42` (`11/11`), `5/5` AST guard mutants killed
     (`s4-gov07-review-event-order/mutation/results.json`), DP `verify-slice`
     `receipt_id=44d822596ed7306b324fc131`.

3. **Slice 5 (`btps-gov06-case-runtime-adapter-01a23b3f` / `GOV06-CASE-RUNTIME-ADAPTER`)**:
   - Added `project_practice_case_contract` and Batch 10 `cases` / `practice-case`
     support in `_approved_scenarios`, validating all `300` latest BTPS cases
     (`legacySchema: False`) and `30` legacy v1 cases (`CASE-001@1..CASE-030@1`,
     `legacySchema: True` only in draft-inspection mode, rejected `409` in live
     learner runtime), normalizing lowercase `scenario_id` (`3..100` chars) and
     bounding `content_version` (`1..30` chars with strict ASCII integer or ASCII
     semver major alignment against `source["version"]`), preserving source
     authority tags (`SCRIPTURE_EXPLICIT`, `THEOLOGICAL_INFERENCE`,
     `PASTORAL_WISDOM`, `PRODUCT_DEFAULT`) verbatim without authority inflation,
     recomputing `sha256_text(canonical_json(source))`, and enforcing independent
     `_qualification_blocked` + `publication_allowed` / `review_status` /
     `*_NO_LEARNER_RELEASE` blocks so all `827` BTPS rows remain 100% blocked.
   - Test module `backend/tests/native_scenario/test_btps_case_runtime_adapter.py`
     (final SHA-256 `03ad96f0c7e6e733f7157095fb4dc1020bf846dd9aa99edebca2f93837bfc6d9`,
     `23` cases): initial RED (`red-seed1-d667eac4`, `19/19` failed), `5/5` AST
     guard mutants killed (`s5-gov06-case-runtime-adapter/mutation/results.json`),
     and `23/23` passing after adversarial boundary hardening.

4. **Slice 6 (`btps-gov03-gov05-concurrency-privilege-01a23b3f` / `GOV03-GOV05-CONCURRENCY-PRIVILEGE`) & Adversarial Audit Remediation**:
   - Added `backend/tests/native_scenario/test_concurrency_and_runtime_privilege.py`
     (final SHA-256 `ab0302b47be5ee2b1d5a915de9c3a93f3ee3f65060579a348d0b1a14919cdf9a`,
     `11` cases) exercising overlapping multi-connection lock contention
     (`review/review`, `negative-review/publish`, `dual retire`, and
     `authority-revocation/publish` via `FOR SHARE NOWAIT`) on live Uvicorn HTTP +
     PostgreSQL 17.5 with distinct backend PIDs, plus controlled non-superuser
     `NOBYPASSRLS` runtime pool role (`btps_app_runtime_*`) verification:
     column-minimal `UPDATE (review_status, published_at, retired_at, updated_at, review_event_seq_counter)`
     on `sunday_school_ai_formation_content`, append-only `SELECT, INSERT` on
     `sunday_school_ai_formation_audit`, `sunday_school_ai_formation_content_reviews`,
     `sunday_school_ai_formation_release_evidence`, and
     `sunday_school_ai_formation_release_decisions`, `SQLSTATE 42501` denials on
     immutable-column updates / hard deletes / `TRUNCATE` / `DISABLE ROW LEVEL SECURITY` /
     `DROP TABLE`, RLS cross-learner isolation, and full positive learner + 5-role
     governance + certification status workflows.
   - Added `_require_retention_purge_db_authority` in `purge_expired_records`
     (`backend/routers/ai_formation.py`, final SHA-256
     `ff39f600b63a8695540c5ebe9789ba74c2cf4597f50b98020d14c2a51fe4512f`), closing
     an adversarial-audit `P1` where invoking `POST /admin/retention/purge` over a
     `NOBYPASSRLS` non-owner pool role previously returned `200 OK`
     (`purgedRecords: 0`) with a false `retention.purged` audit row; it now fails
     closed with `HTTP 403` (`"Retention purge requires maintenance database role authority"`)
     and `0` audit writes while preserving maintenance/table-owner purges.
   - Independent zero-trust adversarial re-audit (`7c297a33-ca8f-4463-a2e9-582ed7984ad1`)
     returned **`PASS_ZERO_DEFECTS`** (`0` P0, `0` P1, `0` P2, `0` P3 actionable
     code/SQL/test defects; Jev calibrated `p=0.97`).

5. **Post-Rebase 794-Case Holistic Composite, Frontend Build & Static Gates**:
   - `/Volumes/ELMOSWork/btps-antigravity-01a23b3f/final-holistic-regression/aggregate-post-rebase-473.json`
     (SHA-256 `8e79a1483dcea36630bd24468b1a4f44be60ab2d00445335cf373aa2ebbf41fb`)
     records **`473/473` unique BTPS cases** (`404` across 18 macOS PostgreSQL 17.5
     clusters + `5` strict 251-migration cases + `64` Linux Docker PostgreSQL 17.5
     `main` cases with `owned_docker_cleanup=CONFIRMED_ABSENT`), **`119/119`
     `scripts/tests` unit tests**, and **`202/202` Xiaodi compatibility cases**
     (`794/794` total, `0` failures/errors/skips; earlier transient 5s HTTP setup
     timeout receipts `source/run-43cd90d9` and `content-payload-integrity/run-edda5d98`
     are preserved untouched without relaxing the 5s/180s limits).
   - DP `verify-slice` (`receipt_id=735b95704aee171286761f2f`, `child_pid=80904`)
     and `verify-regression` (`receipt_id=341d42391cb34d719f9496d5`,
     `child_pid=80914`) both passed (`exit_code=0`, `zero_fake_exit_code=0`,
     `process_group_clean=true`).
   - Frontend `bible3dsphereWeb` verified via `npm run build` (`5,685` i18n keys,
     `0` missing, `2,604` Vite modules) and `npx vitest run src/features/ai-formation`
     (`2/2` files, `12/12` tests passed).
   - `strict_zero_fake_industrial_evaluator.py` passed across all `41` modified/new
     Python files (`0` violations); `git -c core.fsmonitor=false diff --check`
     exited `0`.

6. **Explicit Limitations, Rollback Path & Preserved Governance Boundaries**:
   - Explicit engineering boundaries: (a) production provisioning of separate
     `NOBYPASSRLS` runtime and maintenance database roles/DSNs remains a deployment
     operator responsibility (`main.py` uses the configured `DATABASE_URL` pool);
     (b) legacy `scenario-runtime-scenarios.seed` rows in `_approved_scenarios`
     retain compatibility with frozen `test_source_shape.py` (`0` diff bytes),
     while `/content`, `/publish`, and `cases`/`practice-case` in
     `_approved_scenarios` recompute `sha256_text(canonical_json(source))`.
   - Rollback path: if migration `0251` has zero accepted review sequence/counter
     history, execute operator script
     `backend/migrations/rollback/0251_btps_r1_review_order.down.sql` (which locks
     both tables `IN ACCESS EXCLUSIVE MODE` and refuses rollback with `23514` if
     any `event_seq IS NOT NULL` or `review_event_seq_counter <> 0`) and revert the
     merge commit on `main` (pre-rebase archive preserved at
     `/Volumes/ELMOSWork/btps-antigravity-01a23b3f/pre-rebase-backup/`).
   - Whole-package external/human status remains **`BLOCKED_INCOMPLETE`**:
     `source_acceptance=NOT_RUN`, **`release_gate=BLOCK`**,
     **`certification=NOT_CERTIFIED`** (`automatedApproval=False`,
     `humanReleaseDecisionRequired=True`), **`0` BTPS rows published**, and
     frozen human denominators (`4,135` five-role review slots = `0` completed,
     `200` blind evaluation slots = `0` completed) remain unfabricated and open
     alongside protected S02 SQLite authority, original range-text serializer
     recovery, live browser/device UAT, and independent E4/E5 release signoff.


## Industrial R1-12 & R1-13 Automation Infrastructure (2026-12-06): 4,135 Work-Order AI Pre-Audit & 200-Slot Blind-Evaluation Engine

1. **Scope & Non-Fabrication Invariant (`AGENTS.md` + `btps-human-qualification/SKILL.md`)**:
   - Implements the complete PostgreSQL 17 schema (`0252`), deterministic 5-role
     AI risk pre-audit engine, 200-slot stratified blind-evaluation statistical &
     blinding engine (`E01`–`E10` weights, independent hard redline veto, exact
     dual-rater Cohen's $\kappa$, fixed-$k$ multi-rater Fleiss' $\kappa$, Wilson 95%
     confidence intervals), FastAPI endpoints, and batch automation CLI
     `scripts/run_btps_qualification_automation.py`.
   - Enforces non-fabrication at database `CHECK`/trigger, Python engine, Pydantic
     contract, FastAPI route, and CLI levels: AI pre-checks are strictly advisory
     (`ai_advisory_only=True`, `counts_as_human_approval=False`) and can never
     transition a slot to `COMPLETED_*` without a genuine `event_seq`-sequenced
     human review row; `human_approved_slots=0/4,135`, `blind_rated_slots=0/200`,
     `published_btps_rows=0`, `release_gate=BLOCK`, and
     `certification=NOT_CERTIFIED` remain strictly intact.

2. **Slices 1–4 (`btps-r1-qualification-s1-s4-01a23b3f`, Post-Adversarial-Audit Hardened)**:
   - **Slice 1 (`QUAL-S1-PG17-SCHEMA-0252`)**: Adds
     `backend/migrations/0252_btps_r1_human_qualification_and_blind_eval.sql`
     (with `0249` `erase_user_data` redaction across all 5 tables, partial unique
     active-evaluator index allowing dual co-rater erasure, pre-lock rating block,
     post-lock protocol immutability, post-seal slot immutability, and score-verdict
     coherence `CHECK`), guarded
     `backend/migrations/rollback/0252_btps_r1_human_qualification_and_blind_eval.down.sql`,
     and `backend/tests/test_btps_qualification_schema.py` (`6/6` native PG17.5
     cases, `0` `erasure_coverage_gaps()`, DP `receipt_id=2ada5bd3cff98532b4956aaf`).
   - **Slice 2 (`QUAL-S2-ENGINE-AND-CONTRACTS`)**: Adds
     `backend/ai_formation/qualification_engine.py` (including effective per-slot
     `>= 95%` pass-rate enforcement, score-verdict-boolean coherence check, and
     canonical `evaluator_identity` axis pairing for dual-rater Cohen's $\kappa$),
     extends `backend/ai_formation/contracts.py`, and verifies `16/16` mathematical
     & contract tests in `backend/tests/test_qualification_engine.py` (DP
     `receipt_id=1d6093a01726f024eba7e3a5`).
   - **Slice 3 (`QUAL-S3-FASTAPI-ROUTES-AND-NATIVE-PG17`)**: Wires 9 authenticated,
     cursor-locked qualification & blind-evaluation routes into
     `backend/routers/ai_formation.py` (blocking superseded review replay,
     pre-lock ratings/views, protocol-creator conflicts, and live `/report`
     peer-rating unblinding) and verifies `11/11` real Uvicorn HTTP + private
     PG17.5 + column-minimal `NOBYPASSRLS` tests in
     `backend/tests/native_scenario/test_qualification_and_blind_eval_api.py`
     (DP `receipt_id=095eeca2bb5ef2e90ddb6436`).
   - **Slice 4 (`QUAL-S4-4135-AND-200-AUTOMATION-CLI-AND-DOCS`)**: Adds
     `scripts/run_btps_qualification_automation.py` (refusing post-lock protocol
     overwrite) and `scripts/tests/test_btps_qualification_automation.py` (`7/7`
     cases), executing automated 5-role AI risk pre-checks across all
     `4,135 / 4,135` BTPS slots (`827` latest assets × `5` roles; `1,500` case
     subset; `107` `MISSING_PUBLICATION_ALLOWED_FLAG` historical omissions flagged
     deterministically) and materializing all `200` stratified holdout
     blind-evaluation slots (`50/50/30/30/20/20`) into PostgreSQL 17 with `0`
     fabricated human signoffs.

3. **Re-audit remediation round 2 (`btps-r1-qualification-remediation-r2-01a23b3f`)**:
   An independent read-only re-audit confirmed the five round-1 fixes except one
   residual bypass, and reported four findings, all remediated here:
   - **P1-A (dual control)**: a single release authority could adjudicate a
     unanimous non-PASS slot (or a BORDERLINE-vs-FAIL disagreement) to PASS and
     satisfy the `>= 95%` slot pass gate. Now rejected in three layers:
     `btps_r1_blind_adjudication_insert_guard` requires genuine disagreement
     (`count(DISTINCT categorical_verdict) >= 2`) and at least one independent PASS
     rating for a PASS final verdict; `adjudicate_blind_slot` returns `409` for the
     same cases; `evaluate_blind_protocol_gate` ignores adjudications on unanimous
     slots and records `INVALID_ADJUDICATIONS` as a blocker.
   - **P2-A (stale ledger)**: a superseding same-role review now reopens any bound
     `COMPLETED_*` work order (`REVOKED_REOPENED`, `human_review_id = NULL`) via the
     `btps_r1_wo_supersede_on_review` AFTER INSERT trigger. Deployment note: this
     trigger is `SECURITY INVOKER`; the runtime role that inserts reviews must hold
     `SELECT` and `UPDATE (assignment_status, human_review_id, updated_at)` on
     `sunday_school_ai_formation_review_work_orders`, otherwise review insertion
     fails closed with `42501` rather than leaving a stale approval.
   - **P2-B (CLI)**: `run_btps_qualification_automation.py` refuses to rewrite the
     candidate commit/model of a DRAFT protocol that already has a sealed slot, and
     verifies all post-image invariants before `COMMIT`, so a violation rolls back.
     The CLI remains a pre-audit materializer: once genuine human approvals or
     sealed slots exist, its zero-approval/zero-authored invariants make reruns
     fail closed by design.
   - **P3-A (seal payload)**: `chk_btps_blind_slot_seal` requires non-empty
     blinded prompt/response on sealed slots and forbids them on unauthored slots.
   - **P3-R2 (bind/review race, found by the round-2 re-audit)**:
     `bind_review_work_order` now takes `FOR SHARE NOWAIT` on the content row before
     resolving `_latest_reviews`, which conflicts with `review_content`'s
     `FOR UPDATE NOWAIT` and the `0251` counter update, so a bind racing an
     in-flight superseding review fails closed with `409` instead of completing
     against a superseded review.

   Boundaries unchanged: `human_approved_slots = 0 / 4,135`,
   `human_rated_slots = 0 / 200`, `published_btps_rows = 0`, `release_gate = BLOCK`,
   `certification = NOT_CERTIFIED`; AI pre-checks stay advisory only. Genuine
   five-role human review, independent blind rating/adjudication, committee lock,
   and independent E4/E5 release signoff remain human-only and NOT_RUN.
