# The feature map pilot

- **Status:** a pilot for #578 (IL-D5 of EPIC #573), written at `main`
  `15839b29` (protocol 25). It is repository tooling only: it changes no
  controller code, configuration key, state field, protocol number,
  prompt, gate, CI job or default.
- **Files:** `tests/feature_map.toml` (the map),
  `tests/feature_map.py` (the drift check, briefs and suggestions),
  `tests/test_feature_map.py` (what holds both).
- **Builds on:** [ADR 0010](adr/0010-fast-feedback-and-full-validation-evidence.md)
  and its coverage mapping, `tests/fast_targets.py`, which it reuses and
  does not replace.

## Why

Someone changing a workflow such as `resume` has to find, across a
1.1 MB `engine.py`, a 165 KB `cli.py`, 132 test modules and documents of
over 200 KB, which invariants the workflow keeps, where it starts, and
which tests and documents say so. Today that knowledge exists only as
prose spread across `docs/` and as the module-level mapping of ADR 0010,
which says which test modules a path is likely to break, not what the
workflow promises. The pilot tests whether a small file kept next to the
tests can carry that join, stay true as the code moves, and be handed to
an agent or a reviewer whole.

## What the map holds

Five workflows an operator sees: `FM-RESUME`, `FM-UNBLOCK`,
`FM-CANDIDATE-VALIDATION`, `FM-REVIEW-CERTIFICATE` and `FM-INLINE-REVIEW`.
Each `[[feature]]` has exactly these keys:

| Key | Holds | What the check resolves it against |
|---|---|---|
| `id` | `FM-<WORDS>`, never renamed or reused | the other IDs and `retired` |
| `title`, `intent` | one line each, the operator's view | nothing: bounded text |
| `invariants` | what must keep holding, each naming its source | nothing: bounded text |
| `entrypoints` | `cli:<subcommand>` or `py:<module>:<qualified name>` | `autoforge`'s parser; the syntax tree of a dotted `autoforge` or `tests` module |
| `code` | repository paths | the file exists inside the repository |
| `tests` | `tests/test_<x>.py::<test>` (or `::<Class>::<test>`) | a plain `def`, or one in a test class, that pytest collects as far as the module's text says ("Evidence and limits") |
| `docs` | `<path>` or `<path>#<heading text>` | the file, and a heading of that exact text outside code fences |

TOML was chosen over a Python mapping like `fast_targets.COVERAGE`
because the map is meant to be read by people and agents more often than
by code, and `tomllib` is in the standard library. It lives under
`tests/` because, like `fast_targets.py`, it is tooling the suite holds
true, not something the package ships (`MANIFEST.in` prunes `tests/`).

## The existing mapping, and what is reused

ADR 0010 D9's mapping in `tests/fast_targets.py`, as it stands at
`15839b29`:

- **What it maps:** every file under `src/autoforge/` and every helper
  module under `tests/` to test modules, either `FULL` (13 of its 107 entries,
  such as `engine.py` and the prompt templates), the scripted loop plus a
  feature's modules, or a feature's modules alone. A test module maps to
  itself, and every path adds the test modules that import its module.
- **Its granularity:** test modules, never single tests; paths, never
  workflows; no intent, invariant or document.
- **What holds it:** `tests/test_fast_targets.py` fails on a file with no
  entry or an entry naming what does not exist, and keeps `make test-fast`
  out of every gate.

The feature map adds the workflow, its invariants, single tests and
document headings, and leaves the mapping as it is. It reuses it in two
places:

- **Suggestions** carry the FAST selection for the same paths, computed by
  `fast_targets.choose` with an import scan cached while no test module
  changes, over files first found inside the repository; a test compares it with `fast_targets.select` path by path.
- **The drift check** flags a feature's code path whose FAST selection
  holds none of the feature's test modules: one of the two maps is then
  wrong about where a regression in that workflow shows first. A `FULL`
  path never disagrees.

## Drift

`uv run python -m tests.feature_map check` lists every disagreement with
the repository: an ID out of shape, repeated or reused from `retired`; a
code, document, test or entrypoint file that does not exist or is outside
the repository, by its spelling or because a symbolic link anywhere on its
path leads out (such a file is never read; a link to another place in the
repository is fine); a test module, mapped or not, that is outside in
the same way, since the FAST import scan reads them all; a heading that
is not there; a test that is not defined, is parametrized by ID, is
something pytest does not collect (a class where a function belongs or
the reverse, a fixture, a class with a constructor), or is in a module
whose every test the default options deselect (`test_live_pi.py`); an
entrypoint that does not resolve; a brief over its bound; the FAST
disagreement above.
`tests/test_feature_map.py` runs it, so the full suite fails while the map
has drifted, the way `test_fast_targets.py` fails on an unmapped module.

A check without a base cannot see an ID that was renamed, dropped or
brought back. `check --base main` reads the map at the merge base and
holds each list to its own rule: a feature there must still be a feature
or be `retired`, and an ID `retired` there must still be `retired`, so it
can never name a second workflow. Like FAST's selection,
that comparison is base-bound (ADR 0010 D10), so it is the author's and
the reviewer's command, not part of the suite.

## Bounded context

`uv run python -m tests.feature_map context FM-RESUME` prints a feature's
brief: intent, invariants, entrypoints, code, tests and documents in
Markdown, closed by a line saying the map is not authority. The parser
bounds the file (64 KiB), the features (16), each list (6 to 10 items)
and each string (300 characters). Those alone allow a brief far over
4,000 characters, so `context` holds each brief to that limit itself: over
it, the command prints no brief, names the feature and its size, and
exits 1. The drift check refuses the same brief. The five briefs are now
1,467 to 2,911 characters, the whole map 11.6 KB. What a brief points into
is the source, not a summary of it: the agent still reads the tests and
the headings it names.

## Test-selection suggestions

`uv run python -m tests.feature_map suggest [PATH ...]` (or `--base main`
for what changed, read as `make test-fast` reads it) names the features
the paths touch (as code, a document or a test module), their mapped
tests, the FAST selection for the same paths, and the mapped tests that
selection leaves out. For `tests/test_unblock.py` and
`src/autoforge/certificate.py` it names `FM-UNBLOCK` and
`FM-REVIEW-CERTIFICATE`, 15 tests, FAST's 6 of 132 modules, and the 4
`test_cli.py` tests of `FM-UNBLOCK` that the FAST selection does not hold.

It runs nothing. Where FAST selects the full suite (for a change to
`engine.py` or to a document, say), the suggestion says so and adds nothing to
run beside it. It never offers its tests in place of FAST's selection,
and neither replaces the full suite.

Every command refuses a map file that is missing or that a symbolic link
takes outside the repository. When one takes a test module outside, no
test module is scanned and there is no FAST selection: `check` lists each
such file as drift, and `suggest` names them, suggests nothing and exits 1,
rather than offer a selection made from the rest.

## What the map never does

The issue's second criterion asks that the pilot preserve the controller's
authority, the sandbox, credential isolation, exact-candidate and FULL
evidence, the review certificate, the journal and recovery, and the
required CI. It touches none of them, and one test holds the boundary:

- no file under `src/autoforge/` (the engine, the prompt templates, the
  providers), no workflow under `.github/workflows/` and no Makefile
  recipe names the map or its tool, so it cannot decide a phase, a gate,
  a check or what an agent is shown;
- a suggestion and a brief are repository text an agent may read like any
  other file, quoted evidence and never policy; an agent that relays a
  suggestion relays a claim (ADR 0010 D3);
- its only effect on a gate is the drift test, which can fail the suite
  and can never pass, skip or narrow anything else.

## Evidence and limits

- **Measured here:** the drift check takes about 3 seconds in the suite
  on the host this was written on, most of it the FAST import scan; the
  whole of `test_feature_map.py` about 11, pytest's start-up included. The
  briefs' sizes are above.
- **Invariants are prose.** The check proves that each named test,
  entrypoint and heading exists, not that the tests assert the
  invariants listed beside them or that the list is complete. That
  remains review's job.
- **A test is judged from its module's text,** never collected: the
  module is parsed, not imported. The check reads the last `def` or
  `class` of that name in the module's or the class's own body, refuses
  an `async def` (the suite has no plugin to run one), the `fixture` and
  `property` decorators, a constructor in the class and
  `__test__ = False`. It does not see what only an import shows: a
  constructor or a test inherited from a base class, a decorator under
  another name, a name reassigned or deleted later, a definition under an
  `if`, a module-level skip, or what a marker or a `conftest.py` hook
  deselects. An inherited test or one under an `if` is refused though
  pytest collects it; the others pass though it may not.
- **The test lists are a selection,** the tests to read first, not
  coverage. A workflow's other tests stay in the full suite.
- **Upkeep:** renaming a mapped test or rewording a mapped heading fails
  the suite until the map follows. That is the drift detection; its
  cost is a line per rename.
- **Unmeasured:** whether agents or reviewers use the briefs, and whether
  they shorten a change or a review. Nothing records their use.
- **Not read for this pilot:** #545 and #331, which the issue names for a
  reusable feature-map contract. This map's shape is local to this
  repository and binds neither; coordinating it with them, and any change
  that would let the controller show a brief to an agent (a prompt
  change, coordinated with #23), is later work.
