"""#456: the REVIEW prompt says what a finding asks for on a recurring failure
class and on an acceptance criterion that has no bound as worded.

Both sections change what a finding asks for, never whether it is raised:
these tests pin that the template carries both, that the rendered REVIEW
prompt shows them, and that neither relaxes the classification rules.
"""

from __future__ import annotations

import autoforge
from autoforge import prompts
from autoforge.state import Phase

RECURRING = "## A recurring failure class"
UNBOUNDED = "## An acceptance criterion with no bound"


def _section(text: str, heading: str) -> str:
    """The body of a ``## `` section, up to the next one."""
    assert text.count(heading + "\n") == 1, heading
    return text.split(heading + "\n", 1)[1].split("\n## ", 1)[0]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_review_template_has_both_sections_in_order():
    text = prompts.load_template("review.md")
    headings = [line for line in text.splitlines() if line.startswith("## ")]
    fix_round = headings.index("## The last FIX round's resolutions")
    # Both follow the section on the last FIX round's claims they qualify,
    # and come before the comment layout and the schema.
    assert headings[fix_round + 1 : fix_round + 3] == [RECURRING, UNBOUNDED]
    assert headings.index("## The review comment the controller posts") > fix_round + 2


def test_the_last_fix_round_section_points_to_the_recurring_class():
    text = prompts.load_template("review.md")
    body = _flat(_section(text, "## The last FIX round's resolutions"))
    assert "a `fixed` claim that the code does not bear out" in body
    assert "is a recurring class (see below)" in body


def test_a_recurring_class_asks_for_a_change_of_mechanism():
    body = _flat(_section(prompts.load_template("review.md"), RECURRING))
    for phrase in (
        "another instance of an earlier finding whose `fixed` commit addressed only that instance",
        "in its `same_root_cause_as`",
        "Its `required_resolution` asks for a change of mechanism that removes the class, "
        "not for another regression for this example.",
        "A regression test may accompany the new mechanism; it does not replace it.",
        # It changes the demand, never whether the finding is raised.
        "never whether it is raised",
        "the classification and severity rules above are unchanged",
        "a real defect stays a finding",
    ):
        assert phrase in body, phrase


def test_an_unbounded_criterion_is_named_with_a_bounded_reading():
    body = _flat(_section(prompts.load_template("review.md"), UNBOUNDED))
    for phrase in (
        "When an acceptance criterion cannot be decided or bounded as worded",
        "Say so in `spec`",
        "state the bounded reading you would accept",
        "so that a human can decide",
        "Say so in the finding about that criterion: set its `criterion`",
        "Do not file further instances of the same unbounded demand",
        # The bounded reading itself is still enforced, and the section is
        # not a way out of a hard criterion.
        "An instance that falls inside the bounded reading you stated is a real defect",
        "never a way to set a hard criterion aside",
        "the classification and severity rules above are unchanged",
    ):
        assert phrase in body, phrase


def test_the_schema_spec_field_asks_for_the_bounded_reading():
    text = prompts.load_template("review.md")
    schema = text.split("## CONTROL_RESULT schema (exact)", 1)[1]
    spec_line = next(line for line in schema.splitlines() if '"spec":' in line)
    assert "Name any criterion with no bound as worded" in spec_line
    assert "the bounded reading you would accept" in spec_line


def test_the_rendered_review_prompt_shows_both_sections(engine):
    from tests.conftest import PR, SHA_A

    engine.state.phase = Phase.REVIEW
    engine.state.current_pr_url = PR
    engine.state.current_head_sha = SHA_A
    engine.state.current_base_ref = "main"
    rendered = engine.render_prompt_for(Phase.REVIEW)
    assert rendered.startswith(
        f"# AutoForge controller instructions (trusted): {autoforge.__prompt_version__}\n"
    )
    assert RECURRING + "\n" in rendered and UNBOUNDED + "\n" in rendered
    assert "{{" not in _section(rendered, RECURRING) + _section(rendered, UNBOUNDED)


def test_the_prompt_label_moved_with_the_review_change():
    assert autoforge.__prompt_version__ == "v22"
