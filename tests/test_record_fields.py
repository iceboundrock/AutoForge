"""The one set of field checks behind every persisted record's loader (#576; audit F9)."""

from __future__ import annotations

import ast

import pytest

from autoforge import auto_recovery, delivered_result, effects, evidence, record_fields
from autoforge.errors import StateError
from tests import module_boundaries as mb


@pytest.mark.parametrize(
    ("check", "said"),
    [
        (lambda: record_fields.exact([], ("a",), "it"), "it must be an object, got list"),
        (lambda: record_fields.exact({"a": 1, "b": 2}, ("a",), "it"), r"unknown key\(s\) \['b'\]"),
        (lambda: record_fields.exact({}, ("a",), "it", ("b",)), r"it is missing key\(s\) \['a'\]"),
        (lambda: record_fields.string(None, "it", 3), "it must be a string, got NoneType"),
        (lambda: record_fields.string("four", "it", 3), "it is 4 characters, over its bound of 3"),
        (lambda: record_fields.integer(True, "it"), "it must be an integer, got bool"),
        (lambda: record_fields.integer(1.0, "it"), "it must be an integer, got float"),
        (lambda: record_fields.integer(-1, "it"), "it must be >= 0, got -1"),
        (lambda: record_fields.integer(9, "it", 1, 8), r"it must be in \[1, 8\], got 9"),
        (lambda: record_fields.boolean(1, "it"), "it must be a boolean, got int"),
    ],
)
def test_a_field_of_another_shape_is_refused_by_name(check, said):
    with pytest.raises(StateError, match=said):
        check()


def test_a_field_of_its_shape_is_returned_as_it_is():
    raw = {"a": 1, "b": 2}
    assert record_fields.exact(raw, iter(("a",)), "it", ("b",)) is raw
    assert record_fields.string("abc", "it", 3) == "abc"
    assert record_fields.integer(8, "it", 1, 8) == 8
    assert record_fields.boolean(False, "it") is False


def test_a_refusal_hides_the_lookup_that_revealed_it():
    with pytest.raises(StateError) as refused:
        try:
            {}["missing"]
        except KeyError:
            record_fields.fail("it", "names nothing")
    assert refused.value.__suppress_context__ and refused.value.__cause__ is None


@pytest.mark.parametrize("module", [auto_recovery, delivered_result])
def test_a_refusal_is_raised_where_it_is_made(module):
    """The two loaders whose ``_fail`` returned its error: a check that called it and
    left out ``raise`` accepted the record. Calling it is now refusing."""
    args = ("it", "is wrong") if module is auto_recovery else ("it is wrong",)
    with pytest.raises(StateError, match="^state field '.*': it is wrong$"):
        module._fail(*args)


def test_no_loader_keeps_its_own_copy():
    """A module that names a refusal ``_fail`` gives it no way to return, and takes
    the plain checks from ``record_fields``."""
    assert effects._int is evidence._int is record_fields.integer
    assert effects._str is evidence._str is record_fields.string
    returning = [
        module.at(node.lineno)
        for module in mb.Package()
        for node in module.tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_fail"
        and (node.returns is None or ast.unparse(node.returns) != "NoReturn")
    ]
    assert returning == []
