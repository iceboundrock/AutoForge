# Lint rules

Read this before adding a `noqa` or a `type: ignore`, catching `Exception`,
or changing the ruff or mypy configuration in `pyproject.toml`. A diagnostic
of these rules names its rule; the rule's section below is its reference.

## Why these rules exist

#574's audit (finding F7) found 10 of the 12 `noqa` comments in `src`
naming rules ruff did not select (`BLE001` ×5, `S603` ×3, `PLW1509`,
`ANN202`), and `tests` held 7 more. Each one tells a reader the rule is
enforced and that this line is the reasoned exception, which was untrue.
Five `type: ignore` comments in `src` suppressed nothing either. Agents
write most of this repository and copy the nearest example, so a
suppression that looks enforced gets copied as a convention.

The rules below make a suppression mean what it says. They use the tools
the repository already runs (ruff, mypy, pytest); there is no second
linter. They ban no comment and no API: a broad `except` stays legal where
its reason is written next to it, and every reason comment that was there
before is kept, as the `noqa` reason or as a plain comment.

A case of what they catch: `test_the_issue_worktree_is_reused_across_phases_as_the_agent_left_it`
in `tests/test_engine.py` wrapped its REVIEW step in `except Exception: pass`.
The step had failed before launching anything (the test had set a PR head
the origin did not hold), so the test's assertion about the REVIEW launch's
worktree read the earlier ANALYZE_EXECUTE launch and passed without testing
it. `BLE001` rejected the catch; the fixed test drives a real REVIEW launch
and expects its typed failure.

## How a diagnostic leads here

- **Ruff** prints the code and a one-line message
  (`BLE001 Do not catch blind exception`). `ruff rule BLE001` explains the
  generic rule; the code's section below says why this repository selects
  it, the fix it expects, and the bypass it refuses.
- **mypy** prints `Unused "type: ignore" comment [unused-ignore]`: see
  [`unused-ignore`](#unused-ignore).
- **The repository's own rules** (`AF-LINT-1` to `AF-LINT-4`) fail
  `tests/test_lint_rules.py`. Each failure prints a file and line, the
  ID, a one-line reason, the fix, the forbidden bypass and the link to its
  section here. For a comment rule (`AF-LINT-1`, `AF-LINT-2`, `AF-LINT-4`)
  that is the source file and the comment's line. For the configuration
  rule (`AF-LINT-3`) it is `pyproject.toml` and the line that writes the
  offending key (`select = ...`, a `[tool.ruff.lint.per-file-ignores]` or
  `[[tool.mypy.overrides]]` header); when the key is missing or not found
  there, the header of its table; when the table itself is missing, line 1.

## The rules

### `BLE001`

A blind `except`: `except Exception`, `except BaseException`, or either in
a tuple, without re-raising.

- **Why here.** The controller fails explicitly and prefers typed errors
  (`src/autoforge/errors.py`). A broad catch also catches a programming
  error, an `AttributeError` or a `TypeError`, and turns it into an
  ordinary outcome (a `None`, a failed row, a dropped callback), so a
  defect looks like a normal case.
- **Fix.** Catch what the call documents it raises. `parse_pr_url`
  raises `ConfigurationError` for every malformed URL, so
  `replan_txn._identity` catches that and nothing else. Where every
  failure must be contained by design (a doctor row that reports a spawn
  failure, a progress sink that may never raise, a finalizer, the SDK
  helper's last word), keep the broad catch and give its reason:
  `except Exception:  # noqa: BLE001 - a failing hook is dropped, never the drain`.
- **Not.** A reason that restates the rule (`- broad catch`); a blanket
  `# noqa`; an `except:` (`E722` fails it); catching a wide base class of
  the package's own to dodge the rule where the call raises one subclass.

### `PLW1509`

`preexec_fn` passed to a process launch.

- **Why here.** The controller has threads running when it starts a
  process (the executor's pipe drains, the progress heartbeat). A
  `preexec_fn` runs in the child between `fork` and `exec`, where a lock
  another thread held at the fork stays held forever. #575's boundary test
  keeps every launch inside `executor*.py`; it does not look at what a
  launch passes.
- **Fix.** Avoid it (`start_new_session=True`, `process_group=`, an
  environment variable). The executor's one use runs only foreign calls it
  prepared before the fork, and says so in its `noqa` reason.
- **Not.** A `noqa` without that reason; moving the hook into a wrapper
  the rule cannot see.

### `RUF100`

A `noqa` that suppresses nothing: its code is not selected, or nothing on
the line raises it.

- **Why here.** This is F7 itself. An inert `noqa` claims an enforcement
  that does not exist and is copied as one.
- **Fix.** Delete the directive. If it carried a reason worth keeping
  (`argv list, no shell`), keep that as a plain comment.
- **Not.** `# noqa: RUF100`, alone or beside other codes
  ([`AF-LINT-4`](#af-lint-4)); selecting a rule only so that an old
  directive becomes live. A rule is selected for its own reason (see
  "Changing the rule set").

### `PGH004`

A blanket `# noqa`, or a `noqa` written so that ruff reads no code.

- **Why here.** A blanket directive suppresses every rule on its line,
  `RUF100` and `BLE001` included, and hides each rule added later.
- **Fix.** Name the code: `# noqa: E402`.
- **Not.** A file-level exemption instead ([`AF-LINT-2`](#af-lint-2)).

### `PGH003`

A blanket `# type: ignore`, with no error code.

- **Why here.** It suppresses every type error on the line, including ones
  a later change introduces.
- **Fix.** Name the code mypy reports: `# type: ignore[assignment]`. Better,
  fix the type.
- **Not.** `# type: ignore` on a line of its own ([`AF-LINT-2`](#af-lint-2)).

### `unused-ignore`

mypy's report of a `type: ignore` that suppresses nothing, on with
`warn_unused_ignores = true`.

- **Why here.** The `type: ignore` counterpart of `RUF100`: five of them in
  `src` had outlived the errors they were written for.
- **Fix.** Delete it. CI's `static` job runs mypy once, on Linux, with
  `python_version = "3.11"` from `[tool.mypy]`; that run is the verdict.
- **Not.** `# type: ignore[unused-ignore]`, alone or beside other codes
  ([`AF-LINT-4`](#af-lint-4)); `disable_error_code`, an override, or
  `warn_unused_ignores = false` ([`AF-LINT-3`](#af-lint-3)).

### `AF-LINT-1`

A suppression of a behaviour rule without its reason: a `noqa` naming a
`B`, `BLE` or `PLW` code must continue ` - <reason>`.

- **Why here.** Those codes flag behaviour: a swallowed exception, a
  likely bug, a fork hook. The suppression claims the behaviour is
  intended, and only the reason lets a reviewer check that claim. A style
  code (`E402` after conftest's path set-up, `E731` for a one-line stand-in)
  explains itself and needs no reason.
- **Fix.** Change the code so the rule passes, or write
  `# noqa: BLE001 - <why the rule does not apply here>`. A coverage pragma
  may follow the reason on the same line.
- **Not.** A reason that restates the rule, or any bypass of
  [`AF-LINT-2`](#af-lint-2) and [`AF-LINT-3`](#af-lint-3).

### `AF-LINT-2`

A file-level or range exemption: any `# ruff:` directive, which covers
`# ruff: noqa` (with or without codes) and ruff's range suppression
`# ruff: disable[CODE]` ... `# ruff: enable[CODE]`; any `# flake8:`
directive; `# isort: skip_file` and `# isort: off`, which ruff honours for
its import-sorting rule; any `# mypy:` inline configuration; or a
`# type: ignore` on a line of its own (at the top of a module, mypy skips
the whole file).

A range with no `enable` runs to the end of the block it is written in, so
one written at the top of a module covers the whole file. The locked ruff
reports a range (`RUF100`) only when nothing in it fires:
`tests/test_lint_rules.py` shows a blind catch it lets through under an
open range and under a closed one. A closed range
is refused too: the repository's exceptions are scoped to one line, where
the code and its reason stand next to what they excuse. Both the `disable`
and the `enable` line are reported. `# isort: skip` (one import) and
`# isort: split` are not exemptions and stay legal.

- **Why here.** It exempts every line it covers from every later change,
  and no tool reports it again.
- **Fix.** Fix each finding, or suppress it on its own line with its code
  (and its reason, for a behaviour rule).
- **Not.** Moving the exemption into `pyproject.toml` ([`AF-LINT-3`](#af-lint-3)).

### `AF-LINT-3`

The lint configuration differs from its pin in `tests/test_lint_rules.py`:
`[tool.ruff]` holds a key other than `target-version`, `line-length` and
`lint`; `[tool.ruff.lint]` holds anything but `select`; `select` is not the
pinned list; or `[tool.mypy]` lacks `warn_unused_ignores = true` or holds
`overrides`, `ignore_errors`, `disable_error_code` or `exclude`.

- **Why here.** An ignore list, an exclusion or a dropped code disables a
  rule for many files at once, away from the code it lets through, where a
  reviewer of that code does not see it.
- **Fix.** Suppress the one finding on its line. To change the rule set,
  change the pin and this guide in the same PR, which is the review
  decision.
- **Not.** `ignore`, `extend-ignore`, `per-file-ignores`, `exclude`,
  `extend-exclude`, a mypy override.

### `AF-LINT-4`

A suppression of the unused-suppression check: a `noqa` naming `RUF100`,
or a `type: ignore[...]` naming `unused-ignore`, alone or beside other
codes.

- **Why here.** `RUF100` and `unused-ignore` are what make a suppression
  suppress something. Named on the line, they silence the report that the
  other codes there are inert: the locked ruff accepts
  `x = 1  # noqa: S603, RUF100` (without `RUF100` it reports the inert
  `S603`), and the locked mypy accepts
  `x: int = 1  # type: ignore[assignment, unused-ignore]`.
- **Fix.** Delete the codes that suppress nothing, then the check's own
  code. mypy's documented use of `unused-ignore`, an ignore needed on one
  Python version only, does not arise: CI's mypy run is one version
  (see [`unused-ignore`](#unused-ignore)).
- **Not.** A range or file exemption of the check ([`AF-LINT-2`](#af-lint-2));
  dropping `RUF100` from `select` or `warn_unused_ignores`
  ([`AF-LINT-3`](#af-lint-3)).

## What is not selected, and why

- **`S602`, `S605` (`shell=True`, `os.system`).** #575 already refuses
  both, and every launch outside the executor, in
  `tests/test_module_boundaries.py`. A second check of the same rule would
  be a second place to keep in step.
- **`S603`.** It flags every argv launch as possibly untrusted input,
  whatever the argv: 142 findings in `tests` alone, none of them a defect.
  The executor's three former `noqa: S603` comments keep their reason,
  `argv list, no shell`, as plain comments.
- **`ANN202`, `N802`.** The repository holds neither annotation coverage of
  private functions nor naming by lint (mypy runs non-strict). Their three
  former `noqa` reasons stay as plain comments.

## Changing the rule set

A rule is added for a defect class seen in this repository, not because a
`noqa` already names it. Its existing findings are fixed or each given a
reasoned `noqa` in the same PR: there is no baseline file and no bulk
`--add-noqa`, so the tree's baseline is that every suppression in it is
deliberate and, for a behaviour rule, explained. The PR adds golden cases
to `tests/test_lint_rules.py` (planted code the configuration rejects, and
its fixed form it accepts), and updates the pin and this guide.

Retiring a rule goes through #594's policy lifecycle (ADR 0016 D7), never
through an ignore list.

## Limits

- A reason is text. Nothing checks that it is true; review does.
- `BLE001` sees `Exception` and `BaseException`. A catch of a wide class
  of the package's own (`AutoForgeError`) where one subclass is meant is
  not seen.
- mypy runs on `src` only (`mypy src`), so an unused `type: ignore` under
  `tests` is not reported. `PGH003` covers both.
- `AF-LINT-1`, `AF-LINT-2` and `AF-LINT-4` read the comments of `src/` and
  `tests/` with `tokenize`; a directive spelled inside a string is not one,
  and other directories are not read. `AF-LINT-2` refuses every `# ruff:`,
  `# flake8:` and `# mypy:` directive, not only the forms listed, so a
  later directive of those tools is refused until the rule is changed.
  A prose comment that writes one of those prefixes is refused with them.
- The golden cases run ruff and mypy from the test environment, the
  versions `uv.lock` pins. An upgrade that renames a code or changes what a
  rule sees fails them, which is their purpose.
