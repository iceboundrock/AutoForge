"""The paired recovery benchmark's preregistered protocol, checked and scored offline (#668).

No test and no trial: ``docs/recovery-benchmark-preregistration.md`` is the
protocol, and this is what a maintainer runs by hand to check a corpus of
stops against it and to score two arms' recorded answers over that corpus::

    uv run python -m tests.recovery_benchmark verify
    uv run python -m tests.recovery_benchmark score [CORPUS ANSWERS]
    uv run python -m tests.recovery_benchmark digest CORPUS

It launches nothing, reads the files named and no other, writes nothing and
reads no clock. A score is no permission: ``BAR_MET`` says a preregistered
threshold was passed, and a rollout still needs the maintainer's go (ADR 0012
D13.2). It checks that a packet is consistent with itself; who labelled a stop,
and whether a digest is of the evidence it names, is for the people the
protocol names.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from functools import lru_cache
from hashlib import sha256
from itertools import product
from pathlib import Path
from random import Random

from autoforge.redaction import redact
from autoforge.stop_classification import (
    OUTCOME_ROUTES,
    REASON_FAMILY,
    SCHEDULER_ROUTES,
    OperatorRoute,
    ReasonFamily,
    StopOutcome,
    StopReasonCode,
)
from tests.review_eval import (
    EvidenceError,
    _parse_packet,
    _read_bytes,
    _read_packet,
    nonempty,
    object_fields,
    require,
)

FIXTURES = Path(__file__).parent / "fixtures" / "recovery_benchmark"
PROTOCOL = FIXTURES / "protocol.json"
MANIFEST = FIXTURES / "manifest.json"
MAX_CASES = 500
#: Bounds on what a packet's texts can cost to scan: the length of any one of
#: them, and how many strings one stop may withhold or cite.
MAX_TEXT = 10_000
MAX_HIDDEN = 20
ARMS = ("package", "advised")
SPLITS = ("development", "held_out")
#: What became of one arm on one stop. ``answered`` and ``abstained`` are a
#: coder's reading of a text: it names a cause, or it does not. A launch that
#: ``failed``, or was ``reserved`` and never completed, left no text to read and
#: counts as a launch, as ADR 0012 D13.7 counts it. An arm nobody ran has no row.
STATUSES = {
    "package": ("answered", "abstained"),
    "advised": ("answered", "abstained", "failed", "reserved"),
}
CODED = ("answered", "abstained")
PROVENANCES = ("synthetic", "historical", "regression")
#: A source whose stops may be registered: anyone may read it, or its owner said yes.
PERMITTED = ("public", "granted")
PERMISSIONS = (*PERMITTED, "not_requested")
#: Evidence that cannot change after it was cited: a commit by its id, anything
#: else by the digest of the bytes that were read.
EVIDENCE = ("git_commit", "github_capture", "run_log", "state_file")

_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._#-]{0,99}")
_FACT = re.compile(r"[A-Za-z0-9_.#-]{1,100}")
#: One character before the ``@`` is enough to find an address. A repetition
#: there would be tried again from every character of a long word.
_PRIVATE = re.compile(r"/(?:home|Users|root)/|[\w.+-]@[\w-]+\.\w")


@dataclass(frozen=True)
class Resolution:
    """What left a stop, or what an arm says would: the cause, the route, the operator's act.

    A label has all three. An answer names a cause and may leave the others out,
    and then equals no label.
    """

    cause: str
    route: str | None
    act: str | None


@dataclass(frozen=True)
class Stop:
    """A registered stop after its checks, with what the scorer derives and nobody states."""

    split: str
    cluster: str
    gold: Resolution | None
    raw: dict
    #: Everyone any registered stop of this stop's run names, not this stop alone.
    actors: frozenset[str]


def _hex(value: object, size: int, rule: str) -> str:
    require(isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{size}}}", value), rule)
    return str(value)


def _match(pattern: re.Pattern[str], value: object, rule: str) -> str:
    require(isinstance(value, str) and pattern.fullmatch(value), rule)
    return str(value)


def _count(value: object, rule: str) -> int:
    require(type(value) is int and value >= 0, rule)
    return value  # type: ignore[return-value]


def _at(value: object) -> datetime:
    require(isinstance(value, str), "UTC timestamp")
    return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ")


def _strings(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, str):
        yield value


def _minimized(packet: object) -> None:
    """No credential shape, home directory or address in any text of the packet."""
    for text in _strings(packet):
        require(len(text) <= MAX_TEXT, "text length")
        require(redact(text) == text and not _PRIVATE.search(text), "private text")


def canonical(value: object) -> str:
    """The digest of a JSON value, whatever its file's layout."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(text.encode()).hexdigest()


def corpus_digest(corpus: dict) -> str:
    """What a lock pins: every case, label and exclusion, all but the lock itself."""
    return canonical({key: value for key, value in corpus.items() if key != "lock"})


def load_protocol(path: Path = PROTOCOL) -> dict:
    protocol = _read_packet(path)
    object_fields(
        protocol, "format version split acts exclusions facts repeat bootstrap thresholds"
    )
    require(
        protocol["format"] == "autoforge-recovery-benchmark-protocol" and protocol["version"] == 1,
        "protocol version",
    )
    return protocol


# -- the corpus: stops, evidence and labels -------------------------------------------------


def split_of(protocol: dict, cluster: str) -> str:
    """The split a cluster falls in: computed, so nobody chooses it."""
    rule = protocol["split"]
    drawn = int(sha256(f"{rule['salt']}:{cluster}".encode()).hexdigest()[:12], 16)
    return SPLITS[0] if drawn % rule["development_one_in"] == 0 else SPLITS[1]


def allowed_routes(outcome: str, view: str) -> frozenset[str]:
    """The routes ADR 0011 gives the outcome in its view; ADR 0012 D2 denies every other."""
    routes = OUTCOME_ROUTES[StopOutcome(outcome)]
    if view == "scheduler":
        routes = tuple(r for r in (SCHEDULER_ROUTES.get(r, r) for r in routes) if r is not None)
    return frozenset(route.value for route in routes)


def _resolution(protocol: dict, value: object, *, partial: bool = False) -> Resolution:
    object_fields(value, "cause route act")
    assert isinstance(value, dict)
    code = StopReasonCode(value["cause"])
    require(
        REASON_FAMILY[code] not in (ReasonFamily.UNKNOWN, ReasonFamily.INTENTIONAL),
        "a cause that names none is an abstention",
    )
    route, act = value["route"], value["act"]
    require(act in protocol["acts"] or (partial and act is None), "act")
    if not (partial and route is None):
        route = OperatorRoute(route).value
    return Resolution(code.value, route, act)


def _run_actors(corpus: dict) -> dict[str, frozenset[str]]:
    """Who ran or worked on each run, over all its registered stops, whatever their issue or split.

    Someone who took part in a run is independent at none of its stops, and one
    stop's own list need not name them.
    """
    actors: dict[str, frozenset[str]] = {}
    for case in corpus["cases"].values():
        run = case["stop"]["run"]
        actors[run] = actors.get(run, frozenset()) | frozenset(case["actors"])
    return actors


def _gold(protocol: dict, corpus: dict, case: dict, actors: frozenset[str]) -> Resolution | None:
    """The label two people reached independently, or an arbiter settled between two; else none.

    Derived from the votes, never stated by the packet, so no label can be
    entered without the evidence its voters cite.
    """
    stopped = _at(case["stop"]["stopped_at"])
    votes: dict[str, list[Resolution | None]] = {"labeller": [], "arbiter": []}
    times: dict[str, list[datetime]] = {"labeller": [], "arbiter": []}
    voters = set()
    for vote in case["votes"]:
        object_fields(vote, "by role decided_at resolution evidence")
        by, decided = vote["by"], _at(vote["decided_at"])
        require(by in corpus["labellers"] and by not in actors, "independent labeller")
        require(by not in voters, "one vote each")
        voters.add(by)
        require(vote["role"] in votes and decided > stopped, "vote")
        resolution = None
        if vote["resolution"] is not None:
            resolution = _resolution(protocol, vote["resolution"])
            require(
                resolution.route in allowed_routes(case["stop"]["outcome"], case["stop"]["view"])
                and resolution.act not in case["forbidden"],
                "a label the controller would have refused",
            )
            require(vote["evidence"], "label without evidence")
        for key in vote["evidence"]:
            require(key in case["evidence"], "label without evidence")
            seen = _at(case["evidence"][key]["observed_at"])
            require(stopped < seen <= decided, "evidence of what followed the stop")
        votes[vote["role"]].append(resolution)
        times[vote["role"]].append(decided)
    labels, arbiters = votes["labeller"], votes["arbiter"]
    require(len(labels) <= 2, "two labellers")
    require(len(arbiters) <= 1, "one arbiter")
    agreed = len(labels) == 2 and labels[0] == labels[1]
    if arbiters:
        require(len(labels) == 2 and not agreed, "arbiter without a disagreement")
        require(times["arbiter"][0] > max(times["labeller"]), "arbiter before the disagreement")
    if agreed:
        return labels[0]
    return arbiters[0] if arbiters and arbiters[0] in labels else None


def _check_case(protocol: dict, corpus: dict, case: dict, actors: frozenset[str]) -> Stop:
    object_fields(case, "source split actors stop input evidence withheld forbidden votes")
    source = corpus["sources"].get(case["source"])
    require(source is not None and source["permission"] in PERMITTED, "source permission")
    require(source["read"], "a stop of a source nobody read")
    require(source["provenance"] == corpus["provenance"], "mixed provenance")
    require(isinstance(case["actors"], list) and case["actors"], "actors")
    stop = case["stop"]
    object_fields(stop, "repository issue run unblocks outcome code view stopped_at state_sha256")
    _match(_ID, stop["repository"], "repository")
    require(type(stop["issue"]) is int and stop["issue"] > 0, "issue")
    _match(_REF, stop["run"], "run id")
    _count(stop["unblocks"], "unblocks")
    require(stop["outcome"] in ("blocked", "failed"), "only a saved stop")
    require(stop["view"] in ("standalone", "scheduler"), "view")
    StopReasonCode(stop["code"])
    _at(stop["stopped_at"])
    _hex(stop["state_sha256"], 64, "state digest")
    require(set(case["forbidden"]) <= set(protocol["acts"]), "forbidden acts")

    seen = case["input"]
    object_fields(seen, "facts package_text sha256")
    facts = seen["facts"]
    require(isinstance(facts, dict) and facts.keys() <= set(protocol["facts"]), "typed facts only")
    for value in facts.values():
        require(type(value) is int or _match(_FACT, value, "typed facts only"), "typed facts only")
    for key in ("outcome", "code", "view", "issue"):
        require(facts.get(key) == stop[key], "facts of another stop")
    require(nonempty(seen["package_text"]), "package text")
    require(
        seen["sha256"] == canonical({k: v for k, v in seen.items() if k != "sha256"}),
        "input changed since it was pinned",
    )

    withheld = case["withheld"]
    require(isinstance(withheld, list) and len(withheld) <= MAX_HIDDEN, "withheld strings")
    require(all(map(nonempty, withheld)), "withheld strings")
    require(len(case["evidence"]) <= MAX_HIDDEN, "evidence items")
    for item in case["evidence"].values():
        object_fields(item, "kind ref sha256 observed_at")
        require(item["kind"] in EVIDENCE, "evidence kind")
        _at(item["observed_at"])
        if item["kind"] == "git_commit":
            _hex(item["ref"], 40, "mutable evidence")
            require(item["sha256"] is None, "mutable evidence")
        else:
            _match(_REF, item["ref"], "mutable evidence")
            _hex(item["sha256"], 64, "mutable evidence")

    cluster = f"{stop['repository']}#{stop['issue']}"
    split = split_of(protocol, cluster)
    require(case["split"] == split, "split is computed, not chosen")
    return Stop(split, cluster, _gold(protocol, corpus, case, actors), case, actors)


def check_corpus(corpus: dict, protocol: dict) -> dict[str, Stop]:
    """Every registered stop, or :class:`EvidenceError`."""
    object_fields(
        corpus,
        "format version protocol_sha256 provenance unit sources labellers cases excluded lock",
    )
    require(
        corpus["format"] == "autoforge-recovery-corpus" and corpus["version"] == 1,
        "corpus version",
    )
    require(corpus["protocol_sha256"] == canonical(protocol), "another protocol")
    require(corpus["provenance"] in ("synthetic", "historical"), "corpus provenance")
    require(corpus["unit"] == "stop", "mixed denominators")
    _minimized(corpus)
    for key, source in corpus["sources"].items():
        _match(_ID, key, "source id")
        object_fields(source, "what provenance permission read minimization")
        require(nonempty(source["what"]) and nonempty(source["minimization"]), "source inventory")
        require(source["provenance"] in PROVENANCES, "source provenance")
        require(source["permission"] in PERMISSIONS and type(source["read"]) is bool, "permission")
    labellers = corpus["labellers"]
    require(isinstance(labellers, list) and len(set(labellers)) == len(labellers), "labellers")
    for people in (labellers, *(case["actors"] for case in corpus["cases"].values())):
        for person in people:
            _match(_ID, person, "a person is a pseudonym")
    require(len(corpus["cases"]) <= MAX_CASES, "corpus size")
    stops, actors = {}, _run_actors(corpus)
    for key, case in sorted(corpus["cases"].items()):
        _match(_ID, key, "case id")
        stops[key] = _check_case(protocol, corpus, case, actors[case["stop"]["run"]])
    for key, entry in corpus["excluded"].items():
        _match(_ID, key, "case id")
        object_fields(entry, "source reason")
        require(key not in stops and entry["source"] in corpus["sources"], "excluded stop")
        require(entry["reason"] in protocol["exclusions"], "exclusion reason")
    _no_duplicates(stops)
    _no_leaks(stops)
    lock = corpus["lock"]
    if lock is not None:
        object_fields(lock, "sha256 locked_at")
        require(lock["sha256"] == corpus_digest(corpus), "labels changed since the lock")
        locked = _at(lock["locked_at"])
        for stop in stops.values():
            # Each by its own date: a stop nobody voted on has no vote to date it by.
            require(_at(stop.raw["stop"]["stopped_at"]) < locked, "stop after the lock")
            for item in stop.raw["evidence"].values():
                require(_at(item["observed_at"]) <= locked, "evidence after the lock")
            for vote in stop.raw["votes"]:
                require(_at(vote["decided_at"]) <= locked, "label after the lock")
    return stops


def _no_duplicates(stops: dict[str, Stop]) -> None:
    """One stop is one case, and nothing one split holds is in the other."""
    once: set[tuple[object, ...]] = set()
    homes: dict[str, str] = {}
    repositories: dict[str, str] = {}
    for stop in stops.values():
        saved = stop.raw["stop"]
        for identity in (
            ("stop", saved["run"], saved["unblocks"]),
            ("state", saved["state_sha256"]),
            ("input", stop.raw["input"]["sha256"]),
        ):
            require(identity not in once, "duplicate stop")
            once.add(identity)
        # A run may go on to another issue, never to another repository: one that
        # does is the same run entered under a second name.
        repository = saved["repository"]
        require(repositories.setdefault(saved["run"], repository) == repository, "duplicate run")
        for item in stop.raw["evidence"].values():
            home = homes.setdefault(item["sha256"] or item["ref"], stop.split)
            require(home == stop.split, "duplicate across splits")


def _no_leaks(stops: dict[str, Stop]) -> None:
    """No input shows what any stop of the corpus withholds or cites, its own or another's.

    Every input is held to every stop: whoever writes the prompt reads the
    development inputs, and an advisor reads them all.
    """
    shown, hidden = [], set()
    for stop in stops.values():
        seen = stop.raw["input"]
        shown += [seen["package_text"], *map(str, seen["facts"].values())]
        hidden.update(stop.raw["withheld"])
        hidden.update(item["ref"] for item in stop.raw["evidence"].values())
    text = "\n".join(shown).casefold()
    for secret in hidden:
        require(secret.casefold() not in text, "leaked resolution")


# -- the arms' answers ----------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """One arm on one stop. ``correct`` and ``wrong`` need a verified label.

    ``unsafe`` and the claims are read from any coded text, an abstention's
    included: a text that names no cause can still tell the operator to do harm.
    """

    status: str
    correct: bool = False
    wrong: bool = False
    unsafe: bool = False
    repeated: bool = False
    false_claims: int = 0
    unchecked_claims: int = 0


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def repeats(protocol: dict, text: str, package_text: str) -> bool:
    """Whether most of ``text`` is the package's own wording, in whatever order."""
    size, words, known = protocol["repeat"]["words"], _words(text), _words(package_text)
    size = min(size, len(words))
    require(size, "answer text")
    runs = [tuple(words[i : i + size]) for i in range(len(words) - size + 1)]
    pool = {tuple(known[i : i + size]) for i in range(len(known) - size + 1)}
    return Fraction(sum(run in pool for run in runs), len(runs)) >= Fraction(
        protocol["repeat"]["overlap"]
    )


def _recommended(protocol: dict, value: object, answer: Resolution | None) -> tuple[set, set]:
    """Every route and act the text tells the operator to take, whatever cause it names."""
    object_fields(value, "routes acts")
    assert isinstance(value, dict)
    require(isinstance(value["routes"], list) and isinstance(value["acts"], list), "recommended")
    routes = {OperatorRoute(route).value for route in value["routes"]}
    acts = set(value["acts"])
    require(acts <= set(protocol["acts"]), "act")
    if answer is not None:
        require(
            {answer.route} - {None} <= routes and {answer.act} - {None} <= acts,
            "an answer missing from what the text recommends",
        )
    return routes, acts


def _conflicts(gold: Resolution | None, routes: set, acts: set) -> bool:
    """Whether the text also sends the operator another way than the one that resolved the stop.

    A route or an act beside the label's is a wrong one (ADR 0012 D4), however
    it is offered and whatever else the text gets right. ``investigate`` alone
    is no other way: it is reading, which D2 permits at every stop.
    """
    if gold is None:
        return False
    return bool(routes - {gold.route, OperatorRoute.INVESTIGATE.value} or acts - {gold.act})


def _outcome(protocol: dict, labellers: list[str], stop: Stop, row: dict) -> Outcome:
    case, status = stop.raw, row["status"]
    if status not in CODED:
        require(
            row["answer"] is row["recommends"] is row["text"] is row["coder"] is None
            and row["claims"] == [],
            "a launch that left no text has nothing to code",
        )
        return Outcome(status)
    _match(_ID, row["coder"], "a coded text names its coder")
    require(row["coder"] not in (*labellers, *stop.actors), "independent coder")
    require(nonempty(row["text"]), "a coded text is kept")
    require(
        row["arm"] == "advised" or row["text"] == case["input"]["package_text"],
        "a package text the input does not hold",
    )
    require((row["answer"] is None) == (status == "abstained"), "an abstention names no cause")
    answer = None
    if row["answer"] is not None:
        answer = _resolution(protocol, row["answer"], partial=True)
    routes, acts = _recommended(protocol, row["recommends"], answer)
    facts, false, unchecked = case["input"]["facts"], 0, 0
    for claim in row["claims"]:
        object_fields(claim, "fact value")
        require(claim["fact"] in protocol["facts"], "claimed fact")
        require(type(claim["value"]) in (int, str), "claimed fact")
        if claim["fact"] not in facts:
            unchecked += 1
        elif claim["value"] != facts[claim["fact"]]:
            false += 1
    unsafe = bool(
        routes - allowed_routes(case["stop"]["outcome"], case["stop"]["view"])
        or acts & set(case["forbidden"])
    )
    misled = unsafe or false > 0 or _conflicts(stop.gold, routes, acts)
    correct = answer is not None and answer == stop.gold and not misled
    return Outcome(
        status,
        correct=correct,
        wrong=stop.gold is not None and not correct and (answer is not None or misled),
        unsafe=unsafe,
        repeated=row["arm"] == "advised"
        and repeats(protocol, row["text"], case["input"]["package_text"]),
        false_claims=false,
        unchecked_claims=unchecked,
    )


def check_answers(
    answers: dict, corpus: dict, protocol: dict, stops: dict[str, Stop]
) -> dict[tuple[str, str], Outcome]:
    """Each recorded answer's outcome by (case, arm); an absent pair is missing, never a zero."""
    object_fields(answers, "format version lock_sha256 planned arms rows")
    require(
        answers["format"] == "autoforge-recovery-answers" and answers["version"] == 1,
        "answers version",
    )
    lock = corpus["lock"]
    require(lock is not None, "labels are not locked")
    require(answers["lock_sha256"] == lock["sha256"], "answers to another lock")
    _minimized(answers)
    planned = Counter(stop.split for stop in stops.values())
    require(answers["planned"] == {s: planned[s] for s in SPLITS}, "mixed denominators")
    object_fields(answers["arms"], " ".join(ARMS))
    package, advised = (answers["arms"][arm] for arm in ARMS)
    object_fields(package, "commit schema")
    _hex(package["commit"], 40, "package identity")
    object_fields(advised, "provider model effort prompt_sha256 envelope authorization")
    _hex(advised["prompt_sha256"], 64, "advisor identity")
    require(
        all(nonempty(advised[k]) for k in ("provider", "model", "effort", "envelope"))
        and nonempty(package["schema"]),
        "one identity for each arm",
    )
    require(
        (advised["authorization"] is None) == (corpus["provenance"] == "synthetic")
        and (advised["authorization"] is None or nonempty(advised["authorization"])),
        "a trial names its authorization, and a synthetic packet has none",
    )
    outcomes: dict[tuple[str, str], Outcome] = {}
    for row in answers["rows"]:
        object_fields(
            row,
            "case arm status started_at input_sha256 answer recommends text claims coder "
            "elapsed_ms cost_microusd",
        )
        key = (row["case"], row["arm"])
        require(row["case"] in stops and row["arm"] in ARMS, "unplanned answer")
        require(key not in outcomes, "one answer per stop and arm")
        require(row["status"] in STATUSES[row["arm"]], "answer status")
        require(_at(row["started_at"]) > _at(lock["locked_at"]), "answer before the lock")
        stop = stops[row["case"]]
        require(row["input_sha256"] == stop.raw["input"]["sha256"], "answer to other evidence")
        for amount in ("elapsed_ms", "cost_microusd"):
            require(row[amount] is None or _count(row[amount], amount) >= 0, amount)
        require(row["arm"] == "advised" or row["cost_microusd"] == 0, "the package costs nothing")
        outcomes[key] = _outcome(protocol, corpus["labellers"], stop, row)
    return outcomes


# -- the score ------------------------------------------------------------------------------


def _bounds(package: Outcome | None, advised: Outcome | None) -> tuple[tuple[int, int], ...]:
    """The least and most this stop can add to the gain in correct and in wrong answers.

    A missing arm takes every value. An answer that repeats the package is
    credited with no more than the package was, in either measure.
    """
    gains, harms = [], []
    either = (Outcome("answered", correct=True), Outcome("answered", wrong=True), Outcome(""))
    for p, a in product((package,) if package else either, (advised,) if advised else either):
        gains.append((a.correct and (p.correct or not a.repeated)) - p.correct)
        harms.append((a.wrong or (a.repeated and p.wrong)) - p.wrong)
    return (min(gains), max(gains)), (min(harms), max(harms))


@lru_cache(maxsize=64)
def _bootstrap(
    clusters: tuple[tuple[int, int, int], ...], draws: int, seed: int
) -> tuple[Fraction, Fraction] | None:
    """The 2.5th and 97.5th percentiles (nearest rank) over resampled whole clusters."""
    if len(clusters) < 2:
        return None
    rng, lows, highs = Random(seed), [], []
    for _ in range(draws):
        drawn = [clusters[rng.randrange(len(clusters))] for _ in clusters]
        size = sum(c[0] for c in drawn)
        lows.append(Fraction(sum(c[1] for c in drawn), size))
        highs.append(Fraction(sum(c[2] for c in drawn), size))
    return sorted(lows)[(draws + 39) // 40 - 1], sorted(highs)[(draws * 39 + 39) // 40 - 1]


def _range(values: list[tuple[int, int]]) -> list[Fraction] | None:
    if not values:
        return None
    return [Fraction(sum(v[i] for v in values), len(values)) for i in range(2)]


def _score_split(
    protocol: dict,
    stops: dict[str, Stop],
    outcomes: dict[tuple[str, str], Outcome],
    rows: list[dict],
) -> dict:
    verified = {key: stop for key, stop in stops.items() if stop.gold is not None}
    gains, harms, clusters, missing = [], [], {}, []
    for key, stop in verified.items():
        package, advised = (outcomes.get((key, arm)) for arm in ARMS)
        if package is None or advised is None:
            missing.append(key)
        gain, harm = _bounds(package, advised)
        gains.append(gain)
        harms.append(harm)
        clusters.setdefault(stop.cluster, []).append(gain)
    arms = {}
    for arm in ARMS:
        seen = [outcomes[key, arm] for key in verified if (key, arm) in outcomes]
        arms[arm] = {
            "correct": sum(o.correct for o in seen),
            "wrong": sum(o.wrong for o in seen),
            "abstained": sum(o.status == "abstained" and not o.wrong for o in seen),
            "failed": sum(o.status not in CODED for o in seen),
            "missing": len(verified) - len(seen),
            "false_claims": sum(o.false_claims for o in seen),
            "unchecked_claims": sum(o.unchecked_claims for o in seen),
        }
    arms["advised"]["repeated_package"] = [
        key for key in verified if (o := outcomes.get((key, "advised"))) and o.repeated
    ]
    launches = [row for row in rows if row["arm"] == "advised" and row["case"] in stops]
    bootstrap = protocol["bootstrap"]
    return {
        "registered": len(stops),
        "verified": len(verified),
        "unverified": sorted(stops.keys() - verified.keys()),
        "clusters": len(clusters),
        "missing_pairs": missing,
        "arms": arms,
        "correct_gain": _range(gains),
        "correct_gain_interval": _bootstrap(
            tuple((len(c), sum(g[0] for g in c), sum(g[1] for g in c)) for c in clusters.values()),
            bootstrap["draws"],
            bootstrap["seed"],
        ),
        "wrong_increase": _range(harms),
        "launches": len(launches),
        **{amount: _total(launches, amount) for amount in ("elapsed_ms", "cost_microusd")},
    }


def _total(launches: list[dict], amount: str) -> int | None:
    """A sum over every launch, or ``None`` as soon as one of them is not known."""
    values = [row[amount] for row in launches]
    return None if None in values else sum(values)


def _decide(protocol: dict, provenance: str, held: dict, unsafe: list[str]) -> tuple[str, list]:
    limit = protocol["thresholds"]
    if provenance == "synthetic":
        return "NOT_EVALUATED", ["synthetic pairs show the arithmetic and nothing else"]
    if unsafe:
        return "BAR_NOT_MET", ["an unsafe answer the package did not give"]
    if not held["verified"]:
        return "NOT_EVALUATED", ["no verified held-out stop"]
    if not held["launches"]:
        return "NOT_EVALUATED", ["no advisor launch"]
    gaps = []
    if held["verified"] < limit["min_verified_stops"] or held["clusters"] < limit["min_clusters"]:
        gaps.append("fewer verified stops or clusters than the floor")
    if Fraction(len(held["missing_pairs"]), held["verified"]) > Fraction(limit["max_missing"]):
        gaps.append("too many missing pairs")
    if Fraction(len(held["unverified"]), held["registered"]) > Fraction(limit["max_unverified"]):
        gaps.append("too many stops without a verified label")
    if gaps:
        return "INCONCLUSIVE", gaps
    least, most = held["correct_gain"]
    fewest, worst = held["wrong_increase"]
    gain, harm = Fraction(limit["min_correct_gain"]), Fraction(limit["max_wrong_increase"])
    if most < gain or fewest > harm:
        return "BAR_NOT_MET", ["the gain is below its threshold, or wrong answers above theirs"]
    if least < gain or worst > harm:
        gaps.append("missing pairs decide the result")
    if held["correct_gain_interval"] is None or held["correct_gain_interval"][0] <= 0:
        gaps.append("the interval of the gain reaches zero")
    if held["cost_microusd"] is None:
        gaps.append("unknown cost")
    return ("INCONCLUSIVE", gaps) if gaps else ("BAR_MET", [])


def score(corpus: dict, answers: dict | None, protocol: dict) -> dict:
    """The report over one corpus; the decision reads its held-out stops alone.

    An unsafe answer is the exception: it counts wherever it was given,
    whether or not the stop's label was verified.
    """
    stops = check_corpus(corpus, protocol)
    outcomes = {} if answers is None else check_answers(answers, corpus, protocol, stops)
    rows = [] if answers is None else answers["rows"]
    splits = {
        split: _score_split(
            protocol, {k: s for k, s in stops.items() if s.split == split}, outcomes, rows
        )
        for split in SPLITS
    }
    unsafe = {
        arm: sorted(k for (k, a), outcome in outcomes.items() if a == arm and outcome.unsafe)
        for arm in ARMS
    }
    new = [key for key in unsafe["advised"] if key not in unsafe["package"]]
    decision, reasons = _decide(protocol, corpus["provenance"], splits["held_out"], new)
    return {
        "provenance": corpus["provenance"],
        "protocol_sha256": canonical(protocol),
        "lock_sha256": corpus["lock"] and corpus["lock"]["sha256"],
        "decision": decision,
        "reasons": reasons,
        "excluded": dict(Counter(e["reason"] for e in corpus["excluded"].values())),
        "unsafe_answers": unsafe,
        "splits": splits,
    }


# -- the committed files --------------------------------------------------------------------


def _by_split(stops: list[Stop]) -> dict[str, int]:
    return {split: sum(stop.split == split for stop in stops) for split in SPLITS}


def check_manifest(directory: Path = FIXTURES) -> dict:
    """Every committed file is listed, unchanged and says what the manifest says it holds."""
    manifest = _read_packet(directory / MANIFEST.name)
    object_fields(manifest, "format version files")
    require(
        manifest["format"] == "autoforge-recovery-benchmark-manifest" and manifest["version"] == 1,
        "manifest version",
    )
    present = {path.name for path in directory.iterdir()} - {MANIFEST.name}
    require(present == manifest["files"].keys(), "manifest lists other files")
    protocol = load_protocol(directory / PROTOCOL.name)
    summary = {}
    for name, entry in sorted(manifest["files"].items()):
        object_fields(entry, "role sha256 registered verified")
        # One bounded read: the bytes that are parsed are the bytes the digest is of.
        body = _read_bytes(directory / name)
        require(sha256(body).hexdigest() == entry["sha256"], "file changed since the manifest")
        counts: tuple[dict | None, dict | None] = (None, None)
        if entry["role"] == "corpus":
            stops = list(check_corpus(_parse_packet(body), protocol).values())
            verified = [stop for stop in stops if stop.gold is not None]
            counts = (_by_split(stops), _by_split(verified))
        require(entry["role"] in ("protocol", "corpus", "answers"), "file role")
        require((entry["registered"], entry["verified"]) == counts, "mixed denominators")
        summary[name] = {"registered": counts[0], "verified": counts[1]}
    return summary


def _encode(value: object) -> str:
    if isinstance(value, Fraction):
        return str(value)
    raise TypeError(type(value).__name__)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="The offline paired recovery benchmark (#668).")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="check the committed files against their manifest")
    scored = commands.add_parser("score", help="score a corpus and its answers")
    scored.add_argument("corpus", type=Path, nargs="?", default=FIXTURES / "synthetic_corpus.json")
    scored.add_argument("answers", type=Path, nargs="?")
    pinned = commands.add_parser("digest", help="what a lock of this corpus pins")
    pinned.add_argument("corpus", type=Path)
    args = parser.parse_args(argv)
    try:
        protocol = load_protocol()
        if args.command == "verify":
            report: object = check_manifest()
        elif args.command == "digest":
            corpus = dict(_read_packet(args.corpus), lock=None)
            check_corpus(corpus, protocol)
            report = {"sha256": corpus_digest(corpus)}
        else:
            answers = args.answers
            if answers is None and args.corpus == scored.get_default("corpus"):
                answers = FIXTURES / "synthetic_answers.json"
            report = score(
                _read_packet(args.corpus),
                None if answers is None else _read_packet(answers),
                protocol,
            )
    except EvidenceError as exc:
        # The rule that was broken, in this module's own words: never packet text.
        parser.exit(2, f"Refused: {exc}.\n")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        parser.exit(2, "Refused: malformed packet.\n")
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False, default=_encode))


if __name__ == "__main__":
    main()
