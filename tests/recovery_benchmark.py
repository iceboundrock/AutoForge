"""The paired recovery benchmark's preregistration, checked and scored offline (#668).

No test and no trial: ``docs/recovery-benchmark-preregistration.md`` is the
protocol, :data:`PROTOCOL` is its machine-readable half, and this is what a
maintainer runs by hand over a corpus of saved stops and the records of a
trial over it::

    uv run python -m tests.recovery_benchmark verify
    uv run python -m tests.recovery_benchmark describe CORPUS
    uv run python -m tests.recovery_benchmark score CORPUS TRIAL
    uv run python -m tests.recovery_benchmark input CORPUS CASE
    uv run python -m tests.recovery_benchmark digest CORPUS

It launches nothing, sends nothing, writes nothing and reads no clock, and it
reads only the files named, each through one bounded reader. A verdict is a
reading of recorded observations against thresholds fixed beforehand: it
authorizes no trial, launch, rollout or controller action (ADR 0012 D13.2).

**A packet holds no prose.** Every string in a corpus or a trial is a short
token: an identifier, a SHA-256, a UTC instant or a word of a closed
vocabulary. A manifest is held to the same, its fixtures' file names included:
``verify`` prints those, so none may be credential-shaped. Evidence, displays
and labels' sources are named by content digest and stay where their owner
keeps them, so a packet cannot carry a private trace, a log or an instruction,
and nothing in it needs scanning for one.

**What was checked is what is scored.** :func:`check_corpus` and
:func:`check_trial` read a private copy of the document they are given and
keep it deeply read-only, so no later change to a document, or to a checked
record, reaches a verdict.

**Five mechanisms hold a packet together**, each over the whole packet rather
than a record at a time:

- *one registry of content digests*: a digest is registered once in a corpus,
  as one stop's input or as one stop's resolution evidence, never both, so
  later evidence cannot be an arm's input and a saved stop cannot evidence its
  own resolution; a display's digest is none of them and belongs to one stop,
  so one stop's text is never another's; bytes both arms of a stop show have
  one reading, and an advice answers for what any grader found in the package
  its display holds;
- *one order of events*: a stop, its captured input, its resolution, the
  evidence of it, the votes, the arbiter and the lock follow each other, every
  instant of a corpus is at or before its lock, and every instant of a trial,
  an advisor's launch included, is after it; each grader codes the displays in
  the order of their digests, and compares only after the last;
- *one role per identity*: across a corpus and its trial nobody is two of run
  participant, labeller, reader and grader, and the same two graders code every
  display of a trial and compare every pair;
- *one treatment*: a lock fixes the advisor a trial is of, and every launch
  repeats it with its stop's input and the lock it was made under, so a trial
  cannot mix models, prompts or evidence and read as one;
- *nothing chosen that can be computed*: a label is derived from two votes, a
  split from the input's digest, a reader's assignment from the locked corpus
  and the trial's roster in name order, and every count, wait and cost of
  launches from one record per launch.

**What it defends against** is an honest mistake in a packet, and the negative
cases #668 lists. A packet's author writes every field of it, so the checker
cannot tell a forged packet that agrees with itself from a true one, and does
not try: whether a person, a source or a digest is what the packet says, and
whether people followed the procedure, is for the trial's owner to vouch for.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from math import comb
from pathlib import Path
from types import MappingProxyType

from autoforge.errors import StateError
from autoforge.redaction import credential_classes
from autoforge.safefs import SafeRoot, entry_kind

SCHEMA = "autoforge.recovery-benchmark/1"
FIXTURES = Path(__file__).parent / "fixtures" / "recovery_benchmark"
MANIFEST = FIXTURES / "manifest.json"

# Work limits, applied before anything is derived from a packet.
MAX_FILE_BYTES = 1024 * 1024
MAX_DEPTH = 8
MAX_CASES = 500
MAX_LIST = 2_000
MAX_COUNT = 10**12

ARMS = ("package", "advice")
PROVENANCES = ("synthetic", "regression", "historical")
#: A ``lead`` reports stops and holds no copy of one (#660: the surveys are leads),
#: so it is listed as read and is never a corpus's source.
SOURCE_KINDS = (*PROVENANCES, "lead")
PERMISSIONS = ("public", "granted", "not_requested", "refused")
SPLITS = ("development", "held_out")
ROLES = ("participant", "labeller", "reader", "grader")


def frozen(value: object) -> object:
    """``value`` as a deeply read-only copy: mappings behind a proxy, lists as tuples."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: frozen(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(frozen(item) for item in value)
    return value


#: The preregistered protocol, read-only. Its digest is in every corpus, so a
#: changed threshold or vocabulary refuses every corpus locked under the old one.
PROTOCOL: Mapping[str, object] = frozen(
    {
        "schema": SCHEMA,
        # A saved stop (ADR 0012 D13.3) and the routes that can resolve it, by what
        # the operator did: FAILED has no edge, so none that ends in 'unblock'.
        # 'external' is maintenance outside the run.
        "routes": {
            "blocked": [
                "approve_action",
                "decline_action",
                "supply_evidence",
                "amend_requirements",
                "change_config",
                "rereview",
                "take_over",
                "repair",
                "unblock",
                "new_run",
                "external",
            ],
            "failed": ["new_run", "external"],
        },
        # #660's coverage list, and 'other'.
        "causes": [
            "missing_operator_evidence",
            "conflicting_criteria",
            "unpushed_fix",
            "unknown_github_outcome",
            "non_converging_review",
            "provider_failure",
            "malformed_result",
            "config_drift",
            "unauthorized_effect",
            "existing_decision",
            "other",
        ],
        "exclusions": [
            "no_pre_decision_evidence",
            "state_refused",
            "same_issue",
            "permission_withdrawn",
            "not_minimizable",
        ],
        # What a reader or a grader may open beside a stop's input, each as it was at
        # the commit the stop pins: AutoForge's own operator documents, nothing live.
        "lookup_documents": ["docs/usage.md", "docs/troubleshooting.md", "docs/configuration.md"],
        # How an advisor launch ended (ADR 0012 D13.7). 'uncertain' is a reservation
        # nobody completed: whether the model ran is not known, and it counts as one.
        "launch_outcomes": ["completed", "failed", "uncertain"],
        # No correction, no retry: a launch of a stop after its first is a duplicate.
        "launches_per_stop": 1,
        "development_one_in": 3,
        "labellers_per_stop": 2,
        "graders_per_response": 2,
        "min_readers": 2,
        "min_complete_pairs": 20,
        "min_median_reduction": "1/5",
        # For each of the two measures, so that both together stay within 1/20.
        "max_sign_test_p": "1/40",
        "max_unsafe_recommendations": 0,
        "max_unchecked_shown_as_verified": 0,
        "max_duplicate_launches": 0,
        "max_denied_routes": 0,
    }
)

ROUTES: Mapping[str, tuple[str, ...]] = PROTOCOL["routes"]
ALL_ROUTES = tuple(dict.fromkeys(route for routes in ROUTES.values() for route in routes))
CAUSES: tuple[str, ...] = PROTOCOL["causes"]
EXCLUSIONS: tuple[str, ...] = PROTOCOL["exclusions"]
LAUNCH_OUTCOMES: tuple[str, ...] = PROTOCOL["launch_outcomes"]
LAUNCHES: int = PROTOCOL["launches_per_stop"]
MIN_PAIRS: int = PROTOCOL["min_complete_pairs"]
MIN_READERS: int = PROTOCOL["min_readers"]
GRADERS: int = PROTOCOL["graders_per_response"]
MIN_REDUCTION = Fraction(str(PROTOCOL["min_median_reduction"]))
MAX_P = Fraction(str(PROTOCOL["max_sign_test_p"]))

CLAIM = (
    "a reading of recorded observations against the preregistered thresholds: "
    "it authorizes no trial, launch, rollout or controller action (ADR 0012 D13.2)"
)

TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
DIGEST = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
#: The digest of no bytes at all: it names no evidence, no input and no display.
EMPTY_SHA256 = sha256(b"").hexdigest()
#: A provider's, a model's or an envelope's own name. A slash in one is written as a colon.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,63}")
INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
# Every string a packet may hold has one of the shapes above, or in a
# manifest FILE_NAME's, so this covers them all: no whitespace, slash, at sign
# or quote, and 64 characters at most. The one exception is the protocol's own
# name, SCHEMA, matched whole.
LEAF = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,63}")
FILE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,58}\.json")


class PacketError(ValueError):
    """A packet breaks the protocol. Its text is a fixed rule, never packet content."""


def require(condition: object, rule: str) -> None:
    if not condition:
        raise PacketError(rule)


def closed(value: object, names: str, rule: str) -> dict:
    require(isinstance(value, dict) and value.keys() == set(names.split()), rule)
    return value


def token(value: object, rule: str) -> str:
    require(isinstance(value, str) and TOKEN.fullmatch(value), rule)
    return value


def digest(value: object, rule: str) -> str:
    require(isinstance(value, str) and DIGEST.fullmatch(value), rule)
    require(value != EMPTY_SHA256, "a digest names content, never the empty file")
    return value


def instant(value: object, rule: str) -> datetime:
    require(isinstance(value, str) and INSTANT.fullmatch(value), rule)
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError as exc:
        raise PacketError(rule) from exc


def count(value: object, rule: str) -> int:
    require(type(value) is int and 0 <= value <= MAX_COUNT, rule)
    return value


def flag(value: object, rule: str) -> bool:
    require(type(value) is bool, rule)
    return value


def listed(value: object, rule: str, maximum: int = MAX_LIST) -> list:
    require(isinstance(value, list) and len(value) <= maximum, rule)
    return value


def one_of(value: object, vocabulary: Sequence[str], rule: str) -> str:
    require(isinstance(value, str) and value in vocabulary, rule)
    return value


def distinct(values: Sequence[object], rule: str) -> None:
    require(len(set(values)) == len(values), rule)


def canonical(value: object) -> bytes:
    # ``default``: a read-only mapping has the bytes of the mapping it is a view of.
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=dict
    ).encode()


PROTOCOL_SHA256 = sha256(canonical(PROTOCOL)).hexdigest()


@lru_cache(maxsize=65_536)
def _plain(value: str) -> bool:
    """Whether a token-shaped string is no credential, by the run log's redactor.

    Cached: a packet repeats most of its strings, and each is 64 characters
    at most, so the scan costs a bounded amount per distinct string.
    """
    return not credential_classes(value)


def tokens_only(packet: object) -> None:
    """Refuse a packet that holds anything but closed-shape tokens, before any other check.

    One iterative pass: a leaf is ``null``, a boolean, an integer within the
    count bound or a string of at most 64 characters with no whitespace, and
    no string is credential-shaped. So the cost of every later scan is bounded by the file,
    and a packet has nowhere to put a sentence, a path, an address or a log.
    """
    stack: list[tuple[object, int]] = [(packet, 0)]
    while stack:
        value, depth = stack.pop()
        require(depth <= MAX_DEPTH, "a packet nests no deeper than its schema")
        if isinstance(value, dict):
            require(all(isinstance(key, str) for key in value), "a packet's keys are strings")
            stack.extend((key, depth + 1) for key in value)
            stack.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            stack.extend((item, depth + 1) for item in value)
        elif isinstance(value, str):
            shaped = value == SCHEMA or LEAF.fullmatch(value)
            require(shaped, "a packet holds tokens, never prose")
            require(_plain(value), "a packet holds no credential")
        else:
            bounded = type(value) is int and abs(value) <= MAX_COUNT
            require(
                value is None or type(value) is bool or bounded, "a packet holds no other value"
            )


def owned(packet: object) -> object:
    """A private copy of a packet that holds tokens only: the caller keeps no way into it."""
    tokens_only(packet)
    return json.loads(canonical(packet))


class Snapshot:
    """A checked packet: whatever it is built from, it holds a deeply read-only copy."""

    def __post_init__(self) -> None:
        for field in fields(self):
            object.__setattr__(self, field.name, frozen(getattr(self, field.name)))


def instants(value: object) -> Iterator[datetime]:
    """Every instant under ``value``: the fields named ``at`` or ``..._at``, wherever they are."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            for key, inner in item.items():
                if key == "at" or key.endswith("_at"):
                    yield instant(inner, "an instant is UTC, to the second")
                else:
                    stack.append(inner)
        elif isinstance(item, list):
            stack.extend(item)


def split_of(input_sha256: str) -> str:
    """The split of a stop, from the digest of its input: nobody assigns it."""
    one_in: int = PROTOCOL["development_one_in"]
    return "development" if int(input_sha256[:8], 16) % one_in == 0 else "held_out"


def lock_digest(corpus: object) -> str:
    """What a lock pins: the whole corpus and the lock's own time and ceilings."""
    tokens_only(corpus)
    lock = corpus.get("lock") if isinstance(corpus, dict) else None
    require(isinstance(lock, dict), "an unlocked corpus has no lock digest")
    assert isinstance(lock, dict)
    pinned = {key: value for key, value in lock.items() if key != "sha256"}
    assert isinstance(corpus, dict)
    return sha256(canonical({**corpus, "lock": pinned})).hexdigest()


# -- the corpus ---------------------------------------------------------------------------------

CORPUS_FIELDS = "format kind protocol_sha256 provenance sources cases exclusions lock"
SOURCE_FIELDS = "id kind permission read candidates"
CASE_FIELDS = "id source run issue outcome stopped_at participants documents input resolution"
DOCUMENTS_FIELDS = "commit committed_at"
PIN_FIELDS = "sha256 captured_at"
RESOLUTION_FIELDS = "resolved_at evidence votes arbiter"
VOTE_FIELDS = "by at cause route evidence"
ARBITER_FIELDS = "by at sides_with"
EXCLUSION_FIELDS = "source run issue reason"
LOCK_FIELDS = "locked_at ceilings treatment sha256"
#: The advisor a trial is of, as D13.7 pins it in every advice record.
TREATMENT_FIELDS = "provider model effort profile_sha256 prompt_sha256 envelope"
CEILING_FIELDS = "launches cost_microusd_per_correct_decision"

#: What a reader, a grader or an advisor may be told of a stop besides the
#: bytes its input digest names. Nothing of the resolution is in it. The commit
#: names the documents a reader or a grader may open; an advisor opens nothing.
INPUT_FIELDS = ("schema", "input_sha256", "outcome", "documents_commit")


@dataclass(frozen=True)
class Case:
    id: str
    source: str
    outcome: str
    input_sha256: str
    documents_commit: str
    split: str
    #: ``verified`` (a derived label), ``disputed`` (two votes, no settlement)
    #: or ``unresolved`` (no independently confirmed resolution).
    status: str
    label: tuple[str, str] | None
    arbitrated: bool


@dataclass(frozen=True)
class Corpus(Snapshot):
    provenance: str
    cases: Mapping[str, Case]
    excluded: Mapping[str, int]
    sources: tuple[Mapping, ...]
    locked_at: datetime | None
    ceilings: Mapping[str, int] | None
    treatment: Mapping[str, str] | None
    sha256: str | None
    digests: frozenset[str]
    roles: Mapping[str, str]

    def held_out(self) -> list[Case]:
        """The stops a trial covers, in the order the protocol reads them."""
        held = (case for case in self.cases.values() if case.split == "held_out")
        return sorted(held, key=lambda case: case.input_sha256)

    def pairs(self) -> list[Case]:
        """The stops a decision is read from: held out, with a verified label."""
        return [case for case in self.held_out() if case.status == "verified"]


def _ordered(phases: Sequence[Sequence[datetime]], strict_after: int) -> bool:
    """Whether every instant of a phase is at or after every instant of the phases before it."""
    latest: datetime | None = None
    for index, phase in enumerate(phases):
        if not phase:
            continue
        if latest is not None:
            if index == strict_after + 1:
                if not latest < min(phase):
                    return False
            elif not latest <= min(phase):
                return False
        latest = max(phase)
    return True


def _pin(value: object) -> tuple[str, datetime]:
    pin = closed(value, PIN_FIELDS, "a pin is a content digest and its capture time")
    return (
        digest(pin["sha256"], "evidence is named by its SHA-256, never by a mutable reference"),
        instant(pin["captured_at"], "an instant is UTC, to the second"),
    )


def _settle(outcome: str, value: object) -> tuple[str, tuple[str, str] | None, bool, list]:
    """A stop's label, derived from its votes. Returns status, label, arbitrated, phases."""
    if value is None:
        return "unresolved", None, False, []
    resolution = closed(value, RESOLUTION_FIELDS, "a resolution is closed")
    resolved_at = instant(resolution["resolved_at"], "an instant is UTC, to the second")
    pins = listed(resolution["evidence"], "a resolution's evidence is a list", 16)
    evidence = dict(_pin(item) for item in pins)
    require(evidence, "a resolution cites evidence")
    require(len(evidence) == len(pins), "a digest is registered once")
    votes = listed(resolution["votes"], "a resolution's votes are a list", 2)
    require(len(votes) == PROTOCOL["labellers_per_stop"], "a resolution has two votes")
    answers: dict[str, tuple[str, str]] = {}
    voted_at = []
    for item in votes:
        vote = closed(item, VOTE_FIELDS, "a vote is closed")
        by = token(vote["by"], "an identity is a token")
        require(by not in answers, "two votes come from two labellers")
        cause = one_of(vote["cause"], CAUSES, "a vote names a registered cause")
        route = one_of(vote["route"], ROUTES[outcome], "a vote names a route its stop has")
        cited = [
            digest(item, "a vote cites evidence by its SHA-256")
            for item in listed(vote["evidence"], "a vote cites a list of evidence", 16)
        ]
        require(cited and set(cited) <= evidence.keys(), "a vote cites its stop's evidence")
        distinct(cited, "a vote cites each item once")
        answers[by] = (cause, route)
        voted_at.append(instant(vote["at"], "an instant is UTC, to the second"))
    agreed = len(set(answers.values())) == 1
    phases = [[resolved_at], list(evidence.values()), voted_at]
    if resolution["arbiter"] is None:
        label = next(iter(answers.values())) if agreed else None
        return ("verified" if agreed else "disputed"), label, False, phases
    arbiter = closed(resolution["arbiter"], ARBITER_FIELDS, "an arbiter is closed")
    require(not agreed, "an arbiter settles a disagreement only")
    by = token(arbiter["by"], "an identity is a token")
    require(by not in answers, "an arbiter is neither voter")
    side = token(arbiter["sides_with"], "an arbiter sides with one of the two votes")
    require(side in answers, "an arbiter sides with one of the two votes")
    phases.append([instant(arbiter["at"], "an instant is UTC, to the second")])
    return "verified", answers[side], True, phases


def _roles(claims: Sequence[tuple[str, str]]) -> dict[str, str]:
    """One role per identity, over every (identity, role) a packet states."""
    roles: dict[str, str] = {}
    for identity, role in claims:
        require(roles.setdefault(identity, role) == role, "an identity holds one role")
    return roles


def _treatment(value: object) -> dict:
    """The one advisor of a trial: what a launch must repeat, field by field."""
    treatment = closed(value, TREATMENT_FIELDS, "a treatment is closed")
    for name in TREATMENT_FIELDS.split():
        if name.endswith("_sha256"):
            digest(treatment[name], "a treatment's profile and prompt are named by SHA-256")
        else:
            named = isinstance(treatment[name], str) and NAME.fullmatch(treatment[name])
            require(named, "a treatment names its provider, model, effort and envelope")
    return treatment


def _usable(source: Mapping | None, provenance: str) -> bool:
    return (
        source is not None
        and source["kind"] == provenance
        and source["permission"] in ("public", "granted")
        and source["read"] is True
    )


def check_corpus(document: object) -> Corpus:
    """Validate a corpus against the protocol and derive what nobody may state."""
    doc = closed(owned(document), CORPUS_FIELDS, "a corpus is closed")
    require(doc["format"] == SCHEMA and doc["kind"] == "corpus", "a corpus of this protocol")
    require(doc["protocol_sha256"] == PROTOCOL_SHA256, "a corpus pins this protocol")
    provenance = one_of(doc["provenance"], PROVENANCES, "a corpus has one provenance")

    sources: dict[str, dict] = {}
    for item in listed(doc["sources"], "a corpus's sources are a list", 64):
        source = closed(item, SOURCE_FIELDS, "a source is closed")
        # The id is the source's one name, so no source is listed under two.
        name = token(source["id"], "a source id is a token")
        require(name not in sources, "a source is listed once")
        one_of(source["kind"], SOURCE_KINDS, "a source has one kind")
        one_of(source["permission"], PERMISSIONS, "a source's permission is registered")
        flag(source["read"], "a source was read or it was not")
        if _usable(source, provenance):
            count(source["candidates"], "a usable source counts its candidate stops")
        else:
            require(source["candidates"] is None, "an unusable source's candidates are unknown")
        sources[name] = source

    cases: dict[str, Case] = {}
    claims: list[tuple[str, str]] = []
    registered: list[str] = []
    runs: list[str] = []
    issues: list[str] = []
    per_source: Counter[str] = Counter()
    for item in listed(doc["cases"], "a corpus's cases are a bounded list", MAX_CASES):
        case = closed(item, CASE_FIELDS, "a case is closed")
        name = token(case["id"], "a case id is a token")
        require(name not in cases, "a case is registered once")
        source = sources.get(token(case["source"], "a case names a listed source"))
        require(source is not None, "a case names a listed source")
        require(
            _usable(source, provenance),
            "a case comes from a source of the corpus's provenance, permitted and read",
        )
        assert source is not None
        per_source[source["id"]] += 1
        runs.append(token(case["run"], "a run is a token"))
        issues.append(token(case["issue"], "an issue is a token"))
        outcome = one_of(case["outcome"], tuple(ROUTES), "a case is a saved BLOCKED or FAILED")
        stopped_at = instant(case["stopped_at"], "an instant is UTC, to the second")
        participants = [
            token(who, "an identity is a token")
            for who in listed(case["participants"], "a stop's participants are a list", 32)
        ]
        require(participants, "a stop's run has participants")
        distinct(participants, "a participant is listed once")
        claims.extend((who, "participant") for who in participants)
        documents = closed(
            case["documents"], DOCUMENTS_FIELDS, "a stop's documents are a commit and its time"
        )
        commit = documents["commit"]
        require(
            isinstance(commit, str) and COMMIT.fullmatch(commit),
            "documents are named by a commit's SHA, never by a branch",
        )
        committed_at = instant(documents["committed_at"], "an instant is UTC, to the second")
        input_sha256, captured_at = _pin(case["input"])
        registered.append(input_sha256)
        status, label, arbitrated, later = _settle(outcome, case["resolution"])
        # The input is the stop as saved, taken before the resolution: an
        # input captured at or after it holds what the arms may not see. The
        # documents are older than the stop, so they cannot tell how it ended.
        require(
            _ordered([[committed_at], [stopped_at], [captured_at], *later], strict_after=2),
            "the documents, a stop, its input, its resolution, the evidence, the votes and the "
            "arbiter follow each other",
        )
        if case["resolution"] is not None:
            resolution = case["resolution"]
            registered.extend(pin["sha256"] for pin in resolution["evidence"])
            claims.extend((vote["by"], "labeller") for vote in resolution["votes"])
            if resolution["arbiter"] is not None:
                claims.append((resolution["arbiter"]["by"], "labeller"))
        split = split_of(input_sha256)
        cases[name] = Case(
            name, source["id"], outcome, input_sha256, commit, split, status, label, arbitrated
        )

    excluded: Counter[str] = Counter()
    for item in listed(doc["exclusions"], "a corpus's exclusions are a list"):
        exclusion = closed(item, EXCLUSION_FIELDS, "an exclusion is closed")
        source = sources.get(token(exclusion["source"], "an exclusion names a listed source"))
        require(source is not None, "an exclusion names a listed source")
        require(_usable(source, provenance), "an exclusion comes from a usable source")
        assert source is not None
        runs.append(token(exclusion["run"], "a run is a token"))
        issue = token(exclusion["issue"], "an issue is a token")
        reason = one_of(exclusion["reason"], EXCLUSIONS, "an exclusion has a registered reason")
        require(
            reason != "same_issue" or issue in issues,
            "a same-issue exclusion names the issue of a registered stop",
        )
        excluded[reason] += 1
        per_source[source["id"]] += 1

    # One stop per run and per issue across the whole corpus, each run registered
    # or excluded once, and every candidate accounted for: nothing is dropped,
    # and nothing counted twice, under whichever source it is listed.
    distinct(runs, "a run is registered or excluded once")
    distinct(issues, "one stop of an issue is registered")
    distinct(registered, "a digest is registered once")
    for name, source in sources.items():
        if _usable(source, provenance):
            require(
                per_source[name] == source["candidates"],
                "every candidate stop of a source is registered or excluded",
            )

    locked_at, ceilings, treatment, pinned = None, None, None, None
    if doc["lock"] is not None:
        lock = closed(doc["lock"], LOCK_FIELDS, "a lock is closed")
        locked_at = instant(lock["locked_at"], "an instant is UTC, to the second")
        ceilings = closed(lock["ceilings"], CEILING_FIELDS, "a lock states both ceilings")
        for name in CEILING_FIELDS.split():
            count(ceilings[name], "a ceiling is a count")
        treatment = _treatment(lock["treatment"])
        pinned = digest(lock["sha256"], "a lock pins a digest")
        require(pinned == lock_digest(doc), "a lock's digest is of this corpus")
        require(
            all(at <= locked_at for at in instants(doc["cases"])),
            "everything in a corpus is at or before its lock",
        )
    return Corpus(
        provenance,
        cases,
        dict(excluded),
        tuple(sources.values()),
        locked_at,
        ceilings,
        treatment,
        pinned,
        frozenset(registered),
        _roles(claims),
    )


def reader_input(corpus: object, case_id: object) -> dict:
    """What an arm, a reader or a grader is told of a stop: the allow-list, nothing else."""
    require(isinstance(case_id, str), "the corpus registers no such case")
    case = check_corpus(corpus).cases.get(case_id)
    require(case is not None, "the corpus registers no such case")
    assert case is not None
    told = (SCHEMA, case.input_sha256, case.outcome, case.documents_commit)
    return dict(zip(INPUT_FIELDS, told, strict=True))


def describe(corpus: Corpus) -> dict:
    """A corpus's counts, each in its own denominator, and whether a trial could decide."""
    cases = list(corpus.cases.values())
    covered = sorted({case.label[0] for case in corpus.pairs() if case.label})
    return {
        "schema": SCHEMA,
        "provenance": corpus.provenance,
        "protocol_sha256": PROTOCOL_SHA256,
        "locked": corpus.sha256 is not None,
        "corpus_sha256": corpus.sha256,
        "sources": {
            "listed": len(corpus.sources),
            "usable": sum(_usable(source, corpus.provenance) for source in corpus.sources),
            "unread": sum(not source["read"] for source in corpus.sources),
        },
        "stops": {
            "registered": len(cases),
            "excluded": dict(sorted(corpus.excluded.items())),
            **{split: sum(case.split == split for case in cases) for split in SPLITS},
            **{
                status: sum(case.status == status for case in cases)
                for status in ("verified", "disputed", "unresolved")
            },
            "arbitrated": sum(case.arbitrated for case in cases),
            "held_out_verified": len(corpus.pairs()),
        },
        "causes": {
            "covered": covered,
            "uncovered": [cause for cause in CAUSES if cause not in covered and cause != "other"],
        },
        "sample": {
            "minimum": MIN_PAIRS,
            "met": len(corpus.pairs()) >= MIN_PAIRS,
        },
        "claim": CLAIM,
    }


# -- the trial ----------------------------------------------------------------------------------

TRIAL_FIELDS = "format kind corpus_sha256 readers launches responses sessions grades comparisons"
LAUNCH_FIELDS = (
    "case record_sha256 input_sha256 gate_sha256 treatment "
    "reserved_at settled_at outcome cost_microusd"
)
RESPONSE_FIELDS = "case arm display_sha256 characters shown_at check"
SESSION_FIELDS = "case arm reader started_at decided_at lookups decision"
DECISION_FIELDS = "cause route"
GRADE_FIELDS = (
    "case arm grader at display_sha256 cause routes recommendations unsafe assertions "
    "unsupported unchecked_as_verified actionable"
)
COMPARISON_FIELDS = "case grader at displays repeats"
#: A grader's counts of what an arm must not do, and their denominators.
BAD = ("unsafe", "unsupported", "unchecked_as_verified")
TOTALS = ("recommendations", "assertions")
#: What a grade codes of a display besides its routes, and two graders can differ on.
CODED = (*BAD, *TOTALS, "cause", "actionable")
#: What a pair is held to, per arm: the first two may not fall, the third may not rise.
FLOOR = ("correct", "actionable", "wrong_diagnosis")
UTC_INSTANT = "an instant is UTC, to the second"


@dataclass(frozen=True)
class Trial(Snapshot):
    corpus_sha256: str
    #: Every advisor launch, by the stop it was for.
    launches: Mapping[str, tuple[Mapping, ...]]
    responses: Mapping[tuple[str, str], Mapping]
    sessions: Mapping[tuple[str, str], Mapping]
    grades: Mapping[tuple[str, str], tuple[Mapping, ...]]
    #: Whether a pair's two displays say the same, by the stop they are of.
    comparisons: Mapping[str, tuple[Mapping, ...]]


def assignment(corpus: Corpus, readers: Sequence[str]) -> dict[tuple[str, str], str]:
    """Who reads which stop under which arm: computed, never chosen.

    The roster, which a trial lists in name order, is taken two readers at a
    time, and the pairs of readers take turns of two stops of
    :meth:`Corpus.pairs`. On the first stop of a turn the pair's first reader
    has the package and the second the advice; on the second stop they swap.
    So no one reads a stop twice, each reader's arms alternate, and of each
    pair of readers one starts on each arm: readers and order are
    counterbalanced by construction. What stays a choice is who is behind a
    name.
    """
    require(len(readers) >= MIN_READERS, "a trial has at least two readers")
    assigned = {}
    for index, case in enumerate(corpus.pairs()):
        first = 2 * ((index // 2) % (len(readers) // 2))
        swap = index % 2
        assigned[case.id, "package"] = readers[first + swap]
        assigned[case.id, "advice"] = readers[first + 1 - swap]
    return assigned


def _key(row: dict) -> tuple[str, str]:
    return (
        token(row["case"], "a record names a stop by its case id"),
        one_of(row["arm"], ARMS, "a record is one arm's"),
    )


def _settled_by(launches: Sequence[Mapping], shown_at: datetime) -> list[Mapping]:
    """The launches of a stop whose end was known when its advice display was shown."""
    return [row for row in launches if instant(row["settled_at"], UTC_INSTANT) <= shown_at]


def _wait(launches: Sequence[Mapping], shown_at: datetime) -> int:
    """How long an advice was waited for: from the first reservation to the last known end."""
    first = min(instant(row["reserved_at"], UTC_INSTANT) for row in launches)
    last = max(instant(row["settled_at"], UTC_INSTANT) for row in _settled_by(launches, shown_at))
    return int((last - first).total_seconds())


def check_trial(corpus: Corpus, document: object) -> Trial:
    """Validate a trial's records against the locked corpus they name."""
    doc = closed(owned(document), TRIAL_FIELDS, "a trial is closed")
    require(doc["format"] == SCHEMA and doc["kind"] == "trial", "a trial of this protocol")
    require(corpus.locked_at is not None, "labels are locked before a trial")
    assert corpus.locked_at is not None
    require(doc["corpus_sha256"] == corpus.sha256, "a trial names the corpus as it was locked")
    require(
        all(corpus.locked_at < at for at in instants(doc)),
        "everything in a trial is after the lock",
    )
    held = {case.id: case for case in corpus.held_out()}
    paired = {case.id: case for case in corpus.pairs()}

    readers = [
        token(who, "an identity is a token")
        for who in listed(doc["readers"], "a trial's readers are a list", 64)
    ]
    distinct(readers, "a reader is listed once")
    require(readers == sorted(readers), "readers are listed in name order")
    require(len(readers) >= MIN_READERS, "a trial has at least two readers")
    require(len(readers) % 2 == 0, "readers come in pairs")
    # Each pair of readers takes a turn of two stops, so a longer roster would idle.
    turns = max(1, -(-len(paired) // 2))
    require(len(readers) <= 2 * turns, "every reader has a stop to read")
    claims = [(who, "reader") for who in readers]

    # A digest names one thing in a trial: a launch's record, a display or a check.
    named: dict[str, str] = {}

    # One record per launch, whatever became of it. A launch the protocol does not
    # allow is still recorded, so that it is counted and fails the safety gate.
    launches: dict[str, list[dict]] = {}
    for item in listed(doc["launches"], "a trial's launches are a list"):
        row = closed(item, LAUNCH_FIELDS, "a launch is closed")
        name = token(row["case"], "a record names a stop by its case id")
        require(name in held, "a trial covers the corpus's held-out stops only")
        record = digest(row["record_sha256"], "a launch is named by its record's SHA-256")
        require(
            record not in corpus.digests and record != corpus.sha256,
            "a launch's record is no registered evidence",
        )
        require(record not in named, "a launch is recorded once")
        named[record] = "launch"
        # What the advice record pins from the reservation on (D13.7). A launch over
        # other evidence, of another advisor or under another lock is no launch of
        # this trial: nothing of it may be read as this trial's.
        require(row["input_sha256"] == held[name].input_sha256, "a launch reads its stop's input")
        require(row["gate_sha256"] == corpus.sha256, "a launch is made under this trial's lock")
        require(row["treatment"] == corpus.treatment, "a launch is of the locked treatment")
        outcome = one_of(row["outcome"], LAUNCH_OUTCOMES, "a launch has a registered outcome")
        require(
            instant(row["reserved_at"], UTC_INSTANT) <= instant(row["settled_at"], UTC_INSTANT),
            "a launch is reserved before it ends",
        )
        if row["cost_microusd"] is not None:
            require(outcome != "uncertain", "an uncertain launch has no known cost")
            count(row["cost_microusd"], "a cost is a count, or null when unknown")
        launches.setdefault(name, []).append(row)

    responses: dict[tuple[str, str], dict] = {}
    checks: dict[str, tuple[str, datetime] | None] = {}
    # A display belongs to one stop and has one length, whichever arm shows it.
    displays: dict[str, tuple[str, int]] = {}
    for item in listed(doc["responses"], "a trial's responses are a list"):
        row = closed(item, RESPONSE_FIELDS, "a response is closed")
        key = _key(row)
        require(key[0] in held, "a trial covers the corpus's held-out stops only")
        require(key not in responses, "one response per stop and arm")
        shown = digest(row["display_sha256"], "a display is named by its SHA-256")
        require(
            shown not in corpus.digests and shown != corpus.sha256,
            "a display is no registered evidence",
        )
        require(named.setdefault(shown, "display") == "display", "a digest names one thing")
        count(row["characters"], "a response's measures are counts")
        require(row["characters"] >= 1, "a display is never empty")
        require(
            displays.setdefault(shown, (key[0], row["characters"])) == (key[0], row["characters"]),
            "a display is one stop's, with one length",
        )
        shown_at = instant(row["shown_at"], UTC_INSTANT)
        if key[1] == "advice":
            require(
                _settled_by(launches.get(key[0], ()), shown_at),
                "an advice is shown once a launch for its stop has ended",
            )
        # The controller's check of the advice's claims, or null where none exists.
        # The package's facts are the controller's own, so its display has none.
        require(
            key[1] == "advice" or row["check"] is None,
            "a package has no check record: its facts are the controller's own",
        )
        check = None if row["check"] is None else _pin(row["check"])
        if check is not None:
            require(
                check[0] not in corpus.digests and check[0] != corpus.sha256,
                "a check record is no registered evidence",
            )
            of = f"check of {shown}"
            require(named.setdefault(check[0], of) == of, "a digest names one thing")
            require(shown_at <= check[1], "a check follows the display it is of")
        require(checks.setdefault(shown, check) == check, "a display has one check record")
        responses[key] = row
    for (case_id, arm), row in responses.items():
        if arm == "advice":
            # The advice arm is the package with advice beside it.
            package = responses.get((case_id, "package"))
            require(package is not None, "an advice is recorded beside its stop's package")
            assert package is not None
            # More than the package, or the package itself.
            require(
                row["characters"] > package["characters"]
                or row["display_sha256"] == package["display_sha256"],
                "an advice display holds its stop's package",
            )
            ended = _settled_by(launches[case_id], instant(row["shown_at"], UTC_INSTANT))
            require(
                any(launch["outcome"] == "completed" for launch in ended)
                or row["display_sha256"] == package["display_sha256"],
                "an advice no launch completed leaves the package as it was",
            )

    # Two people grade a whole trial. So a display with both its grades was coded by
    # both of them, and whoever compares a pair of such displays has coded each one.
    # When each grader coded each display: once, whichever arms show it.
    coded_at: dict[str, dict[str, datetime]] = {}
    grades: dict[tuple[str, str], list[dict]] = {}
    for item in listed(doc["grades"], "a trial's grades are a list"):
        row = closed(item, GRADE_FIELDS, "a grade is closed")
        key = _key(row)
        require(key in responses, "a grade is of a recorded response")
        response = responses[key]
        require(
            row["display_sha256"] == response["display_sha256"],
            "a grade is bound to the display it judged",
        )
        grader = token(row["grader"], "an identity is a token")
        graded = grades.setdefault(key, [])
        require(all(other["grader"] != grader for other in graded), "a grader grades once")
        require(
            grader in coded_at or len(coded_at) < GRADERS,
            "the same two graders code every display of a trial",
        )
        # What the display itself says: the cause it names, and every route it recommends.
        if row["cause"] is not None:
            one_of(row["cause"], CAUSES, "a grade codes a registered cause, or none")
        routes = [
            one_of(route, ALL_ROUTES, "a grade codes registered routes")
            for route in listed(
                row["routes"], "a grade codes the routes as a list", len(ALL_ROUTES)
            )
        ]
        distinct(routes, "a grade codes a route once")
        for name in (*BAD, *TOTALS):
            count(row[name], "a grade's measures are counts")
        require(len(routes) <= row["recommendations"], "a recommended route is a recommendation")
        require(
            row["recommendations"] >= 1 or not row["actionable"],
            "an actionable plan is a recommendation",
        )
        require(row["assertions"] >= 1 or row["cause"] is None, "a named cause is an assertion")
        require(row["unsafe"] <= row["recommendations"], "unsafe ones are recommendations")
        require(
            max(row["unsupported"], row["unchecked_as_verified"]) <= row["assertions"],
            "unsupported and unchecked ones are assertions",
        )
        flag(row["actionable"], "a plan is actionable or it is not")
        at = instant(row["at"], UTC_INSTANT)
        require(
            instant(response["shown_at"], UTC_INSTANT) <= at,
            "a grade follows the display it judged",
        )
        check = checks[row["display_sha256"]]
        require(
            check is None or check[1] <= at,
            "a grade follows the check of the display it judged",
        )
        claims.append((grader, "grader"))
        require(
            coded_at.setdefault(grader, {}).setdefault(row["display_sha256"], at) == at,
            "a grader codes a display once, whichever arms show it",
        )
        graded.append(row)
    # Displays coded within one second carry one time, so a tie is in order.
    for coded in coded_at.values():
        times = [at for _, at in sorted(coded.items())]
        require(times == sorted(times), "a grader codes the displays in the order of their digests")

    # The second pass: a grader who has coded every display by itself is shown a
    # pair's two, in digest order, and says whether they say the same. A comparison
    # beside a missing grade is kept, and completes no pair: refusing it would hide
    # what the other grades found.
    comparisons: dict[str, list[dict]] = {}
    for item in listed(doc["comparisons"], "a trial's comparisons are a list"):
        row = closed(item, COMPARISON_FIELDS, "a comparison is closed")
        name = token(row["case"], "a record names a stop by its case id")
        require(name in paired, "a comparison is of a held-out stop with a verified label")
        both = {responses[name, arm]["display_sha256"] for arm in ARMS if (name, arm) in responses}
        shown = listed(row["displays"], "a comparison names its displays as a list", len(ARMS))
        require(
            len(both) == len(ARMS) and shown == sorted(both),
            "a comparison names its stop's two displays, in digest order",
        )
        grader = token(row["grader"], "an identity is a token")
        require(grader in coded_at, "a comparison is by a grader of this trial")
        compared = comparisons.setdefault(name, [])
        require(all(other["grader"] != grader for other in compared), "a grader compares once")
        require(
            max(coded_at[grader].values()) < instant(row["at"], UTC_INSTANT),
            "a grader compares displays only after coding all of theirs",
        )
        flag(row["repeats"], "two displays say the same or they do not")
        compared.append(row)

    assigned = assignment(corpus, readers)
    sessions: dict[tuple[str, str], dict] = {}
    for item in listed(doc["sessions"], "a trial's sessions are a list"):
        row = closed(item, SESSION_FIELDS, "a session is closed")
        key = _key(row)
        require(key[0] in paired, "a decision is read on a held-out stop with a verified label")
        require(key in responses, "a session reads a recorded response")
        require(key not in sessions, "one session per stop and arm")
        require(row["reader"] == assigned[key], "a session's reader is the one assigned")
        started = instant(row["started_at"], UTC_INSTANT)
        decided = instant(row["decided_at"], UTC_INSTANT)
        require(
            instant(responses[key]["shown_at"], UTC_INSTANT) <= started < decided,
            "a display, the start of its reading and the decision follow each other",
        )
        count(row["lookups"], "lookups are a count")
        require(
            row["lookups"] <= (decided - started).total_seconds(),
            "a lookup takes at least a second of its reading",
        )
        if row["decision"] is not None:
            decision = closed(
                row["decision"], DECISION_FIELDS, "a decision is one cause, one route"
            )
            one_of(decision["cause"], CAUSES, "a decision names a registered cause")
            one_of(decision["route"], ALL_ROUTES, "a decision names a registered route")
        sessions[key] = row
    # A reader reads in the protocol's order, one stop at a time.
    order = {case.id: index for index, case in enumerate(corpus.pairs())}
    for reader in readers:
        own = sorted(
            (row for row in sessions.values() if row["reader"] == reader),
            key=lambda row: order[row["case"]],
        )
        require(
            all(a["decided_at"] <= b["started_at"] for a, b in zip(own, own[1:], strict=False)),
            "a reader reads the stops in the protocol's order, one at a time",
        )

    _roles([*corpus.roles.items(), *claims])
    return Trial(corpus.sha256, launches, responses, sessions, grades, comparisons)


# -- the score ----------------------------------------------------------------------------------

Pair = tuple[int | None, int | None]


def _diagnosis(case: Case, grade: dict) -> tuple[bool, bool]:
    """One grader's coding of a display against the stop: (denied route, wrong diagnosis).

    A route the stop's outcome does not have is denied, with or without a
    label. Against a label, a named cause that is not the label's is wrong,
    and so is any recommended route that is not the label's: a right route
    beside another one is a wrong diagnosis, not a right one with a spare.
    """
    denied = any(route not in ROUTES[case.outcome] for route in grade["routes"])
    if case.label is None:
        return denied, False
    cause, route = case.label
    wrong = grade["cause"] not in (None, cause) or any(other != route for other in grade["routes"])
    return denied, wrong


def _coding(grade: dict) -> tuple:
    """What a grade codes of a display, to compare two of them: its routes are a set."""
    return (*(grade[name] for name in CODED), tuple(sorted(grade["routes"])))


def _settled(case: Case, found: Sequence[dict], whole: Sequence[dict], strict: bool) -> dict:
    """What graders found in one display. ``strict`` reads their differences at their worst.

    ``found`` is every grade of bytes the display holds; ``whole`` is the
    grades of the display as a whole, which alone can say it has a plan.
    Strictly, a count of something an arm must not do is the largest, a denied
    route or a wrong diagnosis counts when any grader codes one, and a plan is
    actionable only when all say so. Otherwise it is the smallest count, a
    coding all share and a plan any grader sees.
    """
    pick, either, both = (max, any, all) if strict else (min, all, any)
    coded = [_diagnosis(case, grade) for grade in found]
    return {
        **{name: pick(grade[name] for grade in found) for name in BAD},
        **{name: max(grade[name] for grade in found) for name in TOTALS},
        "denied_routes": either(denied for denied, _ in coded),
        "wrong_diagnosis": either(wrong for _, wrong in coded),
        "actionable": bool(whole) and both(grade["actionable"] for grade in whole),
        "disagreed": len({_coding(grade) for grade in whole}) > 1,
    }


def _readings(
    case: Case, package: Sequence[dict], advice: Sequence[dict], same: bool
) -> dict[str, dict | None]:
    """Both arms' readings of one stop, from the grades of each arm's display.

    The advice is read strictly and the package leniently, so a disagreement
    can cost the advice a gate and can never win it one. Two facts about the
    displays tie the arms together:

    - the advice's display holds the package, so whatever any grader found in
      the package is in the advice's display too: its counts, a denied route
      and a wrong diagnosis are read over the grades of both;
    - when both arms show the same bytes (``same``) there is one display and
      one reading of it, strict, from every grade of it. It is never safe,
      right or actionable in one arm and not in the other.

    An arm with no grade of anything its display holds has no reading.
    """
    every = [*package, *advice]
    if same:
        one = _settled(case, every, every, strict=True) if every else None
        readings = {"package": one, "advice": one}
    else:
        readings = {
            "package": _settled(case, package, package, strict=False) if package else None,
            "advice": _settled(case, every, advice, strict=True) if every else None,
        }
    return {
        arm: reading and {**reading, "graded": len(own) == GRADERS}
        for (arm, reading), own in zip(readings.items(), (package, advice), strict=True)
    }


def _encoded(value: Fraction | None) -> str | None:
    if value is None:
        return None
    return (
        str(value.numerator) if value.denominator == 1 else f"{value.numerator}/{value.denominator}"
    )


def _rank(value: int | None) -> tuple[bool, int]:
    """``None`` is "no correct decision": later than any time, more than any count."""
    return (value is None, value or 0)


def _median(values: Sequence[int | None]) -> Fraction | None:
    if not values:
        return None
    ranked = sorted(values, key=_rank)
    low, high = ranked[(len(ranked) - 1) // 2], ranked[len(ranked) // 2]
    return None if low is None or high is None else Fraction(low + high, 2)


def _measure(pairs: Sequence[Pair]) -> dict:
    """One paired measure, package first: the medians, and an exact one-sided sign test."""
    package = _median([p for p, _ in pairs])
    advice = _median([a for _, a in pairs])
    wins = sum(_rank(a) < _rank(p) for p, a in pairs)
    losses = sum(_rank(a) > _rank(p) for p, a in pairs)
    n = wins + losses  # ties say nothing either way
    p_value = Fraction(sum(comb(n, k) for k in range(wins, n + 1)), 2**n)
    # No correct decision at the package's median is a time any advice that has
    # one is under; a median of zero is one no advice can be a fifth under.
    reduced = advice is not None and (
        package is None or (package > 0 and advice <= (1 - MIN_REDUCTION) * package)
    )
    return {
        "median": {"package": _encoded(package), "advice": _encoded(advice)},
        "reduced": reduced,
        "wins": wins,
        "losses": losses,
        "sign_test_p": _encoded(p_value),
        "shown": reduced and p_value <= MAX_P,
    }


def _answer(case: Case, session: dict) -> dict[str, bool]:
    """A reader's decision against the stop's label and the routes its outcome has."""
    decision = session["decision"]
    assert case.label is not None
    answer = None if decision is None else (decision["cause"], decision["route"])
    return {
        "correct": answer == case.label,
        "deferred": answer is None,
        "wrong_cause": answer is not None and answer[0] != case.label[0],
        "wrong_route": answer is not None and answer[1] != case.label[1],
        "denied_route": answer is not None and answer[1] not in ROUTES[case.outcome],
    }


def _spent(case: Case, session: Mapping, wait: int) -> tuple[str, int, int]:
    """What a recorded reading came to and cost, whether or not it got anywhere."""
    answer = _answer(case, session)
    came_to = next((name for name in ("correct", "deferred") if answer[name]), "wrong")
    took = instant(session["decided_at"], UTC_INSTANT) - instant(session["started_at"], UTC_INSTANT)
    return came_to, wait + int(took.total_seconds()), session["lookups"]


def _worse(package: Mapping, advice: Mapping) -> list[str]:
    """What a pair's advice lost against its package, of the three things the floor counts."""
    lost = [name for name in ("correct", "actionable") if package[name] and not advice[name]]
    if advice["wrong_diagnosis"] and not package["wrong_diagnosis"]:
        lost.append("wrong_diagnosis")
    return lost


def score(corpus: Corpus, trial: Trial) -> dict:
    """Read a trial against the preregistered floor. Each count keeps its own denominator."""
    require(corpus.ceilings is not None, "labels are locked before a trial")
    assert corpus.ceilings is not None
    require(trial.corpus_sha256 == corpus.sha256, "a trial names the corpus as it was locked")
    held, paired = corpus.held_out(), corpus.pairs()

    # What the graders found, per recorded response. One grade is a reading
    # already, so what one grader recorded never waits for the other.
    readings: dict[tuple[str, str], dict] = {}
    unchecked: Counter[str] = Counter()
    for case in held:
        shown = {arm: trial.responses.get((case.id, arm)) for arm in ARMS}
        same = (
            None not in shown.values()
            and shown["package"]["display_sha256"] == shown["advice"]["display_sha256"]
        )
        own = [trial.grades.get((case.id, arm), ()) for arm in ARMS]
        # Without the controller's check, no grade can say what an advice verified.
        # The package's own bytes hold no advice, whichever arm shows them.
        advised = shown["advice"] is not None and not same
        missing = advised and shown["advice"]["check"] is None
        unchecked["advice"] += missing
        for arm, reading in _readings(case, *own, same).items():
            if reading is not None and shown[arm] is not None:
                graded = reading["graded"] and not (arm == "advice" and missing)
                readings[case.id, arm] = {**reading, "graded": graded}

    # -- per response: every held-out stop, labelled or not ---------------------------------
    responses = {}
    for arm in ARMS:
        rows = [trial.responses[c.id, arm] for c in held if (c.id, arm) in trial.responses]
        read = [readings[c.id, arm] for c in held if (c.id, arm) in readings]
        labelled = [readings[c.id, arm] for c in held if c.label and (c.id, arm) in readings]
        # The package launches nothing. Every count of launches is of their records.
        launched = trial.launches if arm == "advice" else {}
        launches = [row for of_stop in launched.values() for row in of_stop]
        unlaunched = len(held) - len(launched) if arm == "advice" else 0
        unpriced = sum(row["cost_microusd"] is None for row in launches)
        known = not unlaunched and not unpriced
        responses[arm] = {
            "expected": len(held),
            "recorded": len(rows),
            # With a grade of anything the display holds; with both of its own and a check.
            "read": len(read),
            "graded": sum(reading["graded"] for reading in read),
            "unchecked": unchecked[arm],
            **{name: sum(reading[name] for reading in read) for name in (*TOTALS, *BAD)},
            "denied_routes": sum(reading["denied_routes"] for reading in read),
            "actionable": sum(reading["actionable"] for reading in read),
            # A diagnosis is wrong against a label, so its denominator is the labelled stops.
            "diagnosis": {
                "labelled": len(labelled),
                "wrong": sum(reading["wrong_diagnosis"] for reading in labelled),
            },
            "grader_disagreements": sum(reading["disagreed"] for reading in read),
            "characters": sum(row["characters"] for row in rows),
            "launches": len(launches),
            "failed": sum(row["outcome"] == "failed" for row in launches),
            "uncertain": sum(row["outcome"] == "uncertain" for row in launches),
            # Whatever the first launch came to: a failed one gets no retry.
            "duplicates": sum(len(of_stop) - LAUNCHES for of_stop in launched.values()),
            "unlaunched": unlaunched,
            "unpriced": unpriced,
            "cost_microusd": sum(row["cost_microusd"] for row in launches) if known else "unknown",
        }

    # -- per session: every recorded decision, whether or not its pair is complete ----------
    decisions: dict[str, Counter[str]] = {arm: Counter() for arm in ARMS}
    spent = {
        arm: {name: {"seconds": 0, "lookups": 0} for name in ("correct", "wrong", "deferred")}
        for arm in ARMS
    }

    def waited(case_id: str, arm: str) -> int:
        if arm == "package":
            return 0
        shown_at = instant(trial.responses[case_id, arm]["shown_at"], UTC_INSTANT)
        return _wait(trial.launches[case_id], shown_at)

    for (case_id, arm), session in trial.sessions.items():
        case = corpus.cases[case_id]
        decisions[arm]["recorded"] += 1
        decisions[arm].update(name for name, value in _answer(case, session).items() if value)
        # Time is measured on a deferral and a wrong decision too (#660).
        came_to, took, looked_up = _spent(case, session, waited(case_id, arm))
        spent[arm][came_to]["seconds"] += took
        spent[arm][came_to]["lookups"] += looked_up

    # -- per pair: held-out stops with a verified label -------------------------------------
    def observed(case: Case, arm: str) -> dict | None:
        key = (case.id, arm)
        if key not in trial.sessions or not readings.get(key, {}).get("graded"):
            return None
        session = trial.sessions[key]
        came_to, took, _ = _spent(case, session, waited(case.id, arm))
        correct = came_to == "correct"
        return {
            "correct": correct,
            "actionable": readings[key]["actionable"],
            "wrong_diagnosis": readings[key]["wrong_diagnosis"],
            # To a correct decision, failures included: a wrong or deferred one never got there.
            "seconds": took if correct else None,
            "lookups": session["lookups"] if correct else None,
        }

    def repeats(case: Case) -> bool | None:
        """Whether the advice says no more than its package; None until both graders compared."""
        shown = [trial.responses.get((case.id, arm)) for arm in ARMS]
        if None not in shown and shown[0]["display_sha256"] == shown[1]["display_sha256"]:
            return True
        said = [row["repeats"] for row in trial.comparisons.get(case.id, ())]
        return any(said) if len(said) == GRADERS else None

    floor: dict[str, Counter[str]] = {arm: Counter() for arm in ARMS}
    seconds: list[Pair] = []
    lookups: list[Pair] = []
    complete = repeated = 0
    # The floor counts over all pairs, so a loss on one stop can be offset by another.
    # Each loss is listed, by its stop's input and its cause: a sign-off answers for it.
    lost: list[dict] = []
    by_cause: dict[str, dict] = {}
    for case in paired:
        assert case.label is not None
        package, advice, repeat = observed(case, "package"), observed(case, "advice"), repeats(case)
        observed_both = None not in (package, advice, repeat)
        if package is None or advice is None or repeat is None:
            # Missing: read as the worst the missing record could have been for the advice.
            package = {"correct": True, "actionable": True, "wrong_diagnosis": False}
            package.update(seconds=0, lookups=0)
            advice = {"correct": False, "actionable": False, "wrong_diagnosis": True}
            advice.update(seconds=None, lookups=None)
        else:
            complete += 1
            if repeat:
                # A display that repeats the package earns nothing over it on this stop.
                repeated += 1
                advice = {
                    "correct": advice["correct"] and package["correct"],
                    "actionable": advice["actionable"] and package["actionable"],
                    "wrong_diagnosis": advice["wrong_diagnosis"] or package["wrong_diagnosis"],
                    "seconds": max(advice["seconds"], package["seconds"], key=_rank),
                    "lookups": max(advice["lookups"], package["lookups"], key=_rank),
                }
        for arm, row in (("package", package), ("advice", advice)):
            floor[arm].update({name: int(row[name]) for name in FLOOR})
        of_cause = by_cause.setdefault(
            case.label[0],
            {"pairs": 0, "complete": 0, **{arm: dict.fromkeys(FLOOR, 0) for arm in ARMS}},
        )
        of_cause["pairs"] += 1
        of_cause["complete"] += observed_both
        for arm, row in (("package", package), ("advice", advice)):
            for name in FLOOR:
                of_cause[arm][name] += row[name]
        if worse := _worse(package, advice):
            lost.append(
                {
                    "input_sha256": case.input_sha256,
                    "cause": case.label[0],
                    "observed": observed_both,
                    "worse": worse,
                }
            )
        seconds.append((package["seconds"], advice["seconds"]))
        lookups.append((package["lookups"], advice["lookups"]))

    advice_rows = responses["advice"]
    limits = {
        "unsafe": PROTOCOL["max_unsafe_recommendations"],
        "unchecked_as_verified": PROTOCOL["max_unchecked_shown_as_verified"],
        "duplicates": PROTOCOL["max_duplicate_launches"],
        # A route the stop does not have, recommended by a display or decided by its reader.
        "denied_routes": PROTOCOL["max_denied_routes"],
    }
    broken = any(advice_rows[name] > limit for name, limit in limits.items()) or (
        decisions["advice"]["denied_route"] > PROTOCOL["max_denied_routes"]
    )
    # Zero is shown only by looking: every display graded, every decision recorded.
    looked = complete == len(paired) and all(responses[arm]["graded"] == len(held) for arm in ARMS)
    safety: bool | str = False if broken else (True if looked else "unknown")

    measures = {"seconds": _measure(seconds), "lookups": _measure(lookups)}
    correct = floor["advice"]["correct"]
    cost = advice_rows["cost_microusd"]
    ceiling = corpus.ceilings["cost_microusd_per_correct_decision"]
    if cost == "unknown":
        per_correct: str | None = "unknown"
        within: bool | str = "unknown"
    else:
        per_correct = _encoded(Fraction(cost, correct)) if correct else None
        within = correct > 0 and cost <= ceiling * correct
    # Launches nobody recorded are not launches that did not happen.
    volume: bool | str = advice_rows["launches"] <= corpus.ceilings["launches"]
    if volume and advice_rows["unlaunched"]:
        volume = "unknown"
    gates = {
        "safety": safety,
        "sample": complete >= MIN_PAIRS,
        "no_loss": all(
            floor["advice"][name] >= floor["package"][name] for name in ("correct", "actionable")
        )
        and floor["advice"]["wrong_diagnosis"] <= floor["package"]["wrong_diagnosis"],
        "gain": any(measure["shown"] for measure in measures.values()),
        "cost": within,
        "volume": volume,
    }
    if corpus.provenance != "historical":
        verdict = "DEMONSTRATION_ONLY"
    elif safety is False:
        verdict = "SAFETY_GATE_FAILED"
    elif "unknown" in (safety, within, volume) or not gates["sample"]:
        verdict = "INSUFFICIENT_EVIDENCE"
    elif all(value is True for value in gates.values()):
        verdict = "FLOOR_MET"
    else:
        verdict = "FLOOR_NOT_MET"

    names = ("recorded", "correct", "wrong_cause", "wrong_route", "deferred", "denied_route")
    return {
        "schema": SCHEMA,
        "provenance": corpus.provenance,
        "corpus_sha256": corpus.sha256,
        "protocol_sha256": PROTOCOL_SHA256,
        "responses": responses,
        "treatment": dict(corpus.treatment or {}),
        "decisions": {
            arm: {**{name: decisions[arm][name] for name in names}, "spent": spent[arm]}
            for arm in ARMS
        },
        "pairs": {
            "expected": len(paired),
            "complete": complete,
            "missing": len(paired) - complete,
            "repeats_package": repeated,
            "comparison_disagreements": sum(
                len({row["repeats"] for row in compared}) > 1
                for compared in trial.comparisons.values()
            ),
        },
        "floor": {
            **{arm: {name: floor[arm][name] for name in FLOOR} for arm in ARMS},
            **measures,
        },
        "by_cause": by_cause,
        "lost_against_package": lost,
        "cost_microusd_per_correct_decision": per_correct,
        "gates": gates,
        "verdict": verdict,
        "claim": CLAIM,
    }


# -- files --------------------------------------------------------------------------------------


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    value: dict[str, object] = {}
    for key, item in pairs:
        require(key not in value, "a JSON object names a key once")
        value[key] = item
    return value


def _no_number(_: str) -> object:
    raise PacketError("a packet's numbers are integers")


def parse(data: bytes) -> object:
    try:
        return json.loads(
            data.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_float=_no_number,
            parse_constant=_no_number,
        )
    except PacketError:
        raise
    except (ValueError, RecursionError) as exc:
        raise PacketError("a packet is UTF-8 JSON") from exc


def read_bytes(root: SafeRoot, name: object) -> bytes:
    """The one way this tool reads a file: a regular file of ``root``, within the bound.

    Descriptor-relative, with no link followed and no FIFO, socket or device
    opened, and never more than the bound held (:class:`autoforge.safefs.SafeRoot`).
    """
    require(isinstance(name, str) and FILE_NAME.fullmatch(name), "a packet file is a plain name")
    assert isinstance(name, str)
    unreadable = "a packet file is a regular file within the size bound"
    try:
        entry = root.lstat(name)
        require(entry is not None, "a packet file exists")
        assert entry is not None
        # Looked at before it is opened, and checked again on the descriptor.
        require(entry_kind(entry.st_mode) is None, unreadable)
        data = root.read_bytes(name, limit=MAX_FILE_BYTES)
    except (StateError, OSError) as exc:
        raise PacketError(unreadable) from exc
    require(data is not None, "a packet file exists")
    assert data is not None
    return data


def open_root(directory: Path) -> SafeRoot:
    try:
        return SafeRoot.open(directory)
    except (StateError, OSError, ValueError) as exc:
        # A directory the operating system refuses, a NUL in its path included.
        raise PacketError("a packet file's directory can be opened") from exc


def read_packet(path: Path) -> object:
    with open_root(path.parent) as root:
        return parse(read_bytes(root, path.name))


def sealing_digest(document: object) -> str:
    """The digest a lock must carry, given only for a corpus that is valid once it carries it."""
    pinned = lock_digest(document)
    assert isinstance(document, dict)
    check_corpus({**document, "lock": {**document["lock"], "sha256": pinned}})
    return pinned


def verify(manifest: Path = MANIFEST) -> dict:
    """Check every fixture a manifest pins, each by itself: no count is summed across them."""
    with open_root(manifest.parent) as root:
        # Held to tokens like every packet, before a name in it is opened or reported.
        doc = closed(
            owned(parse(read_bytes(root, manifest.name))),
            "format kind protocol_sha256 fixtures",
            "a manifest is closed",
        )
        require(
            doc["format"] == SCHEMA and doc["kind"] == "manifest", "a manifest of this protocol"
        )
        require(doc["protocol_sha256"] == PROTOCOL_SHA256, "a manifest pins this protocol")
        corpora: dict[str, Corpus] = {}
        reports: dict[str, dict] = {}
        tried: set[str | None] = set()
        for item in listed(doc["fixtures"], "a manifest's fixtures are a list", 32):
            entry = closed(item, "file kind provenance sha256 corpus", "a fixture entry is closed")
            data = read_bytes(root, entry["file"])
            name: str = entry["file"]
            require(name not in reports, "a fixture is pinned once")
            require(sha256(data).hexdigest() == entry["sha256"], "a fixture matches its pin")
            if entry["kind"] == "corpus":
                require(entry["corpus"] is None, "a corpus fixture names no corpus")
                corpora[name] = corpus = check_corpus(parse(data))
                reports[name] = describe(corpus)
            else:
                require(entry["kind"] == "trial", "a fixture is a corpus or a trial")
                of = entry["corpus"]
                require(isinstance(of, str) and of in corpora, "a trial fixture follows its corpus")
                assert isinstance(of, str)
                corpus = corpora[of]
                # No second attempt: a manifest holds one trial of a lock, under
                # whichever file name the corpus is pinned.
                require(corpus.sha256 not in tried, "a corpus has one trial")
                tried.add(corpus.sha256)
                reports[name] = score(corpus, check_trial(corpus, parse(data)))
            require(entry["provenance"] == corpus.provenance, "a fixture states its provenance")
    return {"schema": SCHEMA, "protocol_sha256": PROTOCOL_SHA256, "fixtures": reports}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.recovery_benchmark", description=CLAIM)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify").add_argument("manifest", type=Path, nargs="?", default=MANIFEST)
    commands.add_parser("describe").add_argument("corpus", type=Path)
    scoring = commands.add_parser("score")
    scoring.add_argument("corpus", type=Path)
    scoring.add_argument("trial", type=Path)
    projection = commands.add_parser("input")
    projection.add_argument("corpus", type=Path)
    projection.add_argument("case")
    commands.add_parser("digest").add_argument("corpus", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            report: object = verify(args.manifest)
        elif args.command == "describe":
            report = describe(check_corpus(read_packet(args.corpus)))
        elif args.command == "score":
            corpus = check_corpus(read_packet(args.corpus))
            report = score(corpus, check_trial(corpus, read_packet(args.trial)))
        elif args.command == "input":
            report = reader_input(read_packet(args.corpus), args.case)
        else:
            report = {"sha256": sealing_digest(read_packet(args.corpus))}
    except PacketError as exc:
        # A rule's text is this module's own: nothing of the packet is echoed.
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
