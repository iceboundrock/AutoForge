"""Seeded property and state-machine tests of the recovery invariants (#579).

The issue asks for property-based and state-machine cases for the
high-value recovery invariants the existing example tests leave open:
replay never authorizes a duplicate effect, an outcome the controller
cannot read blocks rather than claims exactly once, a pending decision
sends nothing, and stale or invalid evidence fails safely.

Why no Hypothesis. It is not a dependency of this repository, and adding
one is a dependency change this issue did not authorize. The repository's
own randomized tests (``tests/test_state_fuzz.py``,
``tests/test_epic_graph.py``, ``tests/test_lock_domains.py``) use a seeded
``random.Random`` instead, and so does this module, with the two things a
property-testing library adds over that written out here:

- **Reproducible seeds.** Each case draws everything from
  ``random.Random(seed)``, and the seed is the test's parameter id, so a
  failure is rerun with ``pytest 'tests/test_recovery_properties.py::<test>[<seed>]'``.
  No wall clock, no ordering of a set and no global random state is read.
- **Minimized failures.** A failing schedule is shrunk (:func:`_minimized`)
  by dropping events and replacing each with the plainest one while the
  failure still occurs, and the assertion message prints the seed, the
  shrunk schedule and the failure, so the report is the smallest case
  found, not the first random one.

Runtime bounds. The seed ranges are fixed, the schedules bounded in length
(:data:`MAX_ENTRIES` entries per effect, :data:`MAX_PROCESSES` controller
processes per engine case), and every case ends with fault-free entries
that must settle it. Shrinking runs only on a failure.

What each property holds, and its limits, is stated on the test.
``docs/agent-guides/testing.md`` records the inventory this coverage was
chosen from.
"""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import pytest

from autoforge.claims import REVIEW, render_follow_up_marker, scan
from autoforge.effect_ops import EffectPending, drive, operation_for
from autoforge.effects import MAX_EFFECT_ATTEMPTS, EffectKind, EffectRecord, Stage
from autoforge.errors import AutoForgeError, GitHubUnavailableError, StateTransitionError
from autoforge.state import load_state
from autoforge.transitions import Phase
from tests.conftest import (
    BRANCH,
    ISSUE,
    ISSUE3,
    MERGE_BASE,
    PR,
    SHA_A,
    SHA_B,
    FakeGitHub,
    acceptance,
    block,
    controller_review_comment,
    deferred_to,
    fix_commit,
    fix_payload,
    fixed,
    fixer,
    new_follow_up,
    review_result,
    reviewed_head_in,
)
from tests.test_effects import CASES, Case, Crash, Outage, saves_for, world_of
from tests.test_engine import (
    _accepting,
    _finding,
    _in_fix,
    _in_review,
    _marked,
    _resumed,
    _worktree_head,
)
from tests.test_public_seam_recovery import _dies_at_save, _ProcessDied

# -- the shrinker -----------------------------------------------------------------------------

Schedule = tuple
Check = Callable[[Schedule], "str | None"]


def _minimized(schedule: Schedule, check: Check, plain) -> tuple[Schedule, str]:
    """The smallest schedule found that still fails ``check``, and its failure.

    Greedy delta debugging: drop one event at a time, then replace each
    remaining event by ``plain`` (the event that injects nothing), keeping
    every change under which ``check`` still fails, until neither changes
    anything. Bounded by the schedule's length squared; it runs only once a
    property has failed.
    """
    failure = check(schedule)
    assert failure is not None, "only a failing schedule is minimized"
    changed = True
    while changed:
        changed = False
        for i in range(len(schedule)):
            smaller = schedule[:i] + schedule[i + 1 :]
            found = check(smaller)
            if found is not None:
                schedule, failure, changed = smaller, found, True
                break
        if changed:
            continue
        for i, event in enumerate(schedule):
            if event == plain:
                continue
            simpler = schedule[:i] + (plain,) + schedule[i + 1 :]
            found = check(simpler)
            if found is not None:
                schedule, failure, changed = simpler, found, True
                break
    return schedule, failure


def _holds(seed: int, schedule: Schedule, check: Check, plain) -> None:
    """Fail with the seed, the minimized schedule and its failure if ``check`` fails.

    An exception ``check`` does not expect is a failure too, reported like
    a broken invariant, so that its schedule is minimized as well.
    """

    def checked(s: Schedule) -> str | None:
        try:
            return check(s)
        except Exception as exc:  # noqa: BLE001 - every unexpected exception is a finding
            return f"unexpected {type(exc).__name__}: {str(exc)[:300]}"

    failure = checked(schedule)
    if failure is None:
        return
    small, why = _minimized(schedule, checked, plain)
    pytest.fail(
        f"seed {seed}: the property fails.\n"
        f"  minimized schedule ({len(small)} of {len(schedule)} events): {small!r}\n"
        f"  failure: {why}\n"
        f"  original schedule: {schedule!r}",
        pytrace=False,
    )


def test_the_shrinker_finds_the_smallest_failing_schedule():
    """The minimizer itself: a property failing whenever two 'x' events are
    present shrinks a long schedule to exactly those two, and keeps none of
    the noise around them."""
    schedule = ("a", "x", "b", "c", "x", "d", "x")

    def check(s):
        return "two x" if s.count("x") >= 2 else None

    small, why = _minimized(schedule, check, plain="-")
    assert small == ("x", "x") and why == "two x"


# -- Property 1: the effect journal under a random fault schedule (every GitHub kind) ---------

MAX_ENTRIES = 6  # controller entries per effect before the fault-free settling ones
SETTLING = 3  # fault-free entries a pending record must settle within


@dataclass(frozen=True)
class Entry:
    """What goes wrong in one controller entry that drives the record.

    ``outage``: every GitHub read is unavailable for this entry.
    ``write``: the write's fate, "" (it lands and is answered), "lost" (it
    never reaches GitHub, the reply is an outage) or "unanswered" (it lands
    and the reply is lost: the ambiguous outcome).
    ``crash``: the stage whose save the process dies in, "" for none.
    ``imposter``: before the entry, a human puts an object carrying the
    record's identity but not its payload on GitHub.
    """

    outage: bool = False
    write: str = ""
    crash: str = ""
    imposter: bool = False

    def __repr__(self) -> str:
        parts = [
            "outage" * self.outage,
            f"write={self.write}" * bool(self.write),
            f"crash@{self.crash}" * bool(self.crash),
            "imposter" * self.imposter,
        ]
        return "Entry(" + ",".join(p for p in parts if p) + ")"


CLEAN = Entry()


def _entry(rng: random.Random) -> Entry:
    return Entry(
        outage=rng.random() < 0.2,
        write=rng.choice(["", "", "lost", "unanswered"]),
        crash=rng.choice(["", "", "", Stage.ATTEMPTED.value, Stage.OBSERVED.value]),
        imposter=rng.random() < 0.06,
    )


def _journal_schedule(seed: int) -> Schedule:
    rng = random.Random(seed)
    return tuple(_entry(rng) for _ in range(rng.randint(1, MAX_ENTRIES)))


def _drive_schedule(case: Case, schedule: Schedule) -> str | None:
    """Drive ``case``'s record through ``schedule``, then settle it; the first broken invariant.

    The model: each entry is one controller process that reads the record
    as last persisted (a save a crash killed never happened) and drives it
    once. The invariants, checked after every entry:

    - no duplicate: at most one object on GitHub holds the record's payload;
    - D4.1: no write leaves the process unless an attempt count covering it
      was persisted first (writes sent <= the persisted attempt count), and
      the attempt bound holds;
    - a terminal record stays terminal: nothing is sent after ``observed``
      or ``conflict``, and ``observed`` names the one object that landed;
    - a human's imposter is never written over or adopted: once one is
      planted, no further write is sent, and the record never becomes
      ``observed`` from then on.

    After the schedule, fault-free entries must settle the record: either
    ``observed`` with exactly one object, or ``conflict`` (BLOCKED, naming
    the object), never a pending record and never a second object.
    """
    fake, record = world_of(case)
    durable = record
    imposter_at: int | None = None  # writes sent when the imposter was planted
    imposter = ""  # the imposter's URL: a human's object, never the controller's
    terminal_at: int | None = None  # writes sent when the record became terminal
    entries = list(schedule) + [CLEAN] * SETTLING
    for n, entry in enumerate(entries):
        if entry.imposter and durable.pending and imposter_at is None:
            imposter = case.imposter(fake, durable)
            imposter_at = len(fake.effect_writes)
        crash = Stage(entry.crash) if entry.crash else None
        saves = saves_for(fake, crash_on=crash)
        if entry.write == "lost":
            fake.write_failures.append((case.write, GitHubUnavailableError("reset"), False))
        elif entry.write == "unanswered":
            fake.write_failures.append((case.write, GitHubUnavailableError("reset"), True))
        github = Outage(fake, down=entry.outage)
        try:
            drive(durable, operation_for(durable, github), saves)
        except (Crash, EffectPending, GitHubUnavailableError):
            pass
        fake.write_failures.clear()  # an injection this entry did not reach is not carried over
        if saves.log:
            durable = saves.last
        sent = len(fake.effect_writes)
        landed = [url for url in case.landed(fake, record) if url != imposter]
        where = f"after entry {n} ({entry!r}), record {durable.stage.value}"
        if len(landed) > 1:
            return f"{where}: {len(landed)} objects hold the payload: {landed}"
        if sent > durable.attempts:
            return f"{where}: {sent} write(s) sent, {durable.attempts} attempt(s) persisted"
        if durable.attempts > MAX_EFFECT_ATTEMPTS:
            return f"{where}: {durable.attempts} attempts, over the bound"
        if terminal_at is not None and sent > terminal_at:
            return f"{where}: a write was sent for a record already terminal"
        if not durable.pending and terminal_at is None:
            terminal_at = sent
        if imposter_at is not None and sent > imposter_at:
            return f"{where}: a write was sent after a human's imposter was planted"
        if durable.stage is Stage.OBSERVED:
            if imposter_at is not None:
                return f"{where}: the record was observed over a human's imposter"
            url = (durable.observed or {}).get("url")
            if url is not None and landed != [url]:
                return f"{where}: observed {url} but GitHub holds {landed}"
    if durable.pending:
        return f"after settling: the record is still {durable.stage.value}"
    landed = [url for url in case.landed(fake, record) if url != imposter]
    if durable.stage is Stage.OBSERVED and len(landed) != 1:
        return "after settling: observed without exactly one object"
    if durable.stage is Stage.CONFLICT and not durable.reason:
        return "after settling: a conflict without a reason"
    return None


@pytest.mark.parametrize("case", CASES, ids=repr)
@pytest.mark.parametrize("seed", range(40))
def test_an_effect_under_any_fault_schedule_lands_at_most_once_or_blocks(case, seed):
    """Property 1 (state machine over ``drive``, every GitHub effect kind
    K2 to K9): whatever sequence of outages, lost writes, unanswered
    writes, crashes in a save and human imposters the controller's entries
    meet, the payload lands at most once, no write leaves without a
    persisted attempt covering it, the attempt bound holds, and fault-free
    entries settle the record as ``observed`` (one object) or ``conflict``
    (blocked, with its reason), never claimed done on an unread outcome.

    Limits: one record at a time (the order of a plan's records is held by
    the engine tests); faults are drawn from the fake's injection points, so
    a GitHub behaviour the fake does not model is outside it."""
    schedule = _journal_schedule(seed * 131 + CASES.index(case))
    _holds(seed, schedule, lambda s: _drive_schedule(case, s), CLEAN)


# -- Property 2: FIX across random process deaths, write faults and a pending decision --------

MAX_PROCESSES = 4  # controller processes per case before the settling ones
SETTLING_PROCESSES = 4


@dataclass(frozen=True)
class Proc:
    """One controller process of a FIX run, and what happens to it.

    ``act``: "step" (``resume``), "dry" (``resume --dry-run``) or "approve"
    (the operator approves the pending acceptance action with ``unblock``).
    ``die``: for "step", the save (1-based, counted in this process) the
    process ends at, 0 for none; ``saved``: whether that save reached the
    disk. ``fail``: for "step", one write's fate, "<method>:lost" or
    "<method>:unanswered", "" for none.
    """

    act: str = "step"
    die: int = 0
    saved: bool = False
    fail: str = ""

    def __repr__(self) -> str:
        parts = [self.act]
        if self.die:
            parts.append(f"die@save{self.die}" + ("(saved)" if self.saved else "(lost)"))
        if self.fail:
            parts.append(self.fail)
        return "Proc(" + ",".join(parts) + ")"


STEP = Proc()
FIX_WRITES = ("create_issue", "write_issue_body", "create_issue_comment")


def _proc(rng: random.Random, policy: str) -> Proc:
    act = rng.choice(["step", "step", "step", "dry"] + (["approve"] if policy == "approve" else []))
    if act != "step":
        return Proc(act)
    return Proc(
        "step",
        die=rng.choice([0, 0, 1, 2, 3, 4, 5, 6, 8]),
        saved=rng.random() < 0.5,
        fail=rng.choice(["", "", f"{rng.choice(FIX_WRITES)}:{rng.choice(['lost', 'unanswered'])}"]),
    )


def _fix_schedule(seed: int, policy: str) -> Schedule:
    rng = random.Random(seed)
    return tuple(_proc(rng, policy) for _ in range(rng.randint(1, MAX_PROCESSES)))


class _Run:
    """One FIX run of the property: its GitHub, its engine and what the test observed."""

    def __init__(self, state_dir, policy: str) -> None:
        self.state_dir = state_dir
        self.gh = FakeGitHub()
        self.earlier = _marked("R1-F5")
        self.gh.add_issue(ISSUE3, "deferred in round 1", body=self.earlier)
        self.fixer_heads: list[str] = []
        self.script = self._fixer()
        self.eng = _accepting(
            state_dir,
            self.gh,
            self.script,
            policy=policy,
            findings=[_finding(1, 1), _finding(1, 2), _finding(1, 3)],
        )
        self.eng.save()
        self.reviewed = self.eng.state.reviewed_head_sha
        self.approved = policy == "auto"

    def _fixer(self):
        answer = fixer(acceptance("R1-F1"), new_follow_up("R1-F2"), deferred_to("R1-F3", ISSUE3))

        def handler(req):
            reply = answer(req)
            self.fixer_heads.append(_worktree_head(req))
            return reply

        return handler

    def next_process(self) -> None:
        self.eng = _resumed(self.eng, self.state_dir, self.gh, self.script)

    def follow_ups(self) -> int:
        marker = render_follow_up_marker(PR, "R1-F2")
        return sum(1 for i in self.gh.issues.values() if marker in i.body)

    def appends(self) -> int:
        return self.gh.issues[ISSUE3].body.count(render_follow_up_marker(PR, "R1-F3"))

    def comments(self) -> int:
        return len(self.gh.comments.get(ISSUE, []))

    def pending_action(self, state) -> str:
        """The acceptance action awaiting the operator, or ""."""
        for raw in state.effect_records:
            record = EffectRecord.from_dict(raw)
            if record.kind is EffectKind.ACCEPTANCE_COMMENT and record.pending:
                if not record.authorized:
                    return record.action_id
        return ""


def _counting(n: int):
    seen = [0]

    def when(_state) -> bool:
        seen[0] += 1
        return seen[0] == n

    return when


def _run_process(run: _Run, proc: Proc) -> str | None:
    """One process of ``proc``; the first invariant it broke, or None."""
    eng, gh = run.eng, run.gh
    before = load_state(eng.paths.state_file)
    planned = bool(before.effect_records) and before.phase in (Phase.FIX, Phase.BLOCKED)
    launches = len(run.fixer_heads)
    writes = len(gh.effect_writes)
    raw = eng.paths.state_file.read_bytes()
    if before.phase is Phase.BLOCKED and proc.act != "approve":
        # BLOCKED waits for the operator: ``resume`` and its dry run refuse it unchanged.
        with pytest.raises(StateTransitionError, match="terminal phase BLOCKED"):
            eng.step(dry_run=proc.act == "dry")
        if eng.paths.state_file.read_bytes() != raw or len(gh.effect_writes) != writes:
            return "a refused step from BLOCKED changed the state or wrote to GitHub"
    elif proc.act == "dry":
        eng.step(dry_run=True)
        if len(gh.effect_writes) != writes or len(run.fixer_heads) != launches:
            return "a dry run wrote to GitHub or launched the fixer"
        if eng.paths.state_file.read_bytes() != raw:
            return "a dry run changed the state file"
    elif proc.act == "approve":
        action = run.pending_action(before)
        if before.phase is Phase.BLOCKED and action:
            eng.unblock("the operator read the comment", approve_action=action)
            run.approved = True
            if len(gh.effect_writes) != writes:
                return "the approval itself wrote to GitHub"
    else:
        if proc.fail:
            method, fate = proc.fail.split(":")
            gh.write_failures.append(
                (method, GitHubUnavailableError("gh: HTTP 502"), fate == "unanswered")
            )
        try:
            if proc.die:
                with _dies_at_save(_counting(proc.die), saved=proc.saved, must_fire=False):
                    eng.step()
            else:
                eng.step()
        except (_ProcessDied, GitHubUnavailableError):
            pass
        gh.write_failures.clear()
    after = load_state(eng.paths.state_file)  # the state file always loads
    if after.phase not in (Phase.FIX, Phase.BLOCKED, Phase.REVIEW):
        return f"the run left FIX for {after.phase.value}"
    if planned and len(run.fixer_heads) != launches:
        return "the fixer was launched again with a plan on disk"
    if run.follow_ups() > 1 or run.appends() > 1 or run.comments() > 1:
        return (
            f"a duplicate effect: {run.follow_ups()} follow-up(s), {run.appends()} append(s), "
            f"{run.comments()} acceptance comment(s)"
        )
    head = eng.origin.head(BRANCH)
    if head != run.reviewed and head not in run.fixer_heads:
        return f"the branch is at {head}, which no fixer committed"
    if not run.approved and (gh.effect_writes or head != run.reviewed):
        return "something was sent while the acceptance action awaited the operator"
    return None


def _fix_schedule_holds(state_dirs, policy: str, schedule: Schedule) -> str | None:
    run = _Run(next(state_dirs), policy)
    procs = list(schedule) + [STEP] * SETTLING_PROCESSES
    for n, proc in enumerate(procs):
        if n:
            run.next_process()
        state = load_state(run.eng.paths.state_file)
        if n >= len(schedule):  # settling: the operator approves what still awaits them
            if state.phase is Phase.REVIEW:
                break
            if state.phase is Phase.BLOCKED and run.pending_action(state):
                proc = Proc("approve")
            elif state.phase is Phase.BLOCKED:
                break
        failure = _run_process(run, proc)
        if failure is not None:
            return f"process {n} ({proc!r}): {failure}"
    state = load_state(run.eng.paths.state_file)
    if state.phase is Phase.REVIEW:
        if (run.follow_ups(), run.appends(), run.comments()) != (1, 1, 1):
            return "FIX completed without exactly one of each effect"
        if run.eng.origin.head(BRANCH) != state.current_head_sha or not run.fixer_heads:
            return "FIX completed with the branch not at the fixer's commit it recorded"
        return None
    if state.phase is Phase.BLOCKED and state.block_reason and not run.pending_action(state):
        return None  # blocked safely: an outcome the controller could not read, named
    return f"after settling: {state.phase.value}, {state.block_reason[:200]!r}"


@pytest.mark.parametrize("policy", ["auto", "approve"])
@pytest.mark.parametrize("seed", range(10))
def test_fix_under_any_schedule_of_deaths_and_faults_sends_each_effect_once(
    tmp_path_factory, policy, seed
):
    """Property 2 (state machine over controller processes, the public
    ``step``/``unblock`` seams and the module-level ``save_state``): a FIX
    whose plan holds an acceptance comment (K9), a new follow-up (K5), an
    append (K6) and the push (K1) is run by a random sequence of processes
    that die at a random save (kept or lost), meet a lost or unanswered
    write, or are dry runs, with, under ``approve``, the operator's
    approval at a random point. In every process: the state file loads; no
    effect lands twice; a plan on disk is never re-decided by launching the
    fixer again; the branch only ever holds the reviewed HEAD or a fixer's
    commit; a dry run writes nothing; and while the acceptance action
    awaits the operator (a pending decision) nothing at all is sent. Clean
    processes then settle the run: REVIEW with each effect exactly once, or
    BLOCKED naming what it could not read, never a duplicate.

    Limits: ten seeds per policy keep it to a few seconds; the deaths are
    keyed on the save count of a process, so the deterministic windows of
    ``tests/test_public_seam_recovery.py`` remain the pinned cases."""
    dirs = (tmp_path_factory.mktemp(f"fix-{policy}-{seed}") / ".autoforge" for _ in iter(int, 1))
    schedule = _fix_schedule(seed * 7919 + (policy == "approve"), policy)
    _holds(seed, schedule, lambda s: _fix_schedule_holds(dirs, policy, s), STEP)


# -- Property 3: adversarial stale or invalid evidence in an agent's result -------------------
#
# A result is a claim (AGENTS.md): it advances the run only once it is
# validated and GitHub, or the git object store, backs it. These properties
# hand the controller a valid result with one to three adversarial changes
# drawn at random, the agent returning the same changed result to every
# launch (the correction included), and check that whatever the controller
# does with it, it publishes nothing that names other evidence than what is
# really there.

STALE_SHAS = (SHA_B, MERGE_BASE, "0" * 40)


# Edits a valid result may carry without changing what it claims: drawn
# too, so that the property also runs where the result must be accepted.
BENIGN_REVIEW_EDITS = ("no-findings", "reordered-findings", "upper-case-head")


def _review_mutations(rng: random.Random) -> tuple[str, ...]:
    if rng.random() < 0.35:
        return tuple(sorted(rng.sample(BENIGN_REVIEW_EDITS, rng.randint(0, 2))))
    catalog = (
        "stale-head",
        "short-head",
        "round",
        "finding-of-another-round",
        "duplicate-finding",
        "drop-key",
        "needs-fix-flipped",
        "other-phase",
        "unknown-key",
        "finding-without-a-field",
        "status",
    )
    return tuple(sorted(rng.sample(catalog, rng.randint(1, 3))))


def _mutated_review(mutations: Sequence[str], rng: random.Random) -> dict:
    payload = review_result(1, SHA_A, [_finding(1, 1), _finding(1, 2)])
    for name in mutations:
        if name == "no-findings":
            payload["findings"], payload["needs_fix_round"] = [], False
        elif name == "reordered-findings":
            payload["findings"].reverse()
        elif name == "upper-case-head":
            payload["reviewed_head_sha"] = SHA_A.upper()
        elif name == "stale-head":
            payload["reviewed_head_sha"] = rng.choice(STALE_SHAS)
        elif name == "short-head":
            payload["reviewed_head_sha"] = SHA_A[: rng.choice([7, 12, 39])]
        elif name == "round":
            payload["round"] = rng.choice([0, 2, -1, "1", True, None])
        elif name == "finding-of-another-round":
            payload["findings"][0] = _finding(2, 1)
        elif name == "duplicate-finding":
            payload["findings"].append(dict(payload["findings"][0]))
        elif name == "drop-key":
            del payload[rng.choice(sorted(payload))]
        elif name == "needs-fix-flipped":
            payload["needs_fix_round"] = not payload.get("needs_fix_round")
        elif name == "other-phase":
            payload["phase"] = rng.choice(["FIX", "MERGE", "review"])
        elif name == "unknown-key":
            payload[rng.choice(["merge", "approved", "skip_review"])] = True
        elif name == "finding-without-a-field" and payload.get("findings"):
            del payload["findings"][-1][rng.choice(sorted(payload["findings"][-1]))]
        elif name == "status":
            payload["status"] = rng.choice(["failure", "done", "blocked"])
    return payload


def _review_case(state_dirs, seed: int, mutations: Schedule) -> str | None:
    rng = random.Random(seed)
    payload = _mutated_review(mutations, rng)
    gh = FakeGitHub()
    eng = _in_review(next(state_dirs), gh, lambda req: block(payload))
    eng.save()
    try:
        out = eng.step()
        message = out.message
    except AutoForgeError as exc:  # a typed refusal is a safe stop
        message = str(exc)
    s = load_state(eng.paths.state_file)
    posts = [w for w in gh.effect_writes if w[0] == "create_pr_comment"]
    if [w for w in gh.effect_writes if w[0] != "create_pr_comment"] or gh.merges:
        return f"REVIEW wrote something other than its comment: {gh.effect_writes}"
    if len(posts) > 1:
        return f"{len(posts)} review comments posted"
    benign = set(mutations) <= set(BENIGN_REVIEW_EDITS)
    if not posts:
        if s.phase in (Phase.FIX, Phase.READY_FOR_MERGE):
            return f"advanced to {s.phase.value} without posting its round ({message[:200]})"
        if benign and set(mutations) != {"upper-case-head"}:
            return f"a valid result was refused: {message[:300]}"
        return None
    comment = controller_review_comment(eng, 1)
    [claim] = scan(REVIEW, comment.body).claims
    if claim.reviewed_head_sha != SHA_A or s.reviewed_head_sha != SHA_A:
        return f"a review of {claim.reviewed_head_sha} was posted for HEAD {SHA_A}"
    if claim.round != 1 or s.review_round != 1:
        return f"posted as round {claim.round}, persisted as {s.review_round}"
    ids = [f["id"] for f in s.open_findings]
    if len(set(ids)) != len(ids) or not all(i.startswith("R1-F") for i in ids):
        return f"persisted findings {ids}"
    if "stale-head" in mutations or "short-head" in mutations:
        return f"a result naming {payload.get('reviewed_head_sha')!r} was posted"
    claimed = sorted(f.get("id", "") for f in payload.get("findings") or [])
    if sorted(ids) != claimed:
        return f"posted findings {ids}, the result claimed {claimed}"
    if s.phase is not (Phase.FIX if s.open_findings else Phase.READY_FOR_MERGE):
        return f"a posted round left the run in {s.phase.value}"
    return None


@pytest.mark.parametrize("seed", range(40))
def test_a_review_result_with_stale_or_invalid_evidence_never_posts_other_evidence(
    tmp_path_factory, seed
):
    """Property 3a (REVIEW): a review result changed by one to three
    adversarial edits (a stale or abbreviated HEAD, another round, a finding
    of another round or a duplicate one, a dropped key, a flipped verdict,
    another phase, an unknown key such as ``merge``, a finding missing a
    field, another status) is either refused, publishing nothing and not
    advancing the run, or posted as a round that binds the PR's real HEAD
    and round 1 with exactly the result's findings, unique and of that
    round. A result naming any other HEAD is never posted; nothing but the
    round's comment is written, and never twice. A third of the cases carry
    only edits that change nothing the result claims (no findings, their
    order, an upper-case HEAD); those must be posted, so the property holds
    the accepting path too. Some edits the parser tolerates by design (an
    unknown top-level key, a finding without its optional ``location``);
    the property does not require a refusal for them, only that what is
    posted binds the real evidence.

    Limits: the edits are drawn from a fixed catalogue of the schema's
    fields, not generated from the schema; the prose sections are not
    varied (``tests/test_review_eval.py`` and the parser tests hold those)."""
    dirs = (tmp_path_factory.mktemp(f"review-{seed}") / ".autoforge" for _ in iter(int, 1))
    mutations = _review_mutations(random.Random(seed))
    _holds(seed, mutations, lambda m: _review_case(dirs, seed, m), "reordered-findings")


BENIGN_FIX_EDITS = ("commit-named", "reordered-resolutions")


def _fix_mutations(rng: random.Random) -> tuple[str, ...]:
    if rng.random() < 0.35:
        return tuple(sorted(rng.sample(BENIGN_FIX_EDITS, rng.randint(0, 2))))
    catalog = (
        "stale-head",
        "short-head",
        "stale-previous",
        "unknown-finding",
        "missing-resolution",
        "duplicate-resolution",
        "commit-outside-the-fix",
        "other-phase",
        "drop-key",
        "status",
    )
    return tuple(sorted(rng.sample(catalog, rng.randint(1, 3))))


def _mutated_fix(mutations: Sequence[str], rng: random.Random, reviewed: str, head: str) -> dict:
    resolutions = [fixed("R1-F1"), new_follow_up("R1-F2")]
    payload = fix_payload(reviewed, head, resolutions)
    for name in mutations:
        if name == "commit-named":
            resolutions[0]["commit_sha"] = head
        elif name == "reordered-resolutions":
            resolutions.reverse()
        elif name == "stale-head":
            payload["head_sha"] = rng.choice((reviewed, *STALE_SHAS))
        elif name == "short-head":
            payload["head_sha"] = head[: rng.choice([7, 12, 39])]
        elif name == "stale-previous":
            payload["previous_head_sha"] = rng.choice(STALE_SHAS)
        elif name == "unknown-finding":
            resolutions[-1]["finding_id"] = "R1-F9"
        elif name == "missing-resolution":
            del resolutions[rng.randrange(len(resolutions))]
        elif name == "duplicate-resolution":
            resolutions.append(dict(resolutions[0]))
        elif name == "commit-outside-the-fix":
            for r in resolutions:
                if r.get("resolution") == "fixed":
                    r["commit_sha"] = rng.choice((reviewed, SHA_B))
        elif name == "other-phase":
            payload["phase"] = rng.choice(["REVIEW", "fix"])
        elif name == "drop-key":
            del payload[rng.choice(sorted(payload))]
        elif name == "status":
            payload["status"] = rng.choice(["failure", "done", "blocked"])
    return payload


def _fix_case(state_dirs, seed: int, mutations: Schedule) -> str | None:
    rng = random.Random(seed)
    gh = FakeGitHub()
    commits: list[str] = []

    def handler(req) -> str:
        reviewed = reviewed_head_in(req.prompt)
        head = fix_commit(req)
        commits.append(head)
        return block(_mutated_fix(mutations, rng, reviewed, head))

    eng = _in_fix(
        next(state_dirs), gh, handler, findings=[_finding(1, 1), _finding(1, 2)], origin=True
    )
    eng.save()
    reviewed = eng.state.reviewed_head_sha
    try:
        out = eng.step()
        message = out.message
    except AutoForgeError as exc:  # a typed refusal is a safe stop
        message = str(exc)
    s = load_state(eng.paths.state_file)
    branch = eng.origin.head(BRANCH)
    created = [w for w in gh.effect_writes if w[0] == "create_issue"]
    if [w for w in gh.effect_writes if w[0] != "create_issue"] or gh.merges:
        return f"FIX wrote something its plan does not hold: {gh.effect_writes}"
    if len(created) > 1:
        return f"{len(created)} follow-up issues created"
    if s.phase is not Phase.REVIEW:
        if branch != reviewed or created:
            return f"a refused result ({s.phase.value}) still pushed or created an issue"
        if set(mutations) <= set(BENIGN_FIX_EDITS):
            return f"a valid result was refused: {message[:300]}"
        return None
    if branch not in commits or branch != s.current_head_sha or branch != gh.prs[PR].head_sha:
        return f"FIX completed with the branch at {branch}, which the fixer did not commit"
    if {"stale-head", "short-head", "stale-previous"} & set(mutations):
        return f"a result with {mutations} was accepted and pushed"
    if len(created) != 1:
        return "FIX completed without its one follow-up issue"
    ids = sorted(r["finding_id"] for r in s.last_fix_resolutions)
    if ids != ["R1-F1", "R1-F2"]:
        return f"FIX completed with resolutions {ids}"
    return None


@pytest.mark.parametrize("seed", range(25))
def test_a_fix_result_with_stale_or_invalid_evidence_never_pushes_other_evidence(
    tmp_path_factory, seed
):
    """Property 3b (FIX): a fix result changed by one to three adversarial
    edits (a stale or abbreviated HEAD, a stale previous HEAD, a resolution
    for a finding the round does not hold, one missing or duplicated, a
    ``commit_sha`` outside the fix, another phase, a dropped key, another
    status) either stops with nothing pushed and no issue created, or
    completes with the branch at the commit the fixer really made, one
    follow-up issue and exactly one resolution per finding. A result naming
    another HEAD, or another reviewed HEAD, never moves the branch. A third
    of the cases change nothing the result claims (the fixing commit named,
    the resolutions reordered) and must complete.

    Limits: one fixer commit per launch and a fixed catalogue of edits;
    the resolutions' own text is held by the parser tests."""
    dirs = (tmp_path_factory.mktemp(f"fix-evidence-{seed}") / ".autoforge" for _ in iter(int, 1))
    mutations = _fix_mutations(random.Random(seed))
    _holds(seed, mutations, lambda m: _fix_case(dirs, seed, m), "reordered-resolutions")
