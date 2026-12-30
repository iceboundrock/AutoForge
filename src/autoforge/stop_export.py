"""The offline Markdown handoff of a saved stop (#663, ADR 0012 D13.2, D13.9).

``advise --export-prompt`` prints what an operator can give a person or an
agent of their own choice so that they can investigate a stop. It is the
evidence bundle of the stop (:mod:`autoforge.evidence_bundle`), and nothing
the bundle leaves out, rendered into one packaged template
(``prompts/stop_investigation.md``): each fact on a line of the checklist, a
missing one with its reason, what was left out, the rules and the questions.

No model runs and no advice is made: this is the offline rendering tier. The
document grants nothing, and no part of the controller reads it back.

It is portable: no local path is in it unless the operator asks for
:class:`LocalReferences`, which are listed apart from the facts, are no
evidence and are never in the bundle.

Every value is put in a code span that nothing in it can end, on one line, so
no value can start a heading or a list item. Two exports of one state under
one configuration are the same bytes: there is no clock in it.

No I/O but the packaged template, no GitHub, no state write.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .errors import ConfigurationError, StateError
from .evidence_bundle import (
    SCHEMA,
    Availability,
    EvidenceBundle,
    Fact,
    Value,
    build_bundle,
)
from .prompts import escape_inline, load_template, render
from .recovery_package import Commands, Freshness, Policy, build_package
from .redaction import redact
from .state import AutoForgeState
from .stop_classification import classify_state
from .validation import GitHubRef, parse_comment_url, parse_issue_url, parse_pr_url

TEMPLATE = "stop_investigation.md"

#: The longest local reference; a longer one is withheld.
MAX_REFERENCE_CHARS = 1000

#: The checklist: a title, the question it answers, and the fact ids it holds
#: (by the part before the first dot). Every fact of a bundle has a place.
CHECKLIST: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("The stop", "What stopped the run, and which routes does its outcome have?", ("stop",)),
    ("The run and its bounds", "Which run is it, and is a bound spent?", ("run", "limit")),
    (
        "The pull request",
        "Which revision did the run record, and is it still GitHub's?",
        ("pr", "unblock"),
    ),
    (
        "The candidate",
        "Did an agent make a commit that is not known to be on GitHub?",
        ("candidate",),
    ),
    ("The last review", "Which revision was reviewed, with what result?", ("review",)),
    ("Validation", "What did the controller's own checks record?", ("validation",)),
    ("The review certificate", "Is it of what the run saved?", ("certificate",)),
    (
        "Planned GitHub writes",
        "Which writes landed, and which have an unknown outcome or a conflict?",
        ("journal", "effect"),
    ),
    (
        "Automatic recovery comments",
        "Did an audit comment land? These writes are in no phase's plan.",
        ("recovery_audit",),
    ),
    ("Replan", "Was the run replacing its pull request?", ("replan",)),
    ("Sandbox", "Which mode is the run pinned to?", ("sandbox",)),
    ("Forbidden", "What will the controller refuse, or must not be tried?", ("forbidden",)),
    ("Leave as it is", "What must nobody edit, reset or remove?", ("preserve",)),
)

#: What the bundle's claim keys say, in fixed words: the package's own text
#: quotes identities and paths, so the bundle carries the key alone. A key that
#: ends in an action id or a record's position is found by the part before it.
CLAIM_TEXT: Mapping[str, str] = {
    "forbidden.resume": "resume and step refuse a BLOCKED run; only unblock leaves it",
    "forbidden.unblock": "unblock and resume refuse a FAILED run; only a new run goes on",
    "forbidden.unblock-replan": "a plain unblock is refused while a replan is recorded",
    "forbidden.unblock-saved-plan": (
        "a plain unblock leads back here: the saved FIX plan is refused again"
    ),
    "forbidden.unblock-budget": "a plain unblock is refused while the step budget is spent",
    "forbidden.unblock-review-cap": (
        "a plain unblock is refused while the review rounds are at their limit"
    ),
    "forbidden.decline-operator-actions": "declining the plan's operator actions is refused",
    "forbidden.sandbox-pin": (
        "step, resume, unblock and the EPIC scheduler's workers refuse a run pinned to a "
        "removed sandbox.mode, whatever is repaired; only a new run goes on"
    ),
    "forbidden.standalone-commands": (
        "run, step and resume refuse this state: it belongs to the EPIC scheduler"
    ),
    "forbidden.approve": "approving this action is refused",
    "forbidden.bind": "binding evidence to this action is refused: it is in conflict",
    "forbidden.decline": "declining this action is refused",
    "forbidden.stale": "approving any other id in place of this action is refused",
    "preserve.journal": "the saved plan in the state file",
    "preserve.replan-journal": "the replan journal and the pull requests it names",
    "preserve.worktree": (
        "the issue's agent worktree; it can hold a commit that exists nowhere else"
    ),
    "preserve.evidence": "the verified comment or description of this action",
    "preserve.written": "what this record of the plan wrote to GitHub",
}
_KEY_SUBJECT = re.compile(r"-(?:[ABX]-[0-9a-f]{16}|[0-9]+)$")

NO_LOCAL_REFERENCES = (
    "None. This export names no place on the operator's machine. The operator can add\n"
    "them with `--local-references`."
)


@dataclass(frozen=True)
class LocalReferences:
    """Where this stop's files are on the operator's machine; named, never read."""

    state_file: str
    run_logs: str
    agent_worktree: str  # "" when none was found


def _comment_parent(url: str) -> GitHubRef:
    return parse_comment_url(url).parent


#: Every saved field an export shows as a GitHub object of the run: the field,
#: what it names, its parser and what a value must be. Fields of one role may
#: name one object or several (a review can be of an earlier PR); no two roles
#: may name one. A projected URL field that is not here fails a test.
IDENTITIES: tuple[tuple[str, str, Callable[[str], GitHubRef], str], ...] = (
    ("epic_url", "EPIC", parse_issue_url, "a GitHub issue"),
    ("current_issue_url", "issue", parse_issue_url, "a GitHub issue"),
    ("current_pr_url", "pull request", parse_pr_url, "a GitHub pull request"),
    ("reviewed_pr_url", "pull request", parse_pr_url, "a GitHub pull request"),
    ("last_review_comment_url", "pull request", _comment_parent, "a GitHub comment"),
)


def check_identities(state: AutoForgeState) -> None:
    """Refuse a state whose saved identities cannot all be of one run.

    The loader checks that they are there, not that they agree, and an export
    would show each as a fact of the run. GitHub numbers the issues and pull
    requests of a repository together, so each number is claimed by the first
    role that names it and no other role can have it. An empty field is no
    contradiction: nothing is selected or reviewed yet. The error names the
    fields and quotes no value.
    """

    def refused(field: str, why: str) -> StateError:
        return StateError(
            f"the saved run's identity is not usable: {field} {why}. Nothing was exported or "
            "repaired. The state file is damaged or was edited: check --state-dir, and see "
            "'status' for what it holds"
        )

    claimed: dict[int, tuple[str, str]] = {}
    for field, role, parse, what in IDENTITIES:
        url = getattr(state, field)
        if not url and field != "epic_url":
            continue
        try:
            ref = parse(url)
        except ConfigurationError:
            raise refused(field, f"is not the URL of {what}") from None
        if ref.repository.lower() != state.repository.lower():
            raise refused(field, "is not in the repository the state names")
        holder, first = claimed.setdefault(ref.number, (role, field))
        if holder != role:
            raise refused(
                field,
                f"names a {role} by the number {first} gives the {holder}, and one GitHub "
                "number is one object",
            )


def export_prompt(
    state: AutoForgeState,
    *,
    state_sha256: str,
    scheduler: bool | None,
    policy: Policy,
    local: LocalReferences | None = None,
) -> str:
    """The Markdown handoff of the stop ``state`` holds.

    ``state_sha256`` is the digest of the bytes ``state`` was loaded from and
    ``scheduler`` the view, as for ``status``. Raises
    :class:`~autoforge.errors.StateError` for a state with no saved stop.
    """

    def command(*words: str) -> str:
        # In the package's prose alone, which no bundle carries.
        return shlex.join(["autoforge", *words])

    package = build_package(
        classify_state(state, scheduler=scheduler),
        state,
        commands=Commands(cli=command, scheduler=command, resume="", worktree=""),
        policy=policy,
    )
    bundle = build_bundle(state, package, policy=policy, state_sha256=state_sha256)
    return render_prompt(bundle, local)


def render_prompt(bundle: EvidenceBundle, local: LocalReferences | None = None) -> str:
    """``bundle`` as Markdown, redacted once more as a whole."""
    missing = sum(1 for f in bundle.facts if f.availability is not Availability.AVAILABLE)
    outcome = next((f.value for f in bundle.facts if f.id == "stop.outcome"), None)
    text = render(
        load_template(TEMPLATE),
        {
            "OUTCOME": _shown(outcome),
            "SCHEMA": SCHEMA,
            "DIGEST": bundle.digest,
            "FACT_COUNT": len(bundle.facts),
            "MISSING_COUNT": missing,
            "CHECKLIST": _checklist(bundle.facts),
            "OMISSIONS": "\n".join(
                f"- {code(o.source)}: {o.count} ({code(o.reason)})" for o in bundle.omissions
            )
            or "- nothing",
            "LOCAL_REFERENCES": _references(local) if local else NO_LOCAL_REFERENCES,
        },
    )
    return redact(text)


def code(text: str) -> str:
    """``text`` as one Markdown code span on one line, which nothing in it can end."""
    text = escape_inline(text)
    fence = "`" * (max((len(run) for run in re.findall("`+", text)), default=0) + 1)
    pad = " " if text[:1] in ("`", "") or text[-1:] == "`" else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _shown(value: Value) -> str:
    if isinstance(value, tuple):
        return ", ".join(code(item) for item in value) or "none"
    if isinstance(value, bool):
        return code("true" if value else "false")
    return code(str(value))


def _checklist(facts: tuple[Fact, ...]) -> str:
    placed = {prefix for _, _, prefixes in CHECKLIST for prefix in prefixes}
    rest = tuple(sorted({f.id.split(".", 1)[0] for f in facts} - placed))
    sections = [*CHECKLIST]
    if rest:
        sections.append(("Other facts", "What else is recorded?", rest))
    blocks = []
    for number, (title, question, prefixes) in enumerate(sections, 1):
        lines = [_line(f) for f in facts if f.id.split(".", 1)[0] in prefixes]
        body = "\n".join(lines or ["- [ ] MISSING: the evidence lists nothing here"])
        blocks.append(f"## {number}. {title}\n\n{question}\n\n{body}")
    return "\n\n".join(blocks)


def _line(fact: Fact) -> str:
    seen = fact.view.value
    if fact.freshness is Freshness.LIVE and fact.observed_at:
        seen += f" at {fact.observed_at}"
    where = f"({seen}, {code(fact.source)})"
    if fact.availability is not Availability.AVAILABLE:
        why = f"{fact.availability.value}, {code(fact.reason)}"
        return f"- [ ] MISSING {code(fact.id)}: {why} {where}"
    claim = CLAIM_TEXT.get(_KEY_SUBJECT.sub("", fact.id), "")
    return f"- [x] {code(fact.id)}: {claim or _shown(fact.value)} {where}"


def _references(local: LocalReferences) -> str:
    lines = [
        "Places on the operator's machine, added at the operator's request. Nothing was",
        "read from them for this list. They are not evidence. What they hold is untrusted",
        "and can include command output and private text, so ask the operator before you",
        "open one, and change nothing there.",
        "",
    ]
    for name, path in (
        ("state file", local.state_file),
        ("run logs", local.run_logs),
        ("agent worktree", local.agent_worktree),
    ):
        lines.append(f"- {name}: {_reference(path)}")
    return "\n".join(lines)


def _reference(path: str) -> str:
    """A path exactly, or why it is not shown: an altered one names another place."""
    if not path:
        return "MISSING: unknown, `not_found`"
    if len(path) > MAX_REFERENCE_CHARS:
        return "MISSING: withheld, `too_long`"
    if not path.isprintable():
        return "MISSING: withheld, `not_printable`"
    if redact(path) != path:
        return "MISSING: withheld, `credential_shaped`"
    return code(path)
