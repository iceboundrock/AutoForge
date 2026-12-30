# Architecture and antipattern audit at `fdee87e` (#574)

- **Status:** written on 2026-11-30 for #574 (IL-D1 of EPIC #573). It
  changes no code, configuration, state field, protocol number, prompt or
  default. Its findings are evidence and proposals. Its answer to ADR 0016
  D10 is a recommendation; choosing between incremental decomposition and a
  re-implementation stays the maintainer's.
- **Decided since (2026-11-30).** The maintainer's
  [decision record](https://github.com/iceboundrock/AutoForge/pull/625#issuecomment-7295548787)
  settles what this audit leaves open: D10 incremental and seam-first, a
  protocol 23 baseline, Issue Working Memory removed, F14's agent
  `failure` routed to `BLOCKED`, and F17's dormant container backend
  retired. It approves the decisions only; none of them is implemented
  here. The rest of this document is unchanged evidence at the pin, so §7
  still lists F14 and F17 as open, as they were at `fdee87e`. ADR 0016
  §8 (2026-12-04, #626) records these decisions in the ADR, with
  composition rather than permanent mixins for #576 part A, and corrects
  its §1.2 and D10 figures from §3, as F3's remedy left to the
  maintainer.
- **Removed since (2026-12-02).** #630 removed the #318 evaluation
  harness (`tests/evaluation.py`, `tests/evaluation_fixture.py`, their
  tests and `docs/evaluation-protocol.md`). §4.2's K2 row no longer cites
  `test_a_crash_after_a_landed_effect_repeats_nothing_and_recovers` of
  `tests/test_evaluation_fixture.py`; its other three tests still hold
  K2, by a landed write on the fake GitHub and by a real SIGKILL. The
  other mentions of the harness (G2's example and the characterization
  baseline in §4.5, and F6's `shell=True` scan) are evidence at the pin
  and are to be read at `d367a14`, the last commit that holds it. With
  that scan gone, no test scans for `shell=True` at all, which widens
  F6's gap until R3 lands.
- **Removed since (2026-12-03).** #637 implemented two of the decisions
  above (R4): the state file is protocol 23, a baseline that reads its own
  label alone and migrates nothing, and Issue Working Memory is removed
  (`memory*.py`, the `memory` configuration, the `issue_memory` state
  field, the prompt section and their tests). The mentions of either
  below (§2.3's "Memory never decides" boundary, the two Memory-off
  failures of §2.4's run, the protocol-12 migration in §4.4's "A state
  file of another protocol" row, §5.2's migration chain, and every
  figure that counts those modules, branches or tests) are evidence at
  the pin and are to be read at `4bcda83`, the last commit that holds
  them. An older run's file is now refused by its label, which
  `tests/test_protocol_compat.py::test_an_older_label_is_refused_as_an_older_autoforges_and_left_unchanged`
  holds, and "Upgrading to protocol 23" in `docs/usage.md` is the
  operator's procedure.
- **Removed since (2026-12-03).** #628 implemented the F17 decision:
  `sandbox_container.py`, `container_measure.py`, `container_auth.py`
  (with every adapter's `credential_routes()`), `source_staging.py`,
  `seed_pack.py`, the `sandbox.container` configuration and their tests
  are removed. The lifecycle seam, the git input and the candidate
  source stay, because bwrap runs through them and they write persisted
  records. F17's "Where", and every figure that counts those modules or
  tests, are evidence at the pin and are to be read at `e9310f9`, the
  last commit that holds them.
- **Enforced since (2026-12-06).** #575 implemented R3 and the checks the
  maintainer's decision added to it: `tests/test_module_boundaries.py`
  holds the dependency directions and the engine's importers, the process
  boundary, provider flags and names, a ratchet on `ControllerEngine` and
  the listed function-local imports, and `tests/test_offline_guards.py`
  holds F2's offline guard by behaviour. F6's and F8's "Safeguard today",
  §2.3's "nothing for the engine (F6)", the note above that no test scans
  for `shell=True`, and §8's row of four unenforced rules are evidence at
  the pin. F8's two code moves and the rest of R2 are not done: they stay
  with #576. `docs/agent-guides/architecture.md` ("What the tests hold")
  lists the rules and what they cannot see.
- **Enforced since (2026-12-18).** #577 implemented R7 both ways: of
  F7's inert codes it selects `BLE001` and `PLW1509`, deletes the
  `S603`, `ANN202` and `N802` directives (their reasons stay as plain
  comments), and selects `RUF100`, `PGH003`, `PGH004` and mypy's
  `warn_unused_ignores`, so a suppression that suppresses nothing fails.
  `S602` and `S605` are not selected, since #575's process boundary
  already refuses `shell=True` and `os.system`. `tests/test_lint_rules.py`
  pins the configuration and holds the repository's own rules on
  suppressions; `docs/agent-guides/lint-rules.md` gives each rule's
  reason, fix and forbidden bypass. F7's "Where" and "Safeguard today" and
  §8's row of inert `noqa` comments are evidence at the pin.
- **Seamed since (2026-12-23).** #576 did the rest of R2 and most of R5,
  with no phase moved. R2: `git_remote`, `lifecycle_journal`,
  `candidate_source` and a `crash_point` hook are constructor arguments;
  the tests that replaced `_persist_effect`, `_complete_analyze`,
  `_complete_fix`, `_complete_review`, `_save_plan` and `_save` use the
  named points of `crash_points.py` or the public `save`; and
  `tests/test_engine_seams.py` is F2's negative test for the 14 patched
  names other than the two offline guards. §8's script reads 30 files, 68
  members and 160 references there, 63 of them patches, against 41, 76, 405
  and 139 just before. No clock is injected: the one a test replaced went
  with Memory. The 34 private members still patched are pinned in that
  file. F8: `config_file_placement_problem` is in `config_placement.py`, so
  `doctor` no longer imports the engine. `config` still imports `providers`
  inside two functions: validating profiles in a step each caller of the
  loader must remember would let one act on a configuration nobody
  checked. R5: `record_fields.py` holds the field checks `effects` and
  `evidence` had copied and the one refusal of all four loaders, which
  raises instead of returning; `redaction.bounded_redacted` replaces five
  copies, and F10's hypothesis was right for `scheduler_stop`, which
  repeated a token used as a duplicate field name; a value the scheduler's
  readers quote is redacted before it is cut too (`redaction.quoted`); its
  own fsync policy is gone (F11). `sandbox`'s bound stays unredacted, as its
  docstring says its makers redact.
- **Pin:** `main` at `fdee87e`. Its `src/` and `tests/` are byte-identical
  to `17c0d54`, where ADR 0016 §1.2 and the comments on #574 measured, so
  the figures here compare with theirs directly.
- **Method:** AST and `grep` measurement of `src/` and `tests/`, a reading
  of the code paths named, and one run of the default suite with branch
  coverage (§2.4). Appendix A gives the commands. No agent CLI, model or
  GitHub write was used, and no run state was read.
- **Labels.** Each finding is *Confirmed* (the code was read, and the
  behaviour is shown by a test or by a reading that leaves no doubt) or a
  *Hypothesis* (inferred, not reproduced). *Severity* is *High* when the
  finding can cost a safety property or makes a planned change unsafe to
  carry out, *Medium* when it raises the cost or the likelihood of a later
  defect without losing a property today, and *Low* for hygiene.
  *Recurrence* is how likely the pattern is to be copied: agents write most
  of this repository and copy the nearest example.

`tests/test_architecture_audit.py` keeps every test this document names
existing, and every finding labelled.
- **Removed since (2026-12-30).** #682 removed the bwrap outer sandbox:
  its modules, the lifecycle seam, the candidate source, `doctor`'s
  sandbox rows, CI's `sandbox` job and their tests. The mentions of them
  below (§2.3's "Outer sandbox behind one seam" boundary, §3's import and
  coverage figures, the engine's injected `candidate_source`) are evidence
  at the pin and are to be read at `74ef889d`, a commit that holds them.

## 1. Conclusions

1. **D10: incremental decomposition, after a seam-first step; not a
   re-implementation.** The suite exercises the engine well (93.3% of its
   statements, §2.4), but it is not an oracle a re-implementation can be
   held to unchanged. 45 of the 63 test files that drive the engine reach a
   private member or patch a name in `autoforge.engine`'s namespace, and
   the crash-window tests, which are the suite's evidence for ADR 0004's
   ordering and for recovery, inject their faults by patching 38 private
   method names that no public seam replaces (§3). Under a re-implementation
   those tests fail and have to be rewritten together with the code they
   check, which is when an oracle is needed most, and the 16 module-level
   patches go silent instead of failing. Under incremental moves they keep
   working only while each move keeps the patched call routed through the
   engine.
2. **The first bounded remediations are tests and seams, not code
   motion** (R1, R2, §7): characterization tests at public seams for the
   gaps of §4, starting with the transition check, then named public seams
   for the faults the crash tests inject, and for each module-level patch
   of `autoforge.engine` a test that fails when the path it stands in for
   stops reaching it. They are what makes #576 part A's moves checkable.
3. **The safety kernel is well held by tests, often through the engine's
   internals, with one real hole** (§4). Every external effect has a
   crash-and-resume test, and mutations of the effect ordering and of the
   merge checkpoint fail tests. But the check that refuses an illegal
   transition can be deleted at 11 of the engine's 13 apply sites with the
   whole suite green (F20, proven by mutation). A re-implementation that
   sets the phase directly would pass every test. That gap is the first
   thing to close, before any code moves.
4. **Most of the persisted state is controller-only** (§5.1): 38 of
   `AutoForgeState`'s 63 top-level fields record what git and GitHub cannot
   show, and 8 more are on GitHub only as markers the controller cannot
   authenticate. A smaller state can drop at most 17 fields without new
   verification machinery.
5. **The protocol baseline cut (#576 part B) removes 39% of `state.py`**
   (§5.2), but needs an explicit "older protocol" refusal class it does not
   have today, and a choice between baseline 22 and 23 that Issue Working
   Memory's removal decides.
6. **Several rules of `AGENTS.md` hold today only because nobody broke
   them** (F6): nothing enforces them. They are the cheapest prevention
   available.

## 2. Inventory

### 2.1 Size and shape

| Measure at the pin | Value |
|---|---|
| Modules in `src/autoforge` | 82, 112,827 lines of Python |
| `engine.py` | 22,851 lines; `ControllerEngine` 20,852 lines (`engine.py:1991-22842`) |
| `ControllerEngine` members | 489 methods (488 distinct names), 48 public names; median method 25 lines; 17 over 150 lines, holding 4,308 lines |
| Largest methods | `_invoke_phase` 717 lines (`engine.py:17305`), `_apply_fix` 391 (`engine.py:19963`), `_route_bound_pr` 294, `_complete_review` 293, `_complete_fix_plan` 272, `_verify_pr_for_merge` 263, `__init__` 242 |
| Other modules over 3,000 lines | `providers.py` 4,712, `cli.py` 3,898, `effects.py` 3,888, `github.py` 3,754, `state.py` 3,416 |
| Tests | 134 `tests/test_*.py` files, 6,625 test functions, 18,488 collected tests; 206,363 lines under `tests/` |
| Prompt templates | 18 files, 16,920 words; `replan_reexecute.md` 3,491 words, `review.md` 3,485, `fix.md` 2,813, `common.md` 1,132 (in every launch) |
| Prose an agent is pointed at | `docs/agent-guides/` 135,826 words; `docs/adr/` 243,220 words (with ADR 0016) |

### 2.2 The module graph

The engine imports 53 of the 81 other modules and is imported by six:
`cli`, `doctor`, `doctor_sandbox`, `epic_commands`, `scheduler` and
`worker`. The modules most depended on are `errors` (68 importers),
`redaction` (38), `validation` (25), `executor` (21) and `transitions` (18).

The top-level import graph has no cycle. Ten function-local imports, in
seven modules, close six cycles, the largest of 26 modules. Each is
commented as deliberate, and each says something about where a concern
lives:

- `config` imports `providers` inside six functions
  (`config.py:107, 940, 952, 966, 995, 1092`) to validate a profile against
  the provider registry, while `providers` imports `config`. So the
  foundation layer depends on the adapters, and that edge alone puts 26
  modules in one strongly connected component.
- `doctor` imports `config_file_placement_problem` from the engine
  (`doctor.py:309`, defined at `engine.py:1873`): a configuration check that
  lives in the engine.
- `worker` imports `print_step_outcome` from the CLI (`worker.py:289`).
- `errors` imports `validation` (`errors.py:518`), and `sandbox_bwrap`
  imports `executor` (three times).

### 2.3 Boundaries and what already enforces them

| Boundary | Where it lives | Enforced by |
|---|---|---|
| State I/O only in `state.py` | `state.py`, `safefs.py` | `tests/test_state_root.py::test_production_never_reads_or_writes_state_by_pathname_outside_state_py` |
| Typed external effects (ADR 0004) | `effects.py`, `effect_ops.py`, `claims.py` | the effect and crash-window tests of §4 |
| Launch: no CLI flag outside the adapters | `providers.py`, `executor.py`, `executor_duplex.py` | `tests/test_executor_duplex.py::test_module_knows_no_encoding_provider_or_workflow`; nothing for the engine (F6) |
| Outer sandbox behind one seam | `sandbox_backend.py`, `sandbox_bwrap.py` | `tests/test_sandbox_backend.py::test_only_the_seam_imports_the_bwrap_backend`, `tests/test_sandbox.py::test_the_sandbox_modules_know_no_workflow` |
| SDK isolation | `claude_sdk.py`, `sdk_helpers/` | `tests/test_claude_sdk.py::test_the_controller_never_imports_the_sdk_or_the_helper` |
| Stop classification read only by sinks | `stop_classification.py` | `tests/test_stop_classification.py::test_only_the_sinks_and_the_cli_import_the_classification`, `tests/test_stop_classification.py::test_the_engine_only_names_codes_and_never_reads_a_route` |
| Memory never decides | `memory*.py` | `tests/test_memory_handoff.py::test_no_module_that_decides_imports_memory_and_its_importers_are_known` |
| Read-only modules write nothing | `epic_graph`, `review_provenance`, `recovery_package`, the scheduler's reads | `tests/test_epic_graph.py::test_the_graph_module_calls_no_github_write`, `tests/test_review_provenance.py::test_the_module_reads_github_and_never_writes`, `tests/test_recovery_package.py::test_the_package_module_reads_nothing_and_decides_nothing` |
| LOCAL mode stays removed | everywhere | `tests/test_local_removal.py::test_no_module_imports_a_deleted_module` and its neighbours |
| Credentials out of the agent's environment | `child_env.py`, `providers.py` | §4 |
| Template variables never missing | `prompts.py`, `prompts/` | `tests/test_prompts.py::test_missing_required_variable_fails` |

Lint is ruff with `E`, `F`, `I`, `UP` and `B` (`pyproject.toml:92`); mypy
runs with `strict = false` and no `check_untyped_defs`. In practice 3,864
of 3,908 functions are fully annotated, and 12 `type: ignore` comments
remain in `src`.

### 2.4 The characterization baseline: the suite with branch coverage

One run of the default suite (`-m 'not live'`) at the pin, on six
pytest-xdist workers, with `coverage` 7.6.10 through `pytest-cov` 6.0.0
added to the run only (not to the lock). Host: an Apple Silicon Mac,
macOS (Darwin 24.6.0), CPython 3.14.10 (the repository's
`.python-version`), git 2.50.1. 13 min 36 s of wall time.

| | Value |
|---|---|
| Selected / passed / skipped / failed | 18,488 / 17,990 / 496 / 2 |
| Package | 93% of 44,940 statements (2,882 missed); 15,876 branches, 1,626 missed, 1,230 partial |
| `engine.py` | 93.3% of 7,979 statements (467 missed); 2,950 branches, 264 missed, 254 partial |
| Effect and state kernel | `effects.py` 95%, `effect_ops.py` 93%, `state.py` 97%, `replan_txn.py` 95%, `transitions.py` 95%, `claims.py` 98%, `certificate.py` 99%, `child_env.py` 98%, `locking.py` 87% |
| Lowest | `source_staging.py` 28.5%, `sandbox_bwrap.py` 48.2%, `container_measure.py` 69.4%, `executor.py` 78.4%, `safefs.py` 83.5% |

The 496 skips are Linux-only tests (the outer sandbox, `/proc`, mount
namespaces), so the lowest figures above understate what CI's Linux jobs
cover. The two failures are both parametrizations of
`tests/test_memory_handoff.py::test_a_memory_off_run_renders_and_saves_what_the_release_before_did_but_its_label`.
They fail the same way without coverage and on a clean export of the pin,
and `main`'s CI passed at `fdee87e`: the golden prompt renders a different
commit SHA on this host. That is a host sensitivity of one golden file, not
a defect of the pin.

The engine's missed statements are concentrated where the crash and
takeover paths are: `_apply_fix` (18), `_operator_bind` (14),
`_supersede_source` (14), `_complete_analyze` (13), `_plan_takeover` (12),
`_reconcile_analyze_entry` (10), `_complete_takeover`, `_bind_published_pr`,
`_complete_review`, `_apply_replan` and `_complete_replan` (9 each). Three
engine functions never run: `check_template_files`, a nested `flag` and
`_replan_base_moved_text`.

Coverage shows what runs, not what is asserted; §4 is the map of what a
test would catch.

## 3. The engine's tests as an oracle (ADR 0016 D10)

ADR 0016 §1.2 and D10 counted "24 of 134 test files reference 76 private
engine members, 383 times" and "6 module-level `autoforge.engine.*` names
patched". Its own regex,
`grep -rlE '(engine|eng|self\.engine)\._[a-z_]+' tests`, matches **42**
`tests/test_*.py` files, not 24; the 383 references are right. An AST
reading that recognizes a bounded set of receivers (fixed names,
parameters annotated `ControllerEngine`, and names assigned from a
recognized engine factory; it follows no other alias, so references
through other receiver names are missed) and string-target patches
(`monkeypatch.setattr(eng, "_x", ...)`) finds more (Appendix A gives the
script and its definitions):

| Measure | ADR 0016 | At the pin |
|---|---|---|
| Test files reaching a private engine member | 24 | 42, plus `tests/conftest.py` |
| Distinct private members reached | 76 | 89 |
| References | 383 | 448 (217 calls, 154 patches, 77 reads) |
| `autoforge.engine` module names patched | 6 | 16 |

`_save` is a class-level alias of the public `save` (`engine.py:4339`) and
accounts for 150 of the 448 references; it is a rename, not coupling.

Each private name was then classified by hand, by what its tests need.
The classification is a reading, not recorded per name, and not a
measurement a later tree can repeat (§8):

| Class | Names | References | What it means for a refactor |
|---|---|---|---|
| **B**: the behaviour is reachable through a public entry point (`step`, `render_prompt_for`, `plan_step`, `save`) with the existing fakes | 20 | 188 (38 without `_save`) | rewritable as behaviour tests |
| **F**: a fault seam: the test patches the member to crash, spy or race at one point | 45 | 204 | 7 names (42 references) have a public seam today (`ControllerEngine(runner=, github=, sleep=)`, `FakeGitHub` errors, patching `save_state`); **38 names (162 references) have none** |
| **I**: internal: a helper whose unit test moves with it to a new module | 24 | 56 | moves with the code |

The F class is what decides D10. Its largest members are `_persist_effect`
(58 references: a crash after an effect stage is durable, or a human write
between stages), `_complete_analyze` and `_complete_fix` (14 each: a crash
after the launch and checks, before completion), `_runner` (18) and
`_gate_producer` (8). About 22 of the 38 unseamed names are a crash or a
power loss at a named completion or journal point; 5 are spies; 5 inject a
collaborator or a clock (`_git_remote`, `_lifecycle_journal`,
`_candidate_source`, `_export_dir`, `_memory_clock`).

The 16 module-level patches are a separate hazard. A patch of
`autoforge.engine.X` reaches only code that looks `X` up in the engine
module's namespace. Moved to a module that imports `X` itself, that code
escapes the patch silently: nothing fails. Among the 16 are the autouse
offline guard on `GitRemote` and `GitTransport` (`tests/conftest.py:2462`),
which fails any push to a network remote, and the autouse stand-in for the
sandbox probe, `probe_sandbox` (`tests/conftest.py:2716`).

What each option would break:

- **Incremental moves that keep the names on the engine as delegates**
  break nothing that calls or reads (294 references). 31 files patch a
  private member or a module name; each breaks only when a moved call site
  stops going through `self._x` or `autoforge.engine.X`, loudly for an
  instance patch and silently for a module patch.
- **A re-implementation with different internals** breaks 45 files
  directly. Through conftest's three private references (`_git_remote`
  through `connect_origin` and `attach_origin`; `_configured_validation`
  and `_save` through `certify_review`) it reaches 6 more: 51 of the 63
  engine-driving files. 18 engine-driving files hold no private reference
  and no module patch, and roughly 57% of the engine-driving test functions
  already use only public entry points and conftest's public fakes (an
  estimate from two AST walks).

**Recommendation for D10.** The evidence does not support a
re-implementation held to the unchanged suite: the suite is not unchanged
under it, and the part that would change is the evidence for crash safety.
Incremental decomposition is viable, provided the gaps of §4 are closed
at public seams first (R1) and the seams come next (R2):
`git_remote=` as a constructor parameter, which frees conftest; the effect
journal's persist callback (`effects.drive` already takes one,
`engine.py:22561`) as the crash hook for effect stages; a named crash point
for the completion and journal points; collaborator injection for the
lifecycle journal, the candidate source and the clock; `_save` renamed to
`save` in the tests; and module-level patches moved to the module that owns
the name. After that, a method that moves out of `ControllerEngine` takes
its fault seam with it, and the suite tells.

## 4. Safety invariants, crash windows, effect ordering and recovery

This section maps each rule to where it is enforced and to the tests that
would fail if it broke. *Public* means the test drives `step`, `run`,
`unblock`, `unblock_preview` or the CLI, possibly after seeding a state
with `save()`; *private* means it calls or patches a private engine member.
*Held* was judged from the test's assertions; *(M)* marks a verdict proven
by a mutation of the code on a copy of the pin (§4.6).

### 4.1 Safety invariants

| Rule | Enforced at | Tests that hold it | Verdict |
|---|---|---|---|
| A dry run launches no agent and writes nothing to git or GitHub | `step` returns `plan_step()` before anything else (`engine.py:6116`, `_step_once` at 6801) | `tests/test_engine.py::test_dry_run_is_side_effect_free`, `tests/test_engine.py::test_k4_dry_run_touches_no_github_at_all`, `tests/test_replan.py::test_t3_a_dry_run_from_replan_reexecute_neither_writes_nor_invokes`, `tests/test_cli.py::test_run_dry_run_writes_nothing`, `tests/test_unblock.py::test_unblock_dry_run_reads_github_and_writes_nothing`; public | Held; a dry run over a journaled plan, a journaled takeover or a pending audit holds by structure only (G7) |
| Agents never merge | `MERGE` is not an agent phase (`transitions.py:99`) and has no template | `tests/test_prompts.py::test_merge_is_never_delegated_to_an_agent`, `tests/test_engine.py::test_merge_when_explicitly_enabled_is_done_by_controller`; public | Held |
| `MERGE` needs `safety.allow_merge` and `--allow-merge` | `merge_gate_open` (`engine.py:12680`), `_check_merge_gate` | `tests/test_engine.py::test_merge_phase_requires_both_gates`, `tests/test_engine.py::test_run_with_gate_closed_in_config_holds_despite_flag`, `tests/test_config.py::test_safety_gate_opens_from_safety_allow_merge_only`, `tests/test_epic_commands.py::test_with_the_merge_gate_open_no_worker_merges_or_writes_the_epic`; public | Held |
| Never push to or delete the default branch | `git_transport.py:844`, the push operation's conflict, `_merged_branch_refusal` | `tests/test_git_transport.py::test_the_default_branch_is_refused_before_any_process`, `tests/test_effects.py::test_push_to_the_default_branch_is_a_conflict`, `tests/test_merge_branch.py::test_the_base_branch_is_never_deleted`; unit and public | Held in part: no `step` test derives a branch equal to the default branch (G9) |
| State advances only on a validated `CONTROL_RESULT` and a read-back | `result_parser.py`, `_invoke_phase`, `_verify_and_apply` | `tests/test_engine.py::test_malformed_result_triggers_one_correction`, `tests/test_engine.py::test_review_invariant_mismatch_rejected`, `tests/test_engine.py::test_every_remote_agent_phase_reconciles_with_github_before_launching`, `tests/test_engine.py::test_a_pi_claim_github_does_not_back_fails_as_a_scripted_one_does`; public | Held |
| An illegal transition fails explicitly | `LEGAL_EDGES` (`transitions.py:105`), `validate_transition` at 13 engine sites | `tests/test_transitions.py::test_every_phase_pair_matches_the_declared_topology`, `tests/test_integration.py::test_a_decision_outside_the_topology_is_refused_before_it_is_applied`, `tests/test_unblock.py::test_unblock_goes_through_validate_transition` | **Gap at 11 of 13 sites (M)** (F20) |
| `BLOCKED` when recovery cannot decide | `_block` (`engine.py:12688`) | `tests/test_engine.py::test_recovery_ambiguous_blocks`, `tests/test_engine.py::test_conclusive_read_failure_via_resume_blocks_without_retry`; public | Held |
| No credential reaches an agent's environment | `child_env.py` (`forbidden_env_entry`, `isolated_overrides`, the preflight) | `tests/test_child_env.py::test_the_child_environment_carries_no_operator_credential_route`, `tests/test_child_env.py::test_a_netrc_entry_for_github_refuses_the_launch`, `tests/test_integration.py::test_every_remote_launch_gets_no_credential_route_and_its_read_context`, `tests/test_integration.py::test_an_all_pi_run_gets_the_same_isolation_in_every_child`; public | Held |
| The operator's checkout moving during a launch blocks | `_checkout_drift`, `_invoke_phase_anchored` (`engine.py:3621-3637`) | `tests/test_engine.py::test_a_commit_to_the_operators_checkout_during_the_agent_run_blocks`, `tests/test_engine.py::test_a_branch_switch_in_the_operators_checkout_during_the_agent_run_blocks`; public | Held for ANALYZE_EXECUTE; the other agent phases go through the same wrapper (a hypothesis) with no test of their own (G4) |
| Secrets are never logged | `redaction.py`, the run log's sink, stop reasons | `tests/test_engine.py::test_run_logs_are_redacted_and_structured`, `tests/test_engine.py::test_block_reason_quoting_gh_output_is_redacted_before_persistence`, `tests/test_cli.py::test_dry_run_redacts_secrets`, `tests/test_cli.py::test_unblock_output_is_redacted`; public | Held |
| Runtime state stays untracked | `.gitignore` | `tests/test_gitignore.py::test_gitignore_excludes_runtime_dir_wholesale` | Held |
| One controller per git common dir | `ControllerLock`, `locked`, `_execution_lock` | `tests/test_engine_locking.py::test_locked_fails_when_another_controller_holds_the_lock`, `tests/test_engine_locking.py::test_engine_in_a_linked_worktree_shares_the_lock`, `tests/test_cli.py::test_resume_executes_the_state_seen_under_the_lock_not_a_pre_lock_snapshot`; public | Held |
| State writes are atomic | `state.save_state` | `tests/test_state.py::test_save_load_atomic`, `tests/test_state.py::test_save_state_fsyncs_the_directory_entry_after_the_rename` | Held |

### 4.2 Crash windows of each external effect

Effects go through `effect_ops.drive` (`effect_ops.py:149`); each stage is
saved by `_persist_effect` (`engine.py:22538`). Every kind has a unit test
that saves the attempt before the write and a crash-after-write test
(`tests/test_effects.py::test_success_saves_the_attempt_before_the_write`,
`tests/test_effects.py::test_a_crash_after_the_write_before_the_save_resumes_without_a_second_write`,
parametrized over K2 to K9, and their K1 counterparts). At the engine level:

| Effect | Engine-level crash-and-resume tests | Injected at | Verdict |
|---|---|---|---|
| K1 push | `tests/test_engine.py::test_fix_crash_window_resumes_from_the_journal_and_writes_each_effect_once`, `tests/test_partial_fix.py::test_a_crash_after_the_push_reconciles_it_once_as_the_controllers` | `_persist_effect` | Held; private |
| K2 implementation PR | `tests/test_engine.py::test_analyze_a_crash_after_a_landed_pr_gh_prints_otherwise_resumes_without_side_effects`, `tests/test_engine.py::test_analyze_pr_create_that_never_landed_is_sent_again_by_the_next_process`, `tests/test_epic_recovery.py::test_a_worker_killed_after_opening_its_pr_adopts_it_on_resume` | fake GitHub; a real SIGKILL | Held; public |
| K3 adopt PR | `tests/test_engine.py::test_analyze_adoption_crash_after_the_write_before_its_save_is_reconciled_without_a_second_edit` | `_persist_effect` | Held; private |
| K4 review comment | `tests/test_engine.py::test_k4_create_landed_save_lost_completes_as_an_uninterrupted_round`, `tests/test_engine.py::test_k4_intent_saved_and_write_never_issued_posts_once_without_a_relaunch`, `tests/test_engine.py::test_k4_crash_before_the_plan_is_saved_relaunches_the_reviewer_and_posts_once` | fake GitHub; `_persist_effect`; `_apply_review` | Held; partly public |
| K5, K6 follow-up issue and append | the FIX crash matrix above, six windows | `_persist_effect` | Held; private only |
| K7 replacement PR | `tests/test_replan.py::test_a_create_that_landed_before_a_crash_is_observed_not_repeated`, `tests/test_replan.py::test_a_crash_after_the_plan_is_saved_publishes_on_resume_without_the_agent` | fake GitHub; `_persist_effect` | Held |
| K8 progress comment | `tests/test_engine.py::test_k8_crash_after_the_write_before_the_save_is_observed_without_a_second_post`, `tests/test_engine.py::test_k8_crash_before_the_intent_is_saved_relaunches_and_posts_once` | fake GitHub; `_save_update_epic_context` | Held |
| K9 acceptance comment | `tests/test_engine.py::test_fix_acceptance_comment_write_that_never_landed_is_sent_again` | fake GitHub | Held in part: "landed, save lost" only at unit level (G6) |
| K10 operator comment (verified, never sent) | `tests/test_integration.py::test_operator_notes_survive_a_restart_at_every_window` | `_persist_effect`, `_record_operator_outcomes` | Held; private only |
| K11 takeover | `tests/test_unblock.py::test_k11_after_a_crash_mid_write_reads_back_before_sending_again`, `tests/test_unblock.py::test_k11_sends_a_write_that_did_not_land_once_more` | a seeded journal | Held; public |
| K12 PR body | `tests/test_pr_body_update.py::test_every_crash_window_completes_from_the_journal_with_one_write_and_no_fixer` | `_persist_effect` | Held; private |
| K13 recovery audit | `tests/test_auto_recovery.py::test_an_audit_that_landed_before_a_crash_is_adopted_never_posted_twice`, `tests/test_auto_recovery.py::test_a_crash_after_the_decision_spends_the_allowance` | fake GitHub; `_log_recovery_decision` | Held |

Writes outside the effect journal:

| Write | Checkpoint | Tests | Verdict |
|---|---|---|---|
| `merge_pr` (`engine.py:14009`) | none; GitHub reports the PR merged, and `counted_merged_prs` counts it once | `tests/test_merge_certificate.py::test_a_crash_after_the_merge_call_is_recovered_and_counted_once`, `tests/test_engine.py::test_merge_recovery_after_crash_counts_once` | Held; public |
| `delete_branch_ref` (`engine.py:14510`) | a save immediately before | `tests/test_merge_branch.py::test_a_crash_between_the_checkpoint_and_the_deletion_never_sends_it`, `tests/test_merge_branch.py::test_a_crash_after_the_deletion_neither_merges_nor_deletes_again` | Held (M) |
| `disable_auto_merge` (`engine.py:14423`) | none; repeating it is harmless | `tests/test_engine.py::test_merge_head_moved_after_write_with_auto_merge_armed_disarms_then_reviews` | Held in part: no crash test (G8) |
| The EPIC roadmap section (`engine.py:22827`) | completion context; a body that already has the section is not rewritten | `tests/test_engine.py::test_update_epic_crash_after_the_write_does_not_double_apply` | Held |
| Replan close, receipt and reopen | `replan_txn` stages | `tests/test_replan.py::test_w6_crash_after_intent_but_before_the_close_landed`, `tests/test_replan.py::test_w7_crash_after_the_close_landed_adopts_it_without_closing_again`, `tests/test_replan.py::test_r11f1_a_close_that_lost_its_receipt_to_a_crash_is_never_repeated`, `tests/test_replan.py::test_f2_a_crash_after_the_reopen_lands_resumes_into_the_undo` | Held; public with a seeded journal |

### 4.3 The order of each effect (ADR 0004 D4)

| Step | Tests | Verdict |
|---|---|---|
| The plan is saved before any write | `tests/test_engine.py::test_analyze_crash_after_the_plan_save_completes_from_the_journal` | Held; private crash point |
| `attempted` is saved before the write | `tests/test_effects.py::test_success_saves_the_attempt_before_the_write` | Held (M) |
| A landed write is reconciled before anything is sent again | `tests/test_effects.py::test_a_landed_write_whose_reply_and_read_back_are_lost_is_reconciled_next`, `tests/test_effects.py::test_an_exhausted_bound_is_a_conflict_naming_the_manual_step` | Held |
| The entry observation fences the launch | `tests/test_engine.py::test_analyze_branch_pushed_by_someone_else_during_the_run_blocks`, `tests/test_engine.py::test_k4_a_round_comment_posted_by_someone_else_between_intent_and_write_blocks` | Held |
| Records are sent in plan order; the phase completes from its context | `tests/test_pr_body_update.py::test_a_mixed_fix_replaces_the_description_before_it_pushes_anything`, `tests/test_pr_body_update.py::test_every_crash_window_completes_from_the_journal_with_one_write_and_no_fixer` | Held |

### 4.4 Recovery

| Behaviour | Tests | Verdict |
|---|---|---|
| Resume in each phase | §4.2; `tests/test_review_certificate.py::test_a_restart_in_ready_for_merge_holds_an_applicable_certificate`, `tests/test_merge_certificate.py::test_a_restart_with_a_valid_certificate_merges`, `tests/test_engine.py::test_fix_reuse_with_an_empty_plan_completes_after_a_crash_without_a_launch` | Held, except INITIALIZING, which only reads (G10), and FIX between the fixer's return and its plan save (G5, a hypothesis that no test covers it) |
| Every `unblock` target | `tests/test_unblock.py::test_unblock_without_any_pr_lets_analyze_execute_launch`, `tests/test_unblock.py::test_unblock_open_pr_whose_head_moved_reenters_review_and_carries_findings`, `tests/test_unblock.py::test_unblock_open_pr_at_reviewed_head_with_open_findings_reenters_fix`, `tests/test_unblock.py::test_unblock_open_pr_at_clean_reviewed_revision_reenters_ready_for_merge`, `tests/test_unblock.py::test_unblock_merged_and_counted_pr_reenters_update_epic`, `tests/test_unblock.py::test_every_unblock_target_is_a_legal_operator_edge` | Held; public with a seeded state |
| Automatic recovery's allowlist (#434) | `tests/test_auto_recovery.py::test_only_the_allowlist_is_ever_relaunched`, `tests/test_auto_recovery.py::test_hard_runtime_exhaustion_and_a_loop_kill_are_never_repeated`, `tests/test_auto_recovery.py::test_the_step_budget_and_the_invocation_bound_are_never_exceeded` | Held; public |
| A result delivered before a failed end (#479) | `tests/test_delivered_result.py::test_a_reply_delivered_before_a_failed_end_is_accepted_and_the_step_goes_on`, `tests/test_delivered_result.py::test_a_reply_without_its_proof_is_never_accepted_and_the_step_stops_safely`, `tests/test_delivered_result.py::test_a_kept_review_is_posted_once_after_a_restart_and_the_reviewer_not_run_again` | Held; its seven restart windows patch `_verify_and_apply` (G3) |
| Replan transaction | `tests/test_replan.py::test_w8_crash_after_supersede_before_activation`, `tests/test_replan.py::test_f2_a_corrupt_journal_blocks_on_resume_instead_of_crashing` | Held; public with a seeded journal |
| A lock left by a dead process | `tests/test_lock_domains.py::test_sigkill_of_the_last_holder_releases_every_lock_and_leaves_nothing_to_clean` | Held; a real process |
| A state file of another protocol | `tests/test_protocol_compat.py::test_a_newer_label_is_refused_before_its_phase_and_fields_are_read`, `tests/test_state.py::test_a_protocol_12_file_loads_in_every_phase_and_is_relabelled_without_the_local_fields`, `tests/test_merge_certificate.py::test_a_legacy_state_in_each_phase_reaches_a_validated_certified_merge` | Held |
| Transient against conclusive failures; the step budget | `tests/test_engine.py::test_transient_read_failure_via_resume_consumes_one_attempt_each`, `tests/test_cli.py::test_resume_never_resets_the_step_budget` | Held |
| The certificate binds the exact HEAD, base and merge base, and a moved head voids it | `tests/test_certificate.py::test_the_candidate_commit_must_be_the_reviewed_head`, `tests/test_merge_certificate.py::test_each_certificate_requirement_failing_alone_blocks_naming_it`, `tests/test_engine.py::test_merge_head_moved_between_verification_and_write_goes_back_to_review`, `tests/test_merge_certificate.py::test_a_replan_replacement_inherits_no_certificate` | Held; public |

### 4.5 Gaps, most dangerous first

- **G1. The transition check at 11 of the engine's 13 apply sites** (F20).
- **G2. Crash windows held only through private patches:** the FIX matrix
  (K1, K5, K6), K3, K10, K12, and the "intent saved, never issued" windows
  of K4 and K8 (F1). A characterization test injects at public seams
  instead: `FakeGitHub.write_failures` with a landed write for "landed,
  save lost", as `tests/evaluation_fixture.py` already does, and a wrapper
  of the module-level `save_state` that raises on the first save whose
  persisted `effect_records` hold kind X at stage Y, which keys on
  persisted content rather than a method name.
- **G3. #479's kept-reply restart windows** all patch `_verify_and_apply`.
  The same `save_state` wrapper on the first save holding
  `delivered_reply` replaces it.
- **G4. Operator-checkout drift outside ANALYZE_EXECUTE.** Parametrize the
  drift tests over each agent phase.
- **G5. FIX crashing after the fixer commits and before its plan save**
  (a hypothesis that no test covers it): a `save_state` wrapper on the first
  save with FIX effect records; on restart the fixer is relaunched and
  nothing is pushed.
- **G6. K9 "landed, save lost" at the engine level.**
- **G7. A dry run over a journaled plan, a journaled K11 or a pending K13
  audit:** seed each state and assert that `step(dry_run=True)` leaves
  GitHub, the provider, the origin and the state file untouched.
- **G8. `disable_auto_merge` has no crash test** (low: repeating it is
  harmless).
- **G9. The default-branch refusal at the engine level.**
- **G10. No restart test in INITIALIZING** (low: it only reads).

The characterization baseline that already does not depend on the engine's
internals: `tests/test_evaluation_fixture.py` (the real engine through
`eng.run`, byte-identical across runs, its only private seam conftest's
`_git_remote`), `tests/test_recovery_evaluation.py`,
`tests/test_epic_recovery.py` (real SIGKILLs), `tests/test_scheduler.py`
and `tests/test_worker.py` (real worker processes), `tests/test_cli.py`,
`tests/test_merge_branch.py`, `tests/test_merge_certificate.py`, and in
`tests/test_engine.py` 283 of 633 test functions that reach nothing
private plus 255 that only seed a state with `save()`. A
re-implementation's first oracle is these, plus G1 to G7's tests written at
public seams.

### 4.6 Mutations run

Each mutation was applied to a copy of the pin, and the tests were run
against the copy.

| Mutation | Tests run | Failed on the mutant | Failed on the unmutated copy |
|---|---|---|---|
| M1: `validate_transition` replaced by `pass` at the 11 sites other than `_step_phase` (`engine.py:7200`) and `unblock` (`engine.py:9879`) | the whole default suite | 17 | the same 17 |
| M2: `effect_ops.drive` persists `attempted` after `op.issue` instead of before | `tests/test_effects.py`, `tests/test_engine.py` | 131 | 0 |
| M3: the checkpoint save before `delete_branch_ref` removed (`engine.py:14507`) | `tests/test_merge_branch.py`, `tests/test_engine.py`, `tests/test_merge_certificate.py` | 8, all in `tests/test_merge_branch.py` | 0 |

The copies were `git archive` exports run with the repository's virtual
environment and `PYTHONPATH` pointing at the copy. An export is not a git
checkout, so 15 tests that read the repository's own git state fail there
whatever the code (`tests/test_gitignore.py`,
`tests/test_live_pi_support.py` and two others), and the golden test of
§2.4 fails as it does on this host; those are the 17. So M1 fails no test:
the transition check at those 11 sites could be deleted with the suite
green. Subprocesses that import `autoforge` from the installed editable
package (the scheduler's workers) ran the unmutated code, which can only
hide a failure, not cause one.


## 5. Persisted state

### 5.1 What cannot be re-derived from git and GitHub (ADR 0016 §5.4)

`AutoForgeState` has 63 top-level fields (`state.py:684-973`). Each was
classed by whether git (local refs and objects) or GitHub (PRs, comments
and their markers, labels, issue state) could give it back:

| Class | Fields | Share |
|---|---|---|
| Derivable from git or GitHub (`epic_url`, `current_pr_url`, `current_branch`, `superseded_prs`, `merged_since_epic_update`, `counted_merged_prs`, `repository`) | 7 | 11% |
| On GitHub only as a marker the controller cannot authenticate (the review round and its binding, `reviewed_*`, the last review's result) | 8 | 13% |
| Controller-only fact | 38 | 60% |
| Cache, label or diagnostic (`mode`, the version labels, `block_reason`, `stop_code`, the pre-merge check cache, the timestamps) | 10 | 16% |

The second row is controller-only in practice. A review marker records the
round, the reviewed HEAD, base and merge base (`claims.py:579-597`), but
the operator, each of their controllers and an agent holding their
credential post as one GitHub login, so the controller cannot tell who
posted a comment (ADR 0004 D9.3). That is why REVIEW blocks on a round
comment it did not journal (D9.6, `review_provenance.py`'s docstring)
rather than adopting it. Re-deriving these fields would need an author
check that cannot exist under one login, so they stay.

The controller-only facts, by role:

1. **Identity and cursor:** `run_id`, `current_issue_url` (except in a
   scheduler namespace, where `binding.json` holds it), `phase`, `attempt`,
   `step_count`, `launch_seq`.
2. **Intent before an effect** (crash recovery): `effect_records` (all but
   `observed`, which GitHub shows after the fact), `entry_observation`,
   `completion_context`, `replan_transaction` (never re-derived,
   `replan_txn.py:635-638`), `auto_recovery` (without it the allowance
   refills, `state.py:1484-1486`), `delivered_reply`; outside the state
   file, the scheduler's `claim.json`.
3. **Evidence on the exact candidate:** `validation_records`,
   `validation_attempt`, `review_evidence`, `producer_validation_failure`,
   and `review_certificate`, which is built from these and the read-back
   comment (`certificate.py:15-19`) and may be re-issuable (a hypothesis).
4. **Loop content GitHub does not hold verifiably:** `open_findings`,
   `prior_findings`, `last_fix_resolutions` (FIX posts no resolution
   comment), `partial_fix`, `review_history` (the round cap and stagnation
   read it), and the pre-review snapshot `current_head_sha`,
   `current_base_ref`, `current_merge_base_sha` (GitHub keeps no history of
   ref values).
5. **Operator decisions and local gates:** `unblock_history` (read for the
   `--rereview` decision, `engine.py:1591-1620`), `validation_override_seq`,
   the `declined` and `stale` action outcomes, `config_fingerprint`,
   `sandbox_pin`.
6. **Bounds:** `execution_attempt`, `escalation_count`.
7. **Advisory:** `verification_failures`, `next_issue_rejections`,
   `issue_memory`.

Every nested schema of a controller-only field is itself controller-only.
Outside `state.json`: the run log's `events.jsonl` is never read back
(`runlog.py:5`); the sandbox lifecycle journal is not persisted at all
(`NO_JOURNAL`, `engine.py:3033-3039`); candidate receipts are
controller-only by design but dormant, since `launch_backend()` returns
bwrap only (`engine.py:1754-1761`).

**For a smaller persisted state:** without new verification machinery, at
most the 7 derivable and 10 cache fields (17, 27%) can go. A few more could
fold: `launch_label` always equals `launch_label_for(phase)` once the
baseline cut makes `agent_publishes` unreachable (`effects.py:598-604`),
and the `current_*` snapshot could live in `entry_observation`. The floor
is about half of today's fields, and it is set by crash recovery,
exact-candidate evidence and operator authority, which ADR 0016 D3 keeps.

### 5.2 The pre-baseline migration chain (#576 part B)

`state.py` carries protocol labels 1 to 22, `__protocol_version__ = "22"`
in a package still at `0.1.0a1.dev0`. The chain is not one block per
label. `from_dict` (`state.py:1007-1773`) runs a mode check, an if/elif
ladder per label (`state.py:1185-1376`), cumulative require-or-refuse gates
for each later field (`state.py:1378-1502`), cumulative transforms
(`state.py:1503-1636`) and the unknown-field check. Each label from 7 to 21
also refuses a file carrying a field its own label could not have written.

| Labels | Constant | Migrates or refuses |
|---|---|---|
| 1-5 | `_LEGACY_PROTOCOLS`; `LEGACY_JOURNAL_PROTOCOLS` (`replan_txn.py:916`) | refuses an in-flight replan journal (1-4), a clean review parked in the merge phases (1-3) and planted effect state; transforms the rest, including `launch_label=agent_publishes` |
| 6 | (never written) | refused as unknown |
| 7 | `_PRE_ACCEPTANCE_PROTOCOL` | adds K9 state |
| 8 | `_PRE_CONFIG_PROTOCOL` | no `config_fingerprint`: "not checked" |
| 9 | `_PRE_VALIDATION_PROTOCOL` | the evidence fields start empty |
| 10 | `_PRE_OPERATOR_PROTOCOL` | adds K10 state |
| 11 | `_PRE_PIN_PROTOCOL` | no `sandbox_pin`: "not checked" |
| 12 | `_PRE_LOCAL_REMOVAL_PROTOCOL` | drops the 12 empty LOCAL fields, refuses a non-empty one |
| 13 | `_PRE_TAKEOVER_PROTOCOL` | relabel; refuses a K11 record |
| 14 | `_PRE_PR_BODY_PROTOCOL` | adds K12 state |
| 15 | `_PRE_STOP_CODE_PROTOCOL` | `stop_code: ""` |
| 16 | `_PRE_PARTIAL_FIX_PROTOCOL` | `partial_fix`, and two keys of a FIX context |
| 17 | `_PRE_AUTO_RECOVERY_PROTOCOL` | `auto_recovery: {}` |
| 18 | `_PRE_DELIVERED_REPLY_PROTOCOL` | `delivered_reply: {}` |
| 19 | `_PRE_MEMORY_PROTOCOL` | `issue_memory: {}`, `launch_seq := step_count` |
| 20 | `_PRE_ROOT_CAUSE_PROTOCOL` | relabel; refuses findings with root-cause keys |
| 21 | `_PREVIOUS_PROTOCOL` | marks every `needs_fix` round `fix_resolutions_unknown` |

**What a cut removes.** 1,337 of `state.py`'s 3,417 lines (39%; 882 of
them code), replaced by perhaps 30 to 50: one label rule and one "every
field present" check. Also `replan_txn.py:846-998` (153 lines), and, if
`agent_publishes` becomes unreachable, about six engine branches and
`_adopt_legacy_progress` (`engine.py:22508-22537`). In the tests, about 102
test functions (2,515 lines), 176 lines of helpers in `tests/test_state.py`
and the 38 fixture files of `tests/fixtures/state_protocol_12/` (13,230
lines); about 19 refusal tests stay. The test figures come from a
name-and-literal heuristic.

**What must stay, and what the cut needs that does not exist.**

- `protocol_support` and its refusal plumbing (`state.py:563-653`,
  `provenance.py:209-220` and their callers in `ownership.py`,
  `run_namespace.py`, `epic_commands.py`, `stop_classification.py`).
- An **older-protocol class.** After a cut, labels 1 to 21 would classify
  as unknown (`state.py:595-598`) and be refused with "no AutoForge
  protocol has that label" (`state.py:640-643`), which is false for an old
  label. The cut needs a class whose refusal says an older AutoForge wrote
  the file and to finish or archive it with that version, leaving the file
  unchanged.
- The independent schema-1 records (`binding.json`, `claim.json`,
  `scheduler.json`, `stop-request`, the configuration fingerprint, the
  sandbox pin, evidence, the rebind journal) keep their own refusals; none
  has migration code.
- **Content migrations already wrote into files now labelled 22** (a
  migrated file is relabelled on its next save, `state.py:1518`). A cut that
  refuses only labels below 22 cannot remove `fix_resolutions_unknown`
  (`loop_guard.py:454-462`), `launch_label: agent_publishes`, an empty
  `config_fingerprint` or `sandbox_pin` (the upgrade path at
  `engine.py:2405-2406`), `review_history` entries without `resolutions`
  (`loop_guard.py:385-403`) or ownerless effect markers
  (`effects.py:1550-1560`).

So the cut has two coherent forms: **baseline 22**, keeping or explicitly
refusing that content, or **baseline 23**, refusing 22 as well, which makes
all of it unreachable at the cost of every run in flight. Removing Issue
Working Memory forces the second: dropping the `issue_memory` field is a
schema change, and a 22 file carrying it fails the unknown-field check
unless a drop-if-empty step is kept, as it was for LOCAL. Removing a field
without a protocol bump would turn every existing file into an unknown-field
corruption instead of an explicit older-protocol refusal.

**`launch_seq` and `MAX_LAUNCH_SEQ`.** #576 says they stay if Memory goes,
because `state.py`, `engine.py` and #622's receipt binding use them. At the
pin, `state.py` imports the bound (`state.py:67`), checks it on load and
migrates it, and the engine refuses a launch past it
(`engine.py:1735-1751`) and increments it on every launch, Memory or not
(`engine.py:17535`). The only readers of its value are Memory
(`engine.py:5063, 5075, 5099, 17950`) and its own overflow guard. ADR 0015
designs it as the `AttemptID` (`(RunID, launch_seq)`), and #622 is the
reason to keep it; nothing else in the code at the pin needs it. If Memory
goes, `MAX_LAUNCH_SEQ` must move out of `memory.py` (`memory.py:37`), or
`state.py`'s import keeps Memory alive.

## 6. Findings

Each finding: where, label, severity, recurrence, the safeguard that exists
today, the minimal remedy, how the remedy would be verified, and what it
must not become. Findings from §3 to §5 are restated here only by
reference.

### F1. Crash-window tests inject faults by private method name

- **Where:** §3's F class; `_persist_effect`, `_complete_analyze`,
  `_complete_fix`, `_complete_review`, `_save_plan`, `_begin_step` and 32
  more; `tests/conftest.py`'s `connect_origin` and `attach_origin` set
  `_git_remote`.
- **Label:** Confirmed. **Severity:** High: it makes #576 part A unsafe to
  check, since a moved method takes its crash test's meaning with it.
  **Recurrence:** High: every new crash test copies the pattern.
- **Safeguard today:** none beyond review; the tests fail loudly when a
  patched instance method disappears, not when its call site moves.
- **Remedy:** R2, with R1's public-seam crash tests.
- **Verified by:** each F-class test rewritten to the seam still fails when
  its fault point is removed from the production path (a mutation check by
  hand on a sample).
- **Non-goals:** rewriting crash tests as black-box tests; a generic
  fault-injection framework.

### F2. Module-level patches of `autoforge.engine` go silent when code moves

- **Where:** 16 names (§3), including the autouse offline guard
  (`tests/conftest.py:2462`) and the sandbox probe stand-in
  (`tests/conftest.py:2716`).
- **Label:** Confirmed (mechanism); no instance of a silent patch exists at
  the pin. **Severity:** High for the offline guard, which is a test-safety
  property (`tests/AGENTS.md`: never push to a real remote); Medium for the
  rest. **Recurrence:** High during #576 part A.
- **Safeguard today:** none.
- **Remedy:** part of R2. For each of the 16 names, a negative test that
  drives the path the patch stands in for through a public entry point and
  fails unless the patched double was reached: for the offline guard, a
  push to a network remote that must be refused by the guard, not merely
  not happen; for a spy or crash double, the double's own record of having
  been called. The offline guard moves to the transport module that
  performs the push, and every other patch to the module that owns the
  name once the code that looks it up has moved there. A check that each
  patched name is still *referenced* by `engine.py` is not this guard:
  `_git_transport` both annotates its return with `GitTransport` and
  constructs one, so moving the construction elsewhere keeps the name in
  `engine.py` while `monkeypatch.setattr(engine_module, "GitTransport",
  ...)` no longer intercepts it. Such a check catches only a name that
  leaves the module entirely and may be kept as a tripwire, never as the
  proof.
- **Verified by:** a mutation per patch: move the lookup the patch
  intercepts into another module while leaving another reference to the
  name in `engine.py` (the `GitTransport` case is the model); the patch's
  negative test fails.
- **Non-goals:** banning module patches.

### F3. ADR 0016's coupling figures understate the coupling

- **Where:** ADR 0016 §1.2 and D10; §3 above.
- **Label:** Confirmed. **Severity:** Medium: D10's reasoning leans on
  "limited patch coupling", and the patch coupling is not limited.
  **Recurrence:** Low.
- **Safeguard today:** none; the figure was lexical and labelled an order
  of magnitude.
- **Remedy:** cite this audit's figures when D10 is decided; correcting the
  ADR's table is the maintainer's call (it is an accepted record).
- **Verified by:** Appendix A's commands.
- **Non-goals:** amending ADR 0016 in this audit.

### F4. The engine concentrates unrelated concerns in a few methods

- **Where:** `_invoke_phase` (717 lines) carries the delivered-result
  acceptance (37 lines), Memory (24), correction (23), transient retries
  (18), the interaction broker (17), the sandbox (14) and the usage limit
  (11); `_apply_fix` is 391 lines. By topic, operator actions, `unblock` and
  takeover are 84 methods and 4,242 lines; FIX 35 and 2,039; the merge gate
  28 and 1,390; replan 25 and 1,368; REVIEW 19 and 1,227; the EPIC 31 and
  1,039. Subsystems ADR 0016 freezes or questions hold stop recovery (23
  methods, 859 lines), the sandbox lifecycle (21, 518), Memory (5, 145) and
  the scheduler (3, 45) inside the class.
- **Label:** Confirmed. **Severity:** Medium. **Recurrence:** High: a new
  concern goes into the largest method that already sees the data.
- **Safeguard today:** ADR 0016 D3's rule that new capabilities are modules
  the engine calls; nothing enforces it.
- **Remedy:** #576 part A, after R1 and R2: the operator/`unblock`
  cluster first (the largest, and the one with the most refusal paths,
  F14), then `_invoke_phase`'s launch concerns; plus a ratchet on the
  class's size (R3).
- **Verified by:** the unchanged suite after R1, and the ratchet.
- **Non-goals:** mixins as an end state; moving code without a seam.

### F5. Engine statements and branches no test runs

- **Where:** §2.4: 467 statements and 264 branches, concentrated in the
  takeover, replan-supersede and FIX-apply paths; three functions never
  run.
- **Label:** Confirmed. **Severity:** Medium: these are recovery paths.
  **Recurrence:** Low.
- **Safeguard today:** the suite's behavioural tests of the same methods.
- **Remedy:** part of R1: characterization tests through `step` and
  `unblock` for the missed paths of `_operator_bind`, `_supersede_source`,
  `_plan_takeover` and `_complete_takeover` before part A moves them;
  delete `_replan_base_moved_text` and the nested `flag` if unreachable.
- **Verified by:** the coverage run of Appendix A.
- **Non-goals:** a coverage gate.

### F6. Rules of `AGENTS.md` that nothing enforces

- **Where:** "Do not use `os.system()`" and no `shell=True`; subprocess
  only through the executor; no CLI flag or provider knowledge in the
  engine; "New capabilities belong in modules … rather than in
  `ControllerEngine`". At the pin all hold: `src` has no `shell=True` and
  no `os.system`, `subprocess` is imported only in `executor*.py` (and in
  `scheduler.py:70` for an exception type), and `engine.py` names no
  provider outside docstrings and one message (`engine.py:17363`).
- **Label:** Confirmed (the gap). **Severity:** Medium. **Recurrence:**
  High: these are the rules an agent under pressure breaks first.
- **Safeguard today:** review; the only `shell=True` scan covers the
  evaluation harness (`tests/test_evaluation.py:1811`).
- **Remedy:** R3.
- **Verified by:** each new test fails on a planted violation.
- **Non-goals:** a general architecture-linting framework (#575 owns
  boundaries; EPIC #573 rules out a universal linter).

### F7. Lint suppressions that suppress nothing

- **Where:** 10 of the 12 `noqa` comments in `src` name rules ruff does not
  select (`BLE001` ×5, `S603` ×3, `SIM115`, `PLW1509`, `ANN202`); only
  `E741` is live.
- **Label:** Confirmed. **Severity:** Low. **Recurrence:** Medium: a reader
  infers the rule is enforced.
- **Safeguard today:** none.
- **Remedy:** either select `BLE` and `S602`/`S605` (which would also
  enforce part of F6) or delete the inert comments; #577 decides.
- **Verified by:** `ruff check` with `RUF100`.
- **Non-goals:** widening the rule set beyond what #577 decides.

### F8. Function-local imports hide a 26-module cycle

- **Where:** §2.2: `config` → `providers`, `doctor` → `engine`,
  `worker` → `cli`.
- **Label:** Confirmed. **Severity:** Low: no runtime defect.
  **Recurrence:** Medium: the comment "local import: providers depends on
  config" is a pattern the next edge copies.
- **Safeguard today:** none.
- **Remedy:** move `config_file_placement_problem` out of the engine;
  validate profiles against the provider registry in a step after parsing,
  owned by the caller. #575.
- **Verified by:** an import-graph test with no function-local package
  imports outside a named allowlist.
- **Non-goals:** an import-linter dependency.

### F9. Hand-copied validators of persisted records have drifted

- **Where:** `_str`, `_int`, `_bool`, `_sha` in `auto_recovery.py`,
  `effects.py`, `evidence.py` and `memory.py`. `auto_recovery`'s `_fail`
  returns the exception for the caller to raise while the others raise
  inside it; `_int`'s `minimum` defaults to 0 in `effects` and is required
  in `evidence`; messages differ.
- **Label:** Confirmed. **Severity:** Medium: these validators are the
  strict loaders of crash-recovery records. **Recurrence:** High: each new
  record copies its neighbour's.
- **Safeguard today:** each copy's own tests.
- **Remedy:** one shared field reader for persisted records, adopted by the
  next record that needs one and by the existing ones as they are touched
  (#576's correctness-by-construction scope).
- **Verified by:** the existing loader tests unchanged.
- **Non-goals:** a schema library dependency.

### F10. "Redact, then bound" is copied, and two copies do not redact

- **Where:** identical `_bounded` in `epic_commands.py:194`,
  `epic_graph.py:216`, `ownership.py:70`, `scheduler_state.py:252`;
  `sandbox.py:437` and `scheduler_stop.py:182` bound without redacting;
  `state.bound_block_reason` and `memory._bounded_redaction` are further
  variants with three different truncation markers.
- **Label:** the copies Confirmed; that an unredacted copy can carry a
  secret is a Hypothesis (`scheduler_stop` bounds an `OSError` or JSON
  parse message about a stop-request file). **Severity:** Low.
  **Recurrence:** High.
- **Safeguard today:** `redaction.py` is one implementation, called from
  about 200 sites; the run log redacts at its sink.
- **Remedy:** one `bounded_redacted` helper in `redaction.py`.
- **Verified by:** `tests/test_redaction.py` extended to the helper.
- **Non-goals:** redaction at every sink.

### F11. Durability helpers diverge

- **Where:** `scheduler_stop._fsync_dir` (`scheduler_stop.py:292`)
  tolerates `EBADF`, which `safefs._fsync_fd` (`safefs.py:1678`) treats as
  a failure; the exclusive-create-write-all-fsync sequence exists as four
  `_write_new`-style helpers and the write-all loop twelve times in eight
  modules.
- **Label:** Confirmed. **Severity:** Low: the divergent copy covers a stop
  request, not a checkpoint, and is `pragma: no cover`. **Recurrence:**
  Medium.
- **Safeguard today:** `safefs` is the documented boundary.
- **Remedy:** `scheduler_stop` uses `safefs`'s fsync policy; new writers use
  `safefs`.
- **Verified by:** the scheduler stop tests.
- **Non-goals:** moving every writer into `safefs` at once.

### F12. A broad `except` on a PR identity

- **Where:** `replan_txn._canonical` and `_identity`
  (`replan_txn.py:1019, 1032`) catch `Exception` around `parse_pr_url`; the
  same call is narrowed to `ConfigurationError` at
  `auto_recovery.py:529, 541` and `engine.py:18375`.
- **Label:** Confirmed. **Severity:** Low: it fails closed (an unusable URL
  matches nothing), but a programming error becomes "unusable URL".
  **Recurrence:** Low.
- **Safeguard today:** fail-closed callers.
- **Remedy:** narrow to `ConfigurationError`.
- **Verified by:** the replan transaction tests.
- **Non-goals:** an exception-handling sweep.

### F13. Provider workarounds are unregistered and never re-checked

- **Where:** see the register seed below.
- **Label:** Confirmed. **Severity:** Medium: ADR 0016 D3's expiry rule
  cannot run without a re-check and a counter. **Recurrence:** Medium.
- **Safeguard today:** each workaround's tests, against fakes; the run log
  records some per launch (`ended_by`, `delivered_result`), and #434's
  recovery journal and K13 comment record its decisions per step.
- **Remedy:** R6.
- **Verified by:** the register lists each workaround once, with a test of
  the behaviour it answers or "none".
- **Non-goals:** removing a workaround on inactivity alone (D3).

Installed at the time of the audit: Claude Code 2.1.332, OpenCode 2.4.1.
No test runs a real Claude or OpenCode (only the opt-in live Pi test calls
a model), so no test shows that a compensated behaviour still occurs.

| Workaround | Code | Answers | Behaviour re-checked | Counted |
|---|---|---|---|---|
| Background-wait ceiling off (#507) | `providers.py:1452` | Claude Code 2.1.326 | no | no |
| Stop a CLI alive after its reply (#439) | `providers.py:1293`, `_read_claude_stream`; `claude_stream.py:399` | Claude 2.1.293 and 2.1.326 | no | per launch (`ended_by="reply"`) |
| "Leave nothing pending" prompt section (#440) | `prompts/claude_background_work.md`, 526 words on every Claude launch | Claude background tasks | no | no |
| Stop a CLI alive after a failed stream (#394) | `providers.py:1285` | Claude | no | per launch |
| Accept a result delivered before a bad end (#479) | `delivered_result.py`; 8 engine methods, 265 lines | provider-neutral, motivated by #439 | no | per launch |
| One automatic relaunch (#434) | `auto_recovery.py`; 11 engine methods, 478 lines | provider-neutral; `result_less_exit` typed by the Claude adapter only | no | per step, no aggregate |
| OpenCode transient errors (#164, #226, #395) | `providers.py:2540` | OpenCode 2.0.23 to 2.0.32 with OpenAI models | no | no |
| OpenCode usage-limit string (#434) | `providers.py:2555` | OpenCode, version not recorded | no | no |
| Login shell's `PATH` (#347) | `providers.py:1398` | Claude 2.1.296, 2.1.310 to 2.1.312 | no | no |
| Help cut short on a pipe (#259) | `doctor.py:1678` | Claude 2.1.314 | no | no |
| SDK policy quirks | `sdk_policy.py:338, 362` | CLI 2.1.304 | no | no |

### F14. Stops whose only way on is a new run

- **Where:** `FAILED` has no outgoing edge (`transitions.py:131`), and the
  only way into it is the agent's own `status: "failure"`
  (`engine.py:7117`), which every phase prompt invites when the agent
  cannot complete. Of 128 `UnblockDecision` constructions in `engine.py`,
  101 leave the run `BLOCKED`. Stop advice that names a new run, a manual
  GitHub action or only "inspect" covers `AGENT_FAILURE`,
  `REPLAN_REFUSED` with a recorded journal, a FIX plan's self-deferral,
  `UNREVIEWED_MERGE`, `PR_NOT_OPEN`, `SELECTION_REJECTED`, `PR_IDENTITY`,
  `REVIEW_NOT_BACKED` and `SANDBOX_TAMPER` (`recovery_package.py:555-800`,
  `:1910`).
- **Label:** the mechanism Confirmed. Which of these refusals are
  over-fencing rather than safety is a Hypothesis: most are deliberate
  fail-closed choices of ADR 0012's stop matrix. **Severity:** Medium for
  `FAILED` (an agent's claim decides a terminal state, the reverse of
  "agent output is a claim"); Low for the rest. **Recurrence:** Medium.
- **Safeguard today:** ADR 0012's matrices; the stop code and advice of
  each.
- **Remedy:** a maintainer decision whether an agent's `failure` should land
  in `BLOCKED` with an `unblock` route instead of `FAILED`. That changes a
  transition, so it needs `workflow.md` and ADR 0016 D3's justification for
  a `LEGAL_EDGES` change; it is not proposed here as a default. #617's stop
  counts say how often each refusal happens before any is relaxed.
- **Verified by:** #617's scorecard.
- **Non-goals:** relaxing any refusal on this audit's reading alone.

### F15. One logical step can launch up to eight agents, and every launch rediscovers its context

- **Where:** one `_invoke_phase` allows `1 + max_correction_attempts`
  (default 1, `config.py:322`) `+ MAX_TRANSIENT_RETRIES` (2,
  `engine.py:818`) launches, with its counters local to the call
  (`engine.py:17426-17428`); #434's relaunch re-enters it with fresh
  counters, so up to eight, each with the CLI's own retries, all within
  `max_total_steps`. A correction is a full relaunch of a write-capable
  agent with the whole phase prompt plus `correction.md`
  (`engine.py:5717-5738`). The read context is collected from GitHub again
  inside the per-attempt loop (`engine.py:17512`). `--safe-mode` disables
  Claude's own `CLAUDE.md` discovery (`providers.py:56-60`), so each phase
  prompt tells the agent to read `AGENTS.md` and `CLAUDE.md` itself, and
  `replan_reexecute.md` says so four times.
- **Label:** the mechanisms Confirmed; their cost a Hypothesis: no run
  records it (#617). **Severity:** Medium. **Recurrence:** Medium: each
  retry layer was added on its own.
- **Safeguard today:** the per-step and per-run bounds.
- **Remedy:** count correction, transient and automatic relaunches per run
  in #617 before changing anything; reuse the read context across the
  attempts of one step unless GitHub moved.
- **Verified by:** #617's launch counts.
- **Non-goals:** session reuse, which ADR 0015 D14's fresh contexts forbid.

### F16. Prompt prose restates what the controller enforces, and tests pin it

- **Where:** `replan_reexecute.md` (3,491 words, 76 "never", "must", "do
  not" and "must not"), not in ADR 0016 §1.2's table; `review.md` 36,
  `fix.md` 30, `common.md` 23. About 17 lines forbid a `gh` write, a push or
  a merge that the agent cannot perform (it holds no GitHub credential, and
  merging is a controller-only phase), for example `common.md:37` and
  `replan_reexecute.md:518, 519, 712, 805`. Tests require some of those
  sentences:
  `tests/test_prompts.py::test_replan_prompt_forbids_agent_owned_close_and_local_cleanup`,
  `tests/test_prompts.py::test_fix_prompt_asks_for_no_github_or_remote_write`.
  Code comments carry review history: 583 `R<n>-F<n>` references in `src`,
  191 in `engine.py`, where comments and docstrings are about 27% of the
  lines.
- **Label:** Confirmed. **Severity:** Medium: every launch pays for the
  prose, and ADR 0016 §1.1 reports that such text accumulates.
  **Recurrence:** High.
- **Safeguard today:** none; the tests resist pruning.
- **Remedy:** D7's pruning, which first replaces each pinned prohibition
  with a test that the controller enforces it, then drops the sentence.
  Changing a template follows `control-result-protocol.md` and is its own
  task.
- **Verified by:** the enforcing tests, and the template's own tests.
- **Non-goals:** a word quota; a blanket comment ban (EPIC #573 rules both
  out).

### F17. Frozen container-backend code is unreachable but carried

- **Where:** `config.py` has no `sandbox.backend` key, so the container
  backend cannot be selected. `source_staging.py` (1,255 lines, 28.5%
  covered here) has no production importer; `sandbox_container.py` (2,035)
  is reached only through `container_auth` and `providers`;
  `container_measure.py` (590) is standalone by design.
- **Label:** Confirmed. **Severity:** Low. **Recurrence:** Low (frozen by
  ADR 0016 D2 and D9).
- **Safeguard today:** the freeze.
- **Remedy:** none now. Whether frozen code is deleted is #184's decision.
- **Verified by:** —
- **Non-goals:** deleting it in this audit.

### F18. Configuration surface far beyond what is used

- **Where:** 14 top-level sections and 62 keys in `config.py`'s key tuples,
  plus `memory.enabled` and each provider's options. The two starter
  configurations set 9 distinct keys; no `execution`, `workflow`, `merge`,
  `sandbox`, `validation`, `replan`, `scheduler` or `memory` key appears in
  either.
- **Label:** Confirmed. **Severity:** Low. **Recurrence:** Medium: every
  bound added becomes a key.
- **Safeguard today:** strict key validation, and
  `tests/test_config.py::test_every_key_in_the_example_file_is_known`.
- **Remedy:** none now; #617's data on which bounds fire, then #594's policy
  lifecycle for keys nobody sets.
- **Verified by:** —
- **Non-goals:** removing keys without data.

### F19. Error-class names that collide

- **Where:** `errors.py:170` `ClaimConflict` (a scheduler claim) and
  `errors.py:574` `ClaimConflictError` (a GitHub marker claim); 17 error
  classes live outside `errors.py`.
- **Label:** Confirmed. **Severity:** Low. **Recurrence:** Low.
- **Safeguard today:** none.
- **Remedy:** rename one when either is next touched.
- **Verified by:** —
- **Non-goals:** moving every error class into `errors.py`.

### F20. The illegal-transition check is untested at 11 of its 13 engine sites

- **Where:** `validate_transition` is called at 13 places in `engine.py`.
  `tests/test_integration.py::test_a_decision_outside_the_topology_is_refused_before_it_is_applied`
  holds the one in `_step_phase` (`engine.py:7200`), and
  `tests/test_unblock.py::test_unblock_goes_through_validate_transition`
  the one in `unblock` (`engine.py:9879`). Nothing holds the calls in
  `_initialize` (8181), `_recover_pr` (8391), `_ready_for_merge_step`
  (12561), `_verify_pr_for_merge` (13342), `_revision_drift_to_review`
  (13864), `_complete_merge` (14450), `_finish_update_epic_entry` (16109),
  `_activate_replacement` (17286), `_finish_analyze_entry` (19349),
  `_finish_review_entry` (19586) and `_finish_fix_entry` (20366).
- **Label:** Confirmed by mutation M1 (§4.6). **Severity:** High: "an
  illegal state transition fails explicitly" is a safety invariant of
  `AGENTS.md`, and decomposing the engine moves exactly these completion
  paths; today only the pure tests of `decide_next_phase` and
  `LEGAL_EDGES` (`tests/test_transitions.py::test_every_decision_is_a_legal_edge`)
  stand behind them. **Recurrence:** High: a new phase handler copies a
  neighbour, with or without the check.
- **Safeguard today:** seven of the sites take their next phase from
  `_next_phase`, which wraps `transitions.decide_next_phase`, and the others
  from an apply step or `_stale_revision`; the pure tests hold
  `decide_next_phase`. The check guards against a later change of any of
  that, and nothing tests that it does.
- **Remedy:** part of R1: for each completion path, a test through `step`
  that wraps the module-level `decide_next_phase` (the seam
  `tests/test_integration.py` already uses) to return an undeclared edge
  once, and asserts `StateTransitionError` and an unchanged persisted
  phase. Where a site's phase does not come from that function, the
  structural alternative is one apply function that validates and saves,
  used by every site, with a test that no other code assigns
  `state.phase`.
- **Verified by:** M1 run again: each removed call fails at least one test.
- **Non-goals:** changing `LEGAL_EDGES`.

## 7. Ranked bounded remediations

Ranked by what they unblock and what they prevent, not by size. Each is a
separate, reviewable change.

| Rank | Remediation | Findings | Owner | Size |
|---|---|---|---|---|
| R1 | **Characterization tests for §4's gaps, at public seams**: the transition check at each completion path (G1) first, then the crash windows held only through private patches (G2, G3), checkout drift in every agent phase (G4), FIX before its plan save (G5), K9 landed-and-lost (G6), dry runs over journaled state (G7), and the uncovered recovery paths of §2.4. Behaviour unchanged. | F20, F1, F5 | #579, with #576 part A | small to medium |
| R2 | **Test seams before engine moves.** `git_remote=` constructor parameter; the effect persist callback and a named crash point as the injection seams; collaborator injection for the lifecycle journal, candidate source and clock; `_save` → `save` in tests; module patches moved to owning modules; for each `autoforge.engine` name a test patches, a negative test that fails when the path it stands in for no longer reaches the double, checked by moving the lookup while another reference stays (F2); name presence in `engine.py` is not that check. Behaviour unchanged. | F1, F2 | #576 part A (its first step) | medium, test-heavy |
| R3 | **Enforce the unenforced rules of `AGENTS.md`.** AST tests: no `shell=True`, no `os.system`, `subprocess` only in `executor*`; no provider name or CLI flag literal in `engine.py`; a ratchet on `ControllerEngine`'s line and method count; the known importers of `engine`. | F6, F4, F8 | #575 | small |
| R4 | **Protocol baseline cut** with an older-protocol refusal class, the 22-or-23 choice made explicitly, `MAX_LAUNCH_SEQ` moved out of `memory.py`. | §5.2 | #576 part B; the protocol number coordinated on #23, as #574 requires | medium |
| R5 | **One field reader for persisted records, one `bounded_redacted`, `safefs`'s fsync policy everywhere.** | F9, F10, F11 | #576 (correctness by construction) | small each |
| R6 | **The D3 workaround register**: F13's table kept in the repository, each entry with its provider and versions, a test of the behaviour where one can exist (an opt-in `live` probe), and a counter in #617. | F13 | ADR 0016 D3; #617 | small |
| R7 | **Lint honesty**: select the rules the `noqa` comments name, or delete them. | F7 | #577 | small |
| R8 | **Prompt and guide pruning** under D7, starting with prohibitions the controller enforces and the tests that pin them. | F16 | ADR 0016 D7; #594 | medium |
| R9 | **Launch accounting** per run (corrections, transient relaunches, automatic relaunches, read-context collections) before any change to F15's layers. | F15 | #617 | small |

Not ranked, because they need a maintainer decision rather than work:
whether an agent's `failure` claim should end in `FAILED` (F14), and
whether frozen code is deleted (F17).

## 8. Baseline inputs for D9 (#582)

#617 records the run-level baseline (outcomes, churn, stops, cost). This
audit records the structural one at `fdee87e`, for #582 to compare after
#575 to #579:

| Input | At the pin |
|---|---|
| `src/autoforge` Python lines; `engine.py`; `ControllerEngine` | 112,827; 22,851; 20,852 lines, 489 methods |
| Methods over 300 lines; over 150 lines | 2; 17 |
| Function-local package imports; top-level import cycles | 10 edges in 7 modules; 0 |
| Test files reaching a private engine member; distinct members; references | 42; 89; 448 (217 calls, 154 patches, 77 reads) |
| Private engine members a test patches | 49 |
| `autoforge.engine` names patched by tests | 16 |
| F-class names with no public seam † | 38 (162 references) |
| Engine-driving test files with no private reference and no module patch † | 18 of 63 |
| Statement and branch coverage, package and `engine.py` | 93% and 89.8%; 93.3% and 91.1% (one host, §2.4) |
| `state.py` lines in the migration chain | 1,337 of 3,417 |
| Controller-only top-level state fields | 38 of 63 |
| Engine `validate_transition` sites no test holds (F20) | 11 of 13 |
| Unenforced `AGENTS.md` boundary rules (F6) | 4 |
| Inert `noqa` comments | 10 of 12 |
| Registered workarounds with a behaviour re-check | 0 of 11 |
| Prompt words; prohibitions in the four largest templates | 16,920; 165 |
| `docs/agent-guides/` words | 135,826 |

Branch coverage is covered branches over all branches (14,250 of 15,876
for the package, 2,686 of 2,950 for the engine).

The rows of private members and module patches come from Appendix A's
script, which #582 runs unchanged on both trees. The rows marked † are a
hand reading of each test (§3) whose per-name and per-file assignments
were not recorded; they are context for D10, not a baseline. #582 should
not compare against them: a different reading would show a change that is
only a change of reader. The mechanical stand-in for "fault seams the
tests use" is the patched-member row, 49 here; it counts every patched
member, seamed or not, so it is larger than the F class's 45 and is not
the same quantity.

## 9. What this audit preserves, and its limits

**Preserved.** The audit is a document and one test of the document. It
changes nothing the controller does: the controller's authority, the outer
sandbox, credential isolation, exact-candidate binding and FULL evidence,
the review certificate, the effect journal and recovery, the merge gate and
its default, and the required CI are untouched. Each remediation of §7 is
scoped so that it can keep them: R1 and R2 add tests and seams without
changing behaviour, R3 and R7 add checks, R4 refuses older files explicitly
and never coerces them, and R5, R6, R8 and R9 replace or count without
relaxing a gate. None is authorized by this document; each goes through its
owning issue.

**Limits.**

- Coverage was measured once, on macOS, where 496 Linux-only tests skip.
  The sandbox modules' figures are low for that reason, and wall time with
  coverage is not a duration baseline.
- §3's B, F and I classes are a reading of each test, not a rewrite of
  it; whether every B test can be driven through a public entry point was
  not tried. The reading is not recorded per name, so it cannot be
  repeated with the same assignments (§8 marks the figures that depend on
  it).
- §5.2's test counts come from a heuristic over names, literals and
  helpers.
- Nothing here measures cost, latency or the frequency of any stop: no run
  state or log was read. F14, F15 and F18 wait on #617.
- Whether factory work displaces real project delivery, which #574's
  wheelhouse clause asks, is a question about how runs and the
  maintainer's time are spent, and the code cannot answer it. F15 and F16
  give the overhead one run carries; the share of work belongs to #617 and
  #598.
- Three mutations were run (§4.6). A verdict without *(M)* is a reading
  of the test's assertions; a test that asserts the right thing through a
  fake that does not reach the code would read as holding.
- Whether any state file in the field carries the content §5.2 lists is
  unknown.
- The audit read no GitHub issue beyond #574, #573, #576 and #617 and the
  workaround issues named in F13.

## Appendix A. Reproducing the figures

```sh
# Size and engine shape
find src/autoforge -name '*.py' | xargs wc -l | tail -1
python3 - <<'EOF'
import ast
tree = ast.parse(open("src/autoforge/engine.py").read())
cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ControllerEngine")
methods = [m for m in cls.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))]
print(cls.end_lineno - cls.lineno + 1, len(methods))
print(sorted(((m.end_lineno - m.lineno + 1, m.name) for m in methods), reverse=True)[:7])
EOF

# ADR 0016's lexical coupling count, as written
grep -rlE '(engine|eng|self\.engine)\._[a-z_]+' tests | grep -c tests/test_
grep -rhoE '(engine|eng|self\.engine)\._[a-z_]+' tests | wc -l

# Function-local package imports
grep -nE '^\s{4,}(from \.|from autoforge)' src/autoforge/*.py

# Inert noqa codes
grep -rho 'noqa: *[A-Z0-9, ]*' src/autoforge | sort | uniq -c

# The suite with branch coverage (not added to the lock)
uv run --with 'pytest-cov==6.0.0' --with 'coverage==7.6.10' \
  pytest -n 6 --dist=load -p no:cacheprovider \
  --cov=autoforge --cov-branch --cov-report=json:cov.json --cov-report=term
```

The AST reading of §3 is the script below, run from the repository root
over `tests/test_*.py` and `tests/conftest.py`. The audit's figures were
first taken with throwaway scripts; this one was written afterwards, in
review, to fix the definitions in the repository, and reproduces every
figure of §3's first table at `fdee87e`. A *private member* is a
name starting with one underscore that `ControllerEngine` defines in its
class body or assigns on `self`. A *receiver* is `engine`, `eng`,
`self.engine`, a parameter annotated `ControllerEngine`, a name assigned
from a call to `ControllerEngine` or to a function those files define
that is annotated to return one or named `*engine` (`make_engine`,
`_drift_engine`), or the class itself, also through a module alias. A
reference is a *patch* when it is stored to or is the string target of
`setattr`, `patch.object` or `patch`, a *call* when it is called, and a
*read* otherwise. A *module patch* is a name of `autoforge.engine` set
through a module alias or a dotted `"autoforge.engine.X..."` string; a
dotted target counts as its first component. At `fdee87e` it prints 42,
89, 448 (217 calls, 154 patches, 77 reads), 49 and 16; `--names` adds one
tab-separated line per member (name, calls, patches, reads), the per-name
table #582 diffs against the same output at `fdee87e`
(`git archive fdee87e | tar -x -C <dir>` and run it there). The script
keys on `ControllerEngine`: a member moved to another class leaves the
count, which is the change #582 is measuring, and a test that reaches the
moved code through a new receiver name is not seen until the receiver
rule is extended, which #582 states when it does so.

The B, F and I classes, the 38 unseamed fault seams, the 63
engine-driving files and the 18 of them with no private reference were
read by hand from each test and are not recorded per name; §8 marks them.

```python
import ast
import sys
from collections import Counter, defaultdict
from pathlib import Path

MODULE = "autoforge.engine"


def name_of(call):
    f = call.func
    return f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")


def members():
    """Private names ControllerEngine defines in its body or assigns on self."""
    tree = ast.parse(Path("src/autoforge/engine.py").read_text())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "ControllerEngine")
    names = set()
    for node in cls.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    for node in ast.walk(cls):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store)
            and ast.unparse(node.value) == "self"
        ):
            names.add(node.attr)
    return {n for n in names if n.startswith("_") and not n.startswith("__")}


def factories(trees):
    """Callables that return an engine: ControllerEngine, or annotated or named so."""
    found = {"ControllerEngine"}
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                returns = ast.unparse(node.returns) if node.returns else ""
                if "ControllerEngine" in returns or node.name.endswith("engine"):
                    found.add(node.name)
    return found


def measure(tree, private, makers):
    modules = set()  # local names bound to autoforge.engine
    receivers = {"engine", "eng", "self.engine", "ControllerEngine"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == MODULE and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "autoforge":
            modules |= {a.asname or a.name for a in node.names if a.name == "engine"}
        elif (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Call)
            and name_of(node.value) in makers
        ):
            receivers |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif (
            isinstance(node, ast.arg)
            and node.annotation
            and "ControllerEngine" in ast.unparse(node.annotation)
        ):
            receivers.add(node.arg)
    receivers |= {f"{m}.ControllerEngine" for m in modules}
    parent = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    refs, patched = [], set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and name_of(node) in {"setattr", "object", "patch"}
            and node.args
        ):
            target = node.args[0]
            attr = node.args[1] if len(node.args) > 1 else None
            if isinstance(target, ast.Constant) and str(target.value).startswith(MODULE + "."):
                patched.add(target.value.removeprefix(MODULE + ".").split(".")[0])  # dotted target
            elif isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                if ast.unparse(target) in receivers and attr.value in private:
                    refs.append((attr.value, "patch"))  # monkeypatch.setattr(eng, "_x", ...)
                elif ast.unparse(target) in modules:
                    patched.add(attr.value)  # monkeypatch.setattr(engine_module, "X", ...)
        elif (
            isinstance(node, ast.Attribute)
            and node.attr in private
            and ast.unparse(node.value) in receivers
        ):
            up = parent.get(node)
            kind = (
                "patch"
                if isinstance(node.ctx, ast.Store)
                else "call"
                if isinstance(up, ast.Call) and up.func is node
                else "read"
            )
            refs.append((node.attr, kind))
    return refs, patched


files = sorted([*Path("tests").glob("test_*.py"), Path("tests/conftest.py")])
trees = {p: ast.parse(p.read_text()) for p in files}
private, makers = members(), factories(trees.values())
reaching, kinds, by_name, patched = [], Counter(), defaultdict(Counter), set()
for path, tree in trees.items():
    refs, names = measure(tree, private, makers)
    patched |= names
    if refs and path.name != "conftest.py":
        reaching.append(path)
    for name, kind in refs:
        kinds[kind] += 1
        by_name[name][kind] += 1
print("test files reaching a private member:", len(reaching))
print("distinct private members:", len(by_name))
print("references:", sum(kinds.values()), dict(sorted(kinds.items())))
print("private members patched at least once:", sum(1 for c in by_name.values() if c["patch"]))
print("autoforge.engine names patched:", len(patched), sorted(patched))
if "--names" in sys.argv:
    for name, c in sorted(by_name.items(), key=lambda kv: (-kv[1].total(), kv[0])):
        print(f"{name}\t{c['call']}\t{c['patch']}\t{c['read']}")
```
