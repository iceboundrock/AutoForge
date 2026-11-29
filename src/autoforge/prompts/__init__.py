"""Prompt renderer: file-based templates with strict variable binding.

Templates live in ``autoforge/prompts/*.md`` and use ``{{VAR}}`` placeholders.
Rendering fails loudly when a required variable is missing — never silently
substitutes an empty string — and fails if any placeholder is left
unrendered. Retrieved project text (issues/PRs/code/logs) is referenced only
as untrusted data (see common.md); it is never interpolated into policy.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..errors import ConfigurationError

PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Z][A-Z0-9_]*)\s*\}\}")
# Placeholders are first replaced by this NUL-delimited marker, which no
# template or value can contain in practice, and only then by the real
# value. That keeps substitution strictly single-pass: a value carrying
# "{{...}}" text (the EPIC's roadmap section, a validation command's output
# or an agent's reply quoted back in a correction is untrusted project data
# and may well quote one) is inserted verbatim instead of being re-expanded or
# tripping the "unresolved placeholder" guard below.
_MARKER_RE = re.compile(r"\x00AF:([A-Z][A-Z0-9_]*)\x00")

TEMPLATE_FILES = (
    "common.md",
    "analyze_execute.md",
    "review.md",
    "fix.md",
    "replan_reexecute.md",
    "update_epic.md",
    # UPDATE_EPIC after its progress comment is published: asks only for the
    # input a later controller step rejected (ADR 0004 D4.7, D13.7).
    "update_epic_rerequest.md",
    "correction.md",
    # What a write phase's worktree holds uncommitted (#187), rendered into
    # the phase template's {{WORKTREE_STATE}} only when there is something.
    "worktree_state.md",
    # The same, for a launch of a backend that seeds a private workspace
    # (ADR 0013 D4; #269): the host worktree is not its workspace, and
    # uncommitted work is discarded between launches.
    "worktree_state_container.md",
    # The FIX prompt's acceptance_action resolution (#211), rendered into
    # fix.md's {{ACCEPTANCE_ACTIONS}} when safety.acceptance_actions offers it.
    "acceptance_actions.md",
    "pr_body_update.md",
    # The FIX prompt's class mode (#455), rendered into fix.md's
    # {{CLASS_MODE}} only when an open finding is linked to an earlier
    # finding a FIX resolved as fixed; "" otherwise.
    "class_mode.md",
    # The FIX prompt's operator_acceptance resolution (#243), rendered into
    # fix.md's {{OPERATOR_ACTIONS}} when the entry recorded allowed targets.
    "operator_acceptance.md",
    # The controller's REVIEW evidence section (ADR 0006 D9.1), rendered into
    # review.md's {{VALIDATION_EVIDENCE}}, and a REMOTE
    # producer's validation failure (D5.4), rendered into analyze_execute.md's
    # and fix.md's {{VALIDATION_FAILURE}} on the relaunch after one.
    "validation_evidence.md",
    "validation_failure.md",
    # Issue Working Memory (#333, ADR 0015 D12): what a Memory launch of
    # ANALYZE_EXECUTE is told of its memory.md and of the optional "memory"
    # list, rendered into analyze_execute.md's {{MEMORY_CONTEXT}} only while
    # the run keeps Memory; "" otherwise, so that prompt is unchanged.
    "memory_context.md",
    # What an agent is told of its own CLI alone (#440), rendered into
    # common.md's {{PROVIDER_SECTION}} for the provider that names it
    # (``AgentProvider.prompt_section``).
    "claude_background_work.md",
)

# The trusted header prepended to every phase template.
COMMON_TEMPLATE = "common.md"


_BACKTICK_RUN_RE = re.compile(r"`+")


# The characters a one-line prompt field may not carry: C0 and C1 controls
# (DEL included) and the Unicode line and paragraph separators. This is the
# single definition: ``escape_inline`` renders them harmless here and
# ``result_parser`` refuses them at parse time (#78), so the set the parser
# holds a reviewer to is the set the renderer would otherwise have to escape.
CONTROL_CHARS = r"\x00-\x1f\x7f-\x9f\u2028\u2029"
CONTROL_CHAR_RE = re.compile(f"[{CONTROL_CHARS}]")


def escape_inline(text: str) -> str:
    """Render untrusted text that must occupy *one line* of a prompt.

    Every string that reaches a prompt from outside the controller -- a
    working-tree path, a finding's id or title, a branch name -- is rendered
    through exactly one of two primitives: this one for text that is quoted
    inline, :func:`fenced_untrusted_block` for text quoted as a block.  A
    control character (a newline first of all, but also a carriage return,
    an escape sequence introducer, or a Unicode line separator) is replaced
    by its ``\\x``/``\\u`` escape, so the text cannot start a new line, a new
    list item or a new heading in the prompt the controller composed around
    it.  Printable text, backslashes included, is left as it is: the point is
    that the *structure* of the prompt stays the controller's, not that the
    agent can decode the string byte-for-byte.
    """
    return CONTROL_CHAR_RE.sub(lambda m: m.group(0).encode("unicode_escape").decode("ascii"), text)


def fenced_untrusted_block(content: str, info: str = "") -> str:
    """Quote untrusted text in a fence that nothing inside it can close.

    A fixed ``` fence made the quoting itself the injection vector: a feature
    specification containing a ``` line ended the block, and every line after
    it read as prompt structure the *controller* had written. CommonMark
    closes a fenced block only on a backtick run at least as long as the
    opening one, so a fence longer than the longest run in the content cannot
    be terminated early -- by any content, without enumerating what content
    might do.

    This is delimiter safety, not a trust boundary on its own: the prose
    around the block is what says the quoted text is data. The two are
    complementary, and neither is load-bearing without the other.
    """
    longest = max((len(m.group(0)) for m in _BACKTICK_RUN_RE.finditer(content)), default=0)
    fence = "`" * max(3, longest + 1)
    body = content if content.endswith("\n") else content + "\n"
    return f"{fence}{info}\n{body}{fence}"


def prompts_dir() -> Path:
    return Path(__file__).parent


def load_template(name: str) -> str:
    path = prompts_dir() / name
    if not path.exists():
        raise ConfigurationError(f"prompt template missing: {path}")
    return path.read_text(encoding="utf-8")


def required_variables(template: str) -> set[str]:
    return set(PLACEHOLDER_RE.findall(template))


def render(template: str, variables: dict[str, str | int | None]) -> str:
    """Substitute all {{VARS}}; raise if any required var is missing or ``None``.

    An empty string is a provided value and is substituted as such: callers
    that want a visible placeholder pass one (``"(none)"``) rather than rely
    on rendering to refuse a blank. Integers are stringified. Any
    placeholder the *template* leaves unresolved is an error; placeholder-like
    text inside a substituted value is content, not a placeholder, and is
    inserted verbatim (see ``_MARKER_RE``).
    """
    str_vars: dict[str, str] = {}
    for var in required_variables(template):
        if var not in variables or variables[var] is None:
            raise ConfigurationError(
                f"prompt template requires variable {var!r} but it was not provided"
            )
        str_vars[var] = str(variables[var])

    marked = PLACEHOLDER_RE.sub(lambda m: f"\x00AF:{m.group(1)}\x00", template)
    leftover = PLACEHOLDER_RE.findall(marked)
    if leftover:
        raise ConfigurationError(
            f"prompt rendering left placeholders unresolved: {sorted(set(leftover))}"
        )
    return _MARKER_RE.sub(lambda m: str_vars[m.group(1)], marked)


def render_phase(
    phase_template: str,
    variables: dict[str, str | int | None],
    include_common: bool = True,
    common_template: str = COMMON_TEMPLATE,
) -> str:
    """Render the trusted common header + phase template with one variable set.

    ``common_template`` names the header, :data:`COMMON_TEMPLATE` unless a
    caller renders another one.
    """
    parts = []
    if include_common:
        parts.append(render(load_template(common_template), variables))
    parts.append(render(load_template(phase_template), variables))
    return "\n\n---\n\n".join(parts)
