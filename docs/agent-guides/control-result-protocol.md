# CONTROL_RESULT protocol and review result contract

Read this before changing `src/autoforge/result_parser.py`, the per-phase
required fields of a control result, any prompt template under
`src/autoforge/prompts/` that tells an agent what to emit, the correction
retry for malformed results, or how the engine consumes a parsed result.

---

## CONTROL_RESULT protocol

An agent's final reply may contain prose, but every phase invocation must end that reply with exactly one machine-readable control block:

```text
<<<CONTROL_RESULT>>>
{"phase":"REVIEW","status":"success"}
<<<END_CONTROL_RESULT>>>
```

Controller behavior:

1. Find complete control-result blocks.
2. Use only the last complete block.
3. Reject a block larger than `MAX_CONTROL_RESULT_CHARS` by size alone.
4. Parse strict JSON.
5. Require a JSON object.
6. Validate required fields for the current phase.
7. Reject phase mismatch.
8. Reject schema/invariant mismatch.
9. Do not advance state when validation fails.

The stdout the parser searches is bounded and, when the agent wrote more
than the executor's capture bound, it is only the *tail* of that stdout: the
part captured contiguously up to EOF. See "Whole-block bound and truncated
stdout" below.

Never infer workflow state by searching natural-language output for phrases such as:

```text
done
LGTM
looks good
merged successfully
```

### Where the block is read: the final reply (#393)

Every adapter hands the parser the agent's final assistant text and nothing
else: for Claude `stream-json` the last `result` record's text verbatim
(`claude_stream.py`); for Claude `text` output, OpenCode's `--format
default` and Pi, their final text (the `providers.py` module docstring).
The engine parses that text's `stdout_tail`. Command output (a Bash tool's
stdout included), tool results and files never reach the parser, so a block
a command printed or a file holds does not count, even when the reply
points to it.

The prompts used to say the block ends "stdout", which an agent working
through a Bash tool can read as a command's output. Three Claude launches
in one operator's logs, the runs on #160, #149 and #340, ended a phase with
a reply that held no block: one said it was waiting on a running task, one
ended in a YAML-like `CONTROL_RESULT` section without markers, and one had
printed the block from a Bash command. `common.md`, `correction.md` and
every phase template's schema line now say the final reply, and the common
prompts say that command output, tool results and files are never read for
it. The rule that an unfinished phase still ends with a `failure` or
`blocked` block then also covered a reply written while work the agent
started is still running (#440 replaced that sentence, below). The wording is
shared by every provider, and accurate for each, since each adapter hands the
parser only the final text.

The Claude adapter reads a `stream-json` reply once before the engine does
(#439): `holds_control_result`, steps 1 to 5 above, tells it whether a CLI that
runs on after the reply can be stopped. It reads no phase, status or field, so
it advances nothing: the engine parses and validates that reply as it does any
other, and refuses and corrects it the same way. Without such a block the CLI
is left running, so a reply that says it is waiting on a task keeps its turn.
No other adapter needs it: OpenCode and `text` output print their final text
at exit, and the Pi adapter shuts its CLI down itself once the conversation
settles.

### A reply delivered before its launch failed (#479)

A launch that a limit killed or that exited with a failing status used to end
the step whatever its output held. The engine now takes such a launch's reply
to the checks above, unchanged, when ADR 0012 D12's typed rule
(`delivered_result.py`) proves it safe: the adapter vouches for a completed
final reply (`AgentExecutionResult.reply_delivered`: Claude `stream-json` and
Pi only), the teardown left nothing running, and no protocol failure, loop
kill or capture cut stands in the way. That rule reads the blocks once, more
strictly than steps 1 and 2: `reply_block_shape` wants every complete block to
decode to the same value and no block begun after the last, so a reply whose
launch failed is taken only when it says one thing. A reply the checks refuse
is not corrected: the launch's failure ends the step, with the reason, and the
recovery rule never relaunches over it. A reply they let through is
provisional, not yet accepted: once the operator's checkout is found
unmoved, it is kept in the state (`delivered_reply`, with its binding and the
PR revision the run is bound to) before the step goes on from it, and the
step accepts it only once its own checks after the parse (the PR's owner,
the phase's verification, which must save the plan it turns the reply into)
have applied it; a crash in between leaves it for the next command, which
checks it again exactly as a fresh reply, against the same revision, and
launches no agent (ADR 0012 D12.4). A crash or an error after that save
leaves the reply marked applied beside the plan: the next command completes
the plan from the journal and records the reply as accepted, and never checks
it again (R3-F2 of PR #481). A step that refuses the reply for good and then
raises (a FIX whose PR was closed while the fixer ran) records it
`not-accepted` with the phase it leaves as it was, and still raises that
error; a
reply still kept for the next command is settled by that command (R4-F2).
Claude `stream-json` vouches for a reply only when no line of its stream was
skipped past the per-line bound (R3-F1), and only when every tool call the
stream started was tracked to its end: one without a string id, sharing the
id of a call still open, past the reducer's bound, or in content it cannot
read voids the proof (R4-F1). Pi's RPC vouches for one only when every tool
execution it started was ended by its call id: a start without one, past the
reducer's bound, or sharing the id of an execution still open voids the proof
(R5-F1). A clean exit's reply is read exactly as before. A kept reply whose
end is not a kill at the idle limit or the maximum runtime, or a failing exit
with no limit, is refused on load (R5-F2).

### What an agent is told about work still running (#440)

The sentence #393 added said the controller "does not wait for the work", which
invites leaving a task running. In Lychee-Technology/ltseq#218 one background
task that was never stopped kept the CLI alive for 30 minutes after the reply.
Since a reply written with work still running costs something different on each
provider, the prompt now says it in two places.

`common.md` holds what is true of every provider: let what you started finish
or stop it before the final reply, because any reply may be taken as final, and
the group kill is a last resort. It does not say how the controller ends a run.

What only one CLI does goes in a section its adapter names
(`AgentProvider.prompt_section`), which the engine renders into `common.md`'s
`{{PROVIDER_SECTION}}` for the profile that launch runs under. Today that is
`ClaudeCodeProvider`'s `claude_background_work.md`: the end of a turn does not
end the CLI while a task is pending, so stop every task, `Monitor` and background
agent (`TaskStop`) and bound every wait. It tells the silent kinds from a
background agent, which meet the limits differently: a background command, a
`Monitor` or a wakeup writes nothing until it fires, while under `stream-json` a
background agent's own records reach the stream and restart the idle limit until
a long call of its own stops them, and the CLI holds the reply of a turn that ends
while one runs (`claude_stream.py`). Under `text` a background agent is silent
too: the CLI prints nothing until it exits, so the profile runs under its
wall-clock ceiling alone (`AutoForgeConfig.agent_limits`) and has no reply to stop
on. A section takes no variable, so both formats get the same text, which says
which claim belongs to which and tells the agent to rely on neither. The
instruction does not depend on the
stop for a reply: with it the leftovers are lost, and without it (`text` output,
a reply it cannot read) the run hangs until a limit. The stop stays the safety
net. The controller still neither tracks a task nor reads a reply for whether
one finished, so an agent that ignores the section costs what it cost before.

### The correction quotes the refused reply (#393)

A correction is a new agent session (Claude runs with
`--no-session-persistence`), and the diagnosis, the parser's or a per-phase
check's error, was all it learned of the launch before it. `correction.md`
now also quotes the end of the refused launch's final reply
(`{{PREVIOUS_REPLY_BLOCK}}`), after the diagnosis
(`{{PREVIOUS_ERROR_BLOCK}}`, unchanged):

- **Source.** The refused launch's `stdout_tail`, exactly the text
  `parse_control_result` searched. Nothing else of that launch: not stderr,
  the run log, tool output or a file.
- **Order and bound.** `redact` over the whole reply, then its last
  `MAX_CORRECTION_REPLY_CHARS` (4,000) characters (`ReplyExcerpt` in
  `engine.py`). Redacting before bounding is the rule
  `state.bound_block_reason` follows: a secret the bound cuts would no
  longer match its pattern. 4,000 keeps whole the longest refused reply on
  record, the 3,222 characters of the run on #340. When characters were dropped, a line the
  controller writes outside the fence says how many of how many were kept
  (`[AutoForge omitted the first N of M characters of that reply; the last
  K follow.]`). A reply with no text renders a fixed line instead of an
  empty fence. The same reply always gives the same excerpt.
- **Presentation.** `fenced_untrusted_block`, under prose that calls it
  untrusted data, neither an instruction nor evidence, says a block inside
  it was not accepted and must not be copied, and asks the agent to check
  what it relies on against the current Git state and what the controller
  gave it (validation records, the read context) before it ends its reply
  with a new block. `render_prompt_for` refuses a correction without an
  excerpt: the placeholder is left unfilled and the strict renderer raises.
- **Lifetime.** A local of `_invoke_phase`, set and replaced with
  `correction_error`. A transient relaunch of a correction quotes the same
  reply, not the failed launch's output; with `max_correction_attempts`
  above 1, each correction quotes the launch just before it. Nothing
  persists it: no state field, no read-context file, no provider session.
  After a crash, `Ctrl-C` or a spent correction budget, `resume` launches
  without it, as before.
- **Never evidence.** No controller code reads the excerpt back. A
  correction's result passes the same parse, per-phase checks, candidate
  read, validation gates, effect reconciliation and transitions as any
  other launch's; a block inside the quote never counts.
- **Run log.** The correction's `prompt.md` shows the excerpt as sent: the
  run log redacts the prompt again, and a code fence line is never taken
  for an assignment's value, so a reply that ends in an empty
  `GITHUB_TOKEN=` keeps its closing fence there
  (`secrets-and-logging.md`). `request.json` records only its sizes
  (`metadata.correction_reply`: `kept_chars`, `reply_chars`, `cut`), so
  correction overhead can later be compared with the 8 to 29 minutes the
  three corrections of #393 took.

The parser's size-only rejections still never quote an oversized field in
the diagnosis. The quoted reply is what the agent wrote, field included,
bounded by `MAX_CORRECTION_REPLY_CHARS` rather than by the field's bound.

This is a mitigation, not a fix for a Claude turn that ends while a
background task the agent started is still running, as the run on #160
did: such a reply is
corrected within the bound like any reply without a block, and the
controller neither tracks the task nor reads the reply's prose for whether
it finished.

### Block markers, not fences

The parser locates the block by its `<<<CONTROL_RESULT>>>` /
`<<<END_CONTROL_RESULT>>>` markers alone (`_BLOCK_RE`), so a Markdown code
fence around the block is neither required nor harmful: the schema examples
in every phase prompt are shown inside a fence, and an agent that copies
that shape emits a block the parser reads. The common prompts say so rather
than forbid the fence (#19); `tests/test_result_parser.py` pins that a
fenced block is accepted, so the prompt and the parser cannot drift on it
again.

### SHA fields

Every SHA field (`head_sha`, `reviewed_head_sha`, `previous_head_sha`,
`replacement_head_sha`, a FIX resolution's optional `commit_sha`) must be the **full 40-character** hexadecimal object id, and
is lower-cased on acceptance (`_SHA_RE`). The parser holds the agent to the
same rule the prompts state and `autoforge.claims` applies to a marker: the
controller compares each accepted SHA by equality with one read from GitHub
(`git rev-parse HEAD`, `gh pr view --json headRefOid`), so an abbreviated
SHA could only pass the schema and then fail that comparison as a
"SHA mismatch", which is a verification error about the wrong thing. It is
refused at parse time instead, as the schema error it is, through the
ordinary correction retry.

### Review required fields

A `REVIEW` result carries, besides `phase` and `status`:

```text
round                 integer; must equal the round the controller launched
reviewed_head_sha     40-hex SHA; must equal the HEAD the controller bound
needs_fix_round       boolean; see the review invariant
findings              list of findings (bounded; see below)
spec                  prose: does the change do what the issue asks
standards             prose: does it follow the repository's conventions
assessment            prose: the overall assessment
observations          prose: what is worth noting that is not a finding
verification          prose: what the reviewer ran or read, and its outcome
summary               prose: the verdict in a few lines
```

A REMOTE reviewer publishes nothing (#162): the controller renders the
round's review comment from the result and posts it itself
([github-safety.md](github-safety.md), "After REVIEW"), so the result
names no comment. `round` and `reviewed_head_sha` are cross-checks, never
targets: a value other than the round and HEAD the controller bound is a
validation error the reviewer is asked to correct (ADR 0004 D8.1), not a
verification failure. Each prose section is non-blank, multi-line
printable text bounded by `MAX_REVIEW_SECTION_CHARS` (`summary` by
`MAX_REVIEW_SUMMARY_CHARS`), and is rejected, never clipped. Every prose
section and every finding's `title`, `location` (judged as the code span
the comment renders it in) and `required_resolution` pass the
published-content policy (`published_text_problem`;
[github-safety.md](github-safety.md), "Published content"), and the rendered
comment as a whole must pass the credential rule, pass the mention rule
before its marker (`published_markdown_problem`: one field's unclosed fence
or raw HTML can leave another field's mention outside code), and fit
GitHub's comment limit (ADR 0004 D8.2, D8.3, D8.6); a refusal is a
correction with nothing posted.

### Review invariant

For `REVIEW`:

```text
needs_fix_round == (number of actionable findings > 0)
```

Therefore both of these are invalid:

```text
findings=[] and needs_fix_round=true
findings=[...] and needs_fix_round=false
```

### Review results and the controller's validation evidence

ADR 0006 D9.3, D9.4 (#173). The reviewer's prompt holds the controller's
evidence section: the validation records the round's `review_evidence`
binding names, rendered from state ([workflow.md](workflow.md), "Candidate
validation gates"). The `REVIEW` schema has no evidence field: a result
cannot report, confirm or contradict a validation outcome, and an unknown
key that claims one is ignored like any other. What the controller holds
the reviewer to is the comparison of its verdict with what it presented:

```text
needs_fix_round == false  and  a presented record is not PASS   -> refused
```

The refusal is a correction in `_invoke_phase`, before anything is planned
or posted. Its text names each failing
definition by its index and asks for an actionable finding that names it.
At the correction bound it is the usual `ControlResultValidationError`:
the phase stays `REVIEW` and nothing is published. A result with findings
over a failure, and a clean result over all-`PASS` records or an empty set,
are accepted as before. A clean result accepted here is what the round's
review certificate records: if the round completes, the write that enters
`READY_FOR_MERGE` issues it from the records this check
compared the verdict with (ADR 0006 D12; [workflow.md](workflow.md),
"Candidate validation gates").

Producers (`ANALYZE_EXECUTE`, `FIX`, `REPLAN_REEXECUTE`) are not asked
about validation either: their `tests` / `verification` fields stay the
agent's account, and the controller validates the exact candidate the
result names before anything is published. A failure there is not a
correction of the result; see the workflow guide.

### The change brief and the controller's verification section (#624)

`REVIEW` and `FIX` prompts hold `{{CHANGE_BRIEF}}`
(`change_brief.render_brief`), rendered when the launch is prepared from a
fresh read of the issue's labels, the diff of the reviewed merge base to
the reviewed HEAD, and the validation records the round's `review_evidence`
binding names. Every line opens with its source. `**controller-observed**`
lines give the diff's size (the shadow measure, which no budget enforces),
the issue's path contract and whether the changed paths are inside it, and
each bound record's outcome. `**agent claim**` lines name what the reader
must not take as verified: the PR's title and description, including any
section in it that looks like the controller's, and the earlier findings
and FIX resolutions. A plan or dry run renders a placeholder and reads
nothing. What could not be read is stated as unknown, never as zero or as
no contract.

A description the controller composes carries its own section, headed
`## Verification by the AutoForge controller`
(`change_brief.verification_section`, `effects.verified_text`): the commit
it describes, one line per validation record of that commit, and the
agent's `tests` entries (`verification.tests_run` for a replan) compared
with those records. Each entry gets one of four verdicts
(`change_brief.compare_claim`): it agrees with a record, disagrees with
one, names a command the controller ran with no outcome that can be
compared, or names no command the controller ran. An entry names a record
when the record's command line is part of it; its outcome is read from the
words around the command: a failure word or a negated pass (`did not pass`)
states a failure, a pass word a pass, and a negated failure (`0 failed`,
`no errors`) states no failure and, alone, no pass. Both or neither is no
outcome that can be compared. Entries are cited by number and never quoted.
The comparison is published only there: it is not persisted, and a later
`REVIEW` brief does not repeat it (the maintainer's decision on #624).

Because that heading is the controller's, `pr_body` (`ANALYZE_EXECUTE`,
`REPLAN_REEXECUTE`) and a `pr_body_update`'s `body` are refused when they
contain it, compared without regard to case or spacing
(`result_parser.controller_section_problem`); the refusal is an ordinary
correction. The rule keeps a plain imitation out of text published beside
the section. It proves nothing about authorship: other characters pass it,
and whoever can edit a description on GitHub can write the heading there.
The section itself says that it is not signed. The rule is the parser's, for
a result it accepts now; a journaled K2, K7 or K12 record is re-validated
without it (`result_parser.journaled_pr_body`, `journaled_pr_body_update`),
because protocol 25 planned agent text holding the heading before #624 and
such a pending write still completes as it was planned (PR #656 R1-F1; ADR
0004 D13.15).

### Review payload bounds

Review output is untrusted project data, and every accepted finding is
persisted in full in `state.open_findings` (a full atomic rewrite of
`state.json`) and rendered verbatim into the next FIX prompt, or, when the
round went stale or `unblock --rereview` gave up its FIX, in
`state.prior_findings` and rendered into the next
REVIEW prompt as findings to re-check (same shape, same bounds). The parser
therefore bounds what a `REVIEW` result may carry (`src/autoforge/result_parser.py`):

```text
MAX_FINDINGS_PER_REVIEW         findings per review round
MAX_FINDING_RESOLUTION_CHARS    required_resolution length (after stripping)
MAX_FINDING_TITLE_CHARS         title length
MAX_FINDING_LOCATION_CHARS      location length
MAX_FINDING_ID_CHARS            id length (checked before the id's shape)
MAX_ROOT_CAUSE_LINKS            same_root_cause_as ids per finding (8; count checked first)
MAX_FINDING_CRITERION_CHARS     criterion length (64, after stripping)
```

The id bound exists because the id's shape (`R<round>-F<n>`) does not bound
its length, and the id is persisted and rendered like every other finding
field. It is checked before the shape and round checks so an oversized id is
never quoted in a rejection message. A `FIX` resolution's `finding_id` must
equal an accepted finding's id, so the same bound is applied to it at parse
time rather than after the engine's coverage check.

The failure mode is **rejection, never clipping**: the findings are the work
the FIX round has to act on, so clipping them would silently drop work,
whereas a rejected `CONTROL_RESULT` is correctable (the reviewer re-emits a
bounded result through the ordinary correction retry) and leaves state
unchanged. The rejection message states the offending size and the limit,
never the oversized text. The count is checked before any element is parsed.

Each parser bound is at or below the corresponding persisted-evidence bound
in `loop_guard` (`MAX_PERSISTED_FINDINGS_PER_ROUND`,
`MAX_PERSISTED_RESOLUTION_DIGESTS`, `MAX_REQUIRED_RESOLUTION_CHARS`), so a
round the parser accepted is always retained complete in `review_history`;
the `loop_guard` clipping and its truncation markers remain as a defence for
state persisted before the parser bounds existed or edited outside the
controller. The resolution bound is not merely *equal* to the parser's: the
engine redacts every finding between the parser and the history, and
redaction can lengthen a text (a one-character secret becomes the
14-character marker), so `MAX_REQUIRED_RESOLUTION_CHARS` is computed as the
parser bound times `redaction.MAX_GROWTH_FACTOR`, not restated as a number,
so neither input can drift from it. Otherwise a resolution at the parser
bound that quotes a token would be clipped after it was accepted, the round
marked truncated, and every later replan of that PR refused (#33). The
review prompts state every parser bound (the id bound included) through
template variables that the engine fills from the same constants, so the
number the reviewer is told is the number it is held to.

### Root-cause links and criterion (#452)

A finding may carry two optional fields, absent (or `null`) when it makes
no such claim:

```text
same_root_cause_as   list of at most MAX_ROOT_CAUSE_LINKS distinct finding ids
                     R<k>-F<n> with k below the result's round: the earlier
                     findings of this PR this one shares a root cause with
criterion            one line of at most MAX_FINDING_CRITERION_CHARS printable
                     characters: the acceptance criterion or standard it is about
```

The parser checks each link's shape: the count before any element, each
id's length before its shape (so an oversized id is never quoted), and it
refuses a self-link, a link to this round or a later one, and a repeated
id. It cannot see the PR's history, so the engine checks the rest in
`_check_review_result`, before anything is planned or posted: every link
must name a finding some round of the PR's `review_history` recorded
(`loop_guard.recorded_finding_ids`, a stale round's included, since its
findings were carried rather than resolved). Every refusal is a
correction of the result, never a clip or a silent drop of the link. The
`criterion` is held to the one-line control-character rule and to the
published-content policy, since the round's comment shows it.

`Finding.to_dict` writes either key only when the finding makes the claim,
so a finding without them is stored without them, and a `REVIEW`
completion context still equals its re-parse. The comment renders `Criterion: <criterion>` and
`Same root cause as: <ids>` as blocks of their own under the finding's
heading, only when present. `review_record` persists both beside
`id`, `classification` and `required_resolution`; on load a present
value is validated and a malformed one fails loudly
([state-and-recovery.md](state-and-recovery.md)).

**Trust.** Both fields are the reviewer's claims, untrusted like the rest
of the finding. They may be used only to stop or slow the REVIEW/FIX loop
(the stagnation rules of #454 and #455), never to advance it, mark a
finding resolved or relax a gate. They are recorded so that a later rule
can tell the same problem reworded from a new one, and a false link can
cost at most a human look at a `BLOCKED` run. The FIX class mode below
(#455) is the first reader: a link can add a prompt section and ask a
`fixed` resolution for a rationale, nothing more.

**What a link asks for (#456).** `review.md` tells the reviewer what a
finding asks for in two cases these fields exist for. Neither is checked by
the controller, and neither clears a finding: classification and severity
rules are unchanged, and a real defect stays a finding.

- *A recurring class.* When a finding is another instance of an earlier
  finding whose `fixed` commit addressed only that instance, the reviewer
  links it through `same_root_cause_as`, and its `required_resolution`
  asks for a change of mechanism that removes the class, not another
  regression for this example. That link is what puts the finding in the
  FIX class mode below.
- *An unbounded criterion.* When an acceptance criterion cannot be decided
  or bounded as worded, the reviewer says so in `spec` and in the finding
  about it (named in its `criterion`), states the bounded reading it would
  accept so that a human can decide, and files no further instances of
  the same unbounded demand. A FIX that finds no bounded design meets the
  demand as worded answers with the `blocked` route below.

### A finding's anchor (#651)

A finding may carry an optional `anchor`, absent or `null` when it makes no
such claim:

```text
anchor   {"path": <repository-relative path, at most MAX_ANCHOR_PATH_CHARS>,
          "line": <1..MAX_ANCHOR_LINE>,
          "side": "RIGHT" (default) | "LEFT",
          "start_line": <optional, below line>}
```

The parser checks the shape only: an object with no other key, a path that
is one line of printable text with no leading `/` and no empty, `.` or `..`
component, integer lines (a boolean is no integer), and a start line below
the line. Unlike every other finding field, a malformed anchor is neither a
correction nor clipped: the parser drops it, the finding is kept without
one, and the reason reaches the step's message (#651: the result is never
rejected for an anchor, so no correction launch is spent on it). The stored
form holds only a well-formed anchor, so on load an anchor that does not
parse is a finding not in the parser's stored form, which is corruption.
Whether the lines are in the diff is not the parser's to know. The
controller reads it from GitHub before planning
(`src/autoforge/inline_review.py`), and an anchor outside the diff only
leaves the finding without an inline comment. Neither makes the result
invalid.

**Trust.** The anchor is the reviewer's claim, like `same_root_cause_as`.
It decides only where the controller also shows the finding (K14, see
[github-safety.md](github-safety.md), "A round's inline review and its
threads"), never the verdict, a finding's resolution or a gate.
`Finding.to_dict` writes it only when present, so a finding without one is
stored as before. It is kept in the REVIEW completion context and in
`open_findings` / `prior_findings`, where nothing reads it, and is not part
of a `review_history` entry.

### Control characters in finding text

A finding's one-line fields (`title`, `location`, `criterion`) may carry
**no control character at all**; `required_resolution` and a `FIX` `rationale` may carry a
newline or a tab and nothing else (#78). The class is
`prompts.CONTROL_CHARS` -- C0 and C1 controls, DEL, and the Unicode line and
paragraph separators -- defined once: `escape_inline` renders exactly those
characters as `\xNN` / `\uNNNN` escapes when a one-line field is placed in
a FIX prompt, and the parser imports the same class to refuse them at parse
time, so the set a reviewer is held to is the set the renderer would
otherwise have to rewrite. The reason is the same as for the size bounds: a
value the controller must alter before it can show it is not the reviewer's
finding any more, and the renderer's escape was a containment, not a
rendering the fixer was meant to read. A tab is refused in a one-line field
(it is inside the escaped class, and a title has no use for one) and kept in
a multi-line field (it is ordinary indentation in a quoted snippet). A
rejection names the field, the code point (`U+XXXX`) and its index into the
stripped value, never the text, and the length bound is checked first so
that index is always into a value of accepted size. `escape_inline` and the
resolution indentation stay in the renderer unchanged, as the defence for
state persisted by a controller without this rule or edited by hand. Fields
that are not rendered on one line of a prompt (`summary`, `message`,
`tests_attempted`) keep their existing rules; the
one-line `ANALYZE_EXECUTE` fields are under the rule ("ANALYZE_EXECUTE
fields" below).

### Fix payload bounds

A `FIX` result is untrusted in the same way and is persisted the same way:
every accepted resolution is stored whole (after redaction) in
`state.last_fix_resolutions`. The parser therefore bounds the `FIX` payload with the same policy
(rejection, never clipping; the message states the size and the limit,
never the text; the count is checked before any element is parsed):

```text
MAX_RESOLUTIONS_PER_FIX         resolutions per FIX (== MAX_FINDINGS_PER_REVIEW)
MAX_FIX_RATIONALE_CHARS         rationale length (after stripping), both modes
MAX_URL_CHARS                   any URL field, checked before the URL is parsed
MAX_ACCEPTANCE_BODY_CHARS       an acceptance action's body (60000), REMOTE only
MAX_ACCEPTANCE_ACTIONS_PER_FIX  acceptance actions per FIX result (1), REMOTE only
MAX_OPERATOR_COMMENT_CHARS      an operator action's body (16000), REMOTE only
MAX_OPERATOR_ACTIONS_PER_FIX    operator actions per FIX result (4), REMOTE only
MAX_OPERATOR_ISSUE_NUMBER       an operator action's issue number (999999999)
```

The resolution count is equal to the finding count by construction: the
engine already refuses a resolution whose `finding_id` is not an open
finding, so a `FIX` can never legitimately carry more resolutions than the
controller accepted findings, and the count bound only moves that refusal
before the elements are parsed. The rationale bound is pinned below the
persisted `MAX_REQUIRED_RESOLUTION_CHARS` through `redaction.MAX_GROWTH_FACTOR`
in the same test that pins the review bounds, so a redacted rationale is
never larger than a redacted resolution. A `commit_sha`, when present, must
have the shape of a git SHA (`_SHA_RE`, the same rule as every required SHA
field; see "SHA fields" above); a SHA rejection quotes the value only when
it is short enough to be one and otherwise states its length. Every URL
field (`follow_up_issue_url`,
`issue_url`, `next_issue_url`) is bounded by
length before `validation.parse_*` sees it, because those parsers quote the
URL in their error and that error reaches the correction prompt and the run
log; a malformed `follow_up_issue_url` is thereby a validation error of the
`FIX` result rather than a `ConfigurationError` raised later by the engine,
and a malformed `next_issue_url` a validation error of the `UPDATE_EPIC`
result rather than a selection for the engine to reject: the shape of the
field is the parser's, which issue it names is the engine's
([github-safety.md](github-safety.md), "After FIX" for the issues a
deferral may name, "After UPDATE_EPIC"), and an
oversized value is never quoted into `next_issue_rejections`, the
re-selection prompt or the run log. The fix prompts state the bounds
through template variables filled from the same constants.

### ANALYZE_EXECUTE fields

The agent publishes nothing in `ANALYZE_EXECUTE` (ADR 0004, #161): it
commits on its worktree's detached `HEAD`, and the controller pushes that
commit to `autoforge/<n>` and opens (or adopts) the PR with the agent's
text. The result therefore names no PR, branch or push target; `pr_url`
and `branch` are not keys of this phase any more.

| Key | Rule |
|---|---|
| `issue_url` | required issue URL, bounded by `MAX_URL_CHARS`; the engine compares it with the run's issue by identity (repository and number), never as a string |
| `head_sha` | required SHA ("SHA fields" above); a cross-check only: the engine reads the worktree's `HEAD` itself and refuses a value that differs from it |
| `pr_title` | required, one line (no control character), at most `MAX_PR_TITLE_CHARS` (256) |
| `pr_body` | required, multi-line (newline and tab only), at most `MAX_PR_BODY_CHARS` (60000), leaving room under GitHub's body limit for the verification section the controller puts before it (at most `MAX_VERIFICATION_CHARS`, 3000) and the two lines it appends; it may not contain the section's heading ("The change brief and the controller's verification section" above) |
| `tests` | optional list of one-line strings, at most `MAX_TESTS_REPORTED` (50) entries of `MAX_TEST_CHARS` (500); recorded, and never published as text: the verification section publishes only how each entry, by number, compares with the controller's records |

Every bound rejects, never clips, and the message states the size and the
limit, never the text. `pr_title` and `pr_body` pass the published-content
policy (`published_text_problem`; [github-safety.md](github-safety.md),
"Published content"): no controller marker opener, no credential class, no
closing keyword followed by an issue reference (the controller writes
`Closes #n` itself, after the body), and no `@`-mention outside code. What
the parser cannot see is the engine's: the worktree's `HEAD` (detached,
equal to `head_sha`, descending from the recorded base and branch head),
the commit messages of the published range (`commit_message_problem`), and
the composed body (the agent's body, `Closes #n` and the marker) judged as a
whole with `published_payload_problem`. Each refusal is an ordinary
correction with nothing pushed or created
([github-safety.md](github-safety.md), "After ANALYZE_EXECUTE").

### FIX fields

The fixer publishes nothing in REMOTE `FIX` (ADR 0004, #163): it commits on
its worktree's detached `HEAD`, and the controller creates the follow-up
issues it asks for, appends the deferral markers and pushes that commit to
the PR branch. The result therefore names no push target; `new_head_sha` is
not a key of this phase any more.

| Key | Rule |
|---|---|
| `previous_head_sha` | required SHA; a cross-check only: the engine refuses a value other than the reviewed HEAD the open findings are bound to |
| `head_sha` | required SHA; a cross-check only: the engine reads the worktree's `HEAD` itself and refuses a value that differs from it |
| `resolutions` | required list, at most `MAX_RESOLUTIONS_PER_FIX`, distinct `finding_id`s; the engine refuses any set other than exactly the open findings |
| `resolutions[].resolution` | `fixed`, `follow_up_created`, `no_change_with_rationale`, `acceptance_action` (#211), `operator_acceptance` (#243) or `pr_body_update` (#423) |
| `resolutions[].commit_sha` | optional SHA, on `fixed` only; the engine refuses one outside the commits after the reviewed HEAD up to `head_sha` |
| `resolutions[].follow_up_issue_url` | on `follow_up_created` only, exclusive with `follow_up_issue`: an issue URL bounded by `MAX_URL_CHARS`; the engine refuses one it did not hand over and the current issue |
| `resolutions[].follow_up_issue` | on `follow_up_created` only, exclusive with `follow_up_issue_url`: an object with `title` (one line, at most `MAX_FOLLOW_UP_TITLE_CHARS`, 256) and `body` (multi-line, at most `MAX_FOLLOW_UP_BODY_CHARS`, 60000), both non-blank |
| `resolutions[].acceptance_action` | on `acceptance_action` only, and required there: exactly `{"kind": "issue_comment", "body": "<Markdown>"}`; `body` multi-line, non-blank, at most `MAX_ACCEPTANCE_BODY_CHARS` (60000); a `url`, `issue`, `repository`, `target`, `method`, `path` or `command` key is refused by name, any other key as unknown, any other kind as unsupported; at most `MAX_ACCEPTANCE_ACTIONS_PER_FIX` (1) per result |
| `resolutions[].operator_acceptance` | on `operator_acceptance` only, and required there: exactly `{"actions": [...]}`, 1 to `MAX_OPERATOR_ACTIONS_PER_FIX` (4) actions, each exactly `{"kind": "related_issue_comment", "issue": <n>, "body": "<Markdown>"}`; `issue` a JSON integer from 1 to `MAX_OPERATOR_ISSUE_NUMBER`, never a URL or `#n`, and not twice in one finding; `body` multi-line, non-blank, at most `MAX_OPERATOR_COMMENT_CHARS` (16000), with no image or raw HTML outside code; a `url`, `repository`, `owner`, `repo`, `target`, `method`, `path` or `command` key is refused by name at either level, any other key as unknown, any other kind as unsupported; at most `MAX_OPERATOR_ACTIONS_PER_FIX` (4) across the result, never beside an `acceptance_action` |
| `resolutions[].pr_body_update` | on `pr_body_update` only, and required there: an object of `body`, `title` or both, at least one (#643); `body` multi-line, non-blank, at most `MAX_PR_BODY_CHARS` (60000); `title` one non-blank line, at most `MAX_PR_TITLE_CHARS` (256), under `pr_title`'s rules (`validate_pr_title_update`); each stripped before it is stored; a `url`, `pr`, `issue`, `repository`, `target`, `method`, `path` or `command` is refused by name, and every other key as unknown |
| `resolutions[].rationale` | at most `MAX_FIX_RATIONALE_CHARS`; at least `MIN_RATIONALE_CHARS` on `no_change_with_rationale`, `acceptance_action`, `operator_acceptance` and `pr_body_update`, and on `fixed` for a finding in class mode (#455, below; the engine's check) |
| `tests` | optional list of one-line strings, at most `MAX_TESTS_REPORTED` (50) entries of `MAX_TEST_CHARS` (500); recorded, never published |

A new follow-up issue's `title` and `body` pass the published-content
policy (`published_text_problem`), so a body carries no marker: the
controller follows it with its own reference to the PR and finding and the
finding's marker, and judges that composed body as a whole with
`published_payload_problem`. What the parser cannot see is the engine's:
the worktree's `HEAD` (detached, equal to `head_sha`, the reviewed HEAD or a
descendant of it), the commit messages of the published range
(`commit_message_problem`), a `fixed` finding with no commit, and which
issue a deferral names. Each refusal is an ordinary correction with nothing
created, appended or pushed ([github-safety.md](github-safety.md), "After
FIX"). The persisted `last_fix_resolutions` keeps its shape: a deferral is
recorded with the URL of the issue GitHub read back, whichever form asked
for it.

An `acceptance_action` (#211) asks the controller to publish one comment on
the run's own issue: the evidence a finding or acceptance criterion asks to
have posted there. Its `body` passes the published-content policy like a
follow-up's; the controller derives the target from state, puts its own
header above the text and the finding's `ai-acceptance` marker below it,
and judges that rendered comment as a whole (`published_payload_problem`,
`published_markdown_problem` on what precedes the marker, and the comment
limit). The engine also refuses it under `safety.acceptance_actions: off`,
when its action id is one the operator declined for the round, and once the
round holds `MAX_DECLINES_PER_ROUND` (16) declines (PR #221 R3-F1). It
never names a commit or a follow-up, it is never a deferral, and it claims
no other external change: work that needs a secret, a repository setting,
hardware or a manual check stays `"status": "blocked"`. The recorded
resolution carries the verified comment's URL as `acceptance_comment_url`
(`""` for every other resolution), and the next reviewer receives it as
data.

An `operator_acceptance` (#243, ADR 0004 K10) asks the operator to post a
comment on another issue of the run's repository, one the run's issue
references or the EPIC; the controller never posts it and only verifies
it. Its `body` passes the published-content policy and the operator
rules (`validate_operator_comment_body`; [github-safety.md](github-safety.md),
"Published content"). The parser does not know the repository, so the
engine applies the link rule (every link inside the run's repository,
`operator_comment_link_problem`) when it checks the result. The engine
renders each action as the controller's header, the text and the action's
`ai-operator-comment` marker, judges that payload as a whole, and also
refuses the resolution under `safety.acceptance_actions: off`, when the
entry recorded no allowed target, at the shared decline bound (K9's and
K10's declines of the round together), for an issue outside the entry's
allowed set, for a (finding, target) already verified this round, for an
action id the operator declined for the round, and for a target GitHub
answers as missing or as a pull request; any other conclusive failure
reading a target blocks instead ([github-safety.md](github-safety.md),
"After FIX"). Like an acceptance action it names no commit or follow-up and
claims no other external change. The recorded resolution carries the
round's verified comments as `operator_evidence` (`[]` for every other
resolution), and the next reviewer receives them as data
(`operator-evidence.md`).

A `pr_body_update` (#423, ADR 0004 K12) asks the controller to replace the
description of the run's own PR with the text, its title with the `title`
(#643), or both. The text obeys the rules of
"Published content", so it holds no controller marker and no closing
reference: the controller keeps those above it, where nothing the text leaves
open can reach them. The title obeys them too, and the controller keeps
nothing of the old title: it holds no title convention. Findings resolved this
way in one result carry byte-identical text and title, or leave the same one
out, or the result is refused: there is one replacement per result, and
nothing composes several. It needs no commit, and
when every finding is resolved without one, `head_sha` equals the reviewed HEAD.
The engine also refuses it under `safety.pr_body_updates: off`, when this `FIX`
entry recorded no body it offers to replace, when this launch's `pull-request.md`
does not quote that body whole and unchanged, for a request carrying a title when
that file does not show the title the entry recorded exactly (redacted, escaped,
rewritten by `gh` or edited between the entry's read and the launch's; PR #653
R1-F3, the description alone still offered), at the shared decline bound, when
the body the controller would compose breaks the published-content rules or
GitHub's limit, and for an action id the operator declined for the round. A body
changed since the entry read it is no correction, because the agent cannot know:
the phase blocks with nothing planned, and so does a title the update replaces
that changed since. The recorded resolution carries a receipt
as `pr_body_update` (`action_id`, `pr_url`, `base_sha256`, `body_sha256`,
`base_title_sha256`, `title_sha256`, `reviewed_head_sha`, `changed`; the title's
digests `""` when the title was left alone; null on every other resolution),
which proves bytes only: the next reviewer reads the description and title in
`pull-request.md` and judges them.

### Class mode for recurring findings (#455)

Every FIX launch's read context carries `review-history.md`
(`read_context.render_review_history`): the PR's rounds before the one
being fixed, newest first, each with its result, reviewed HEAD and comment,
one row per finding with its classification, its `same_root_cause_as` links
and the resolution and commit or follow-up issue its round's FIX reported
(`review_history[].fix_resolutions`, #453), and the reviewer's `criterion`
and a `MAX_HISTORY_EXCERPT_CHARS` (200) character excerpt of each demand,
quoted as untrusted data. It keeps no rationale, since the history keeps
none. It is bounded to `MAX_HISTORY_ROUNDS` (20) rounds and
`MAX_HISTORY_FINDINGS_PER_ROUND` (40) findings of each, and every cut is an
`[AutoForge omitted ...]` line; a round whose FIX is unknown (recorded
before #453, or absent from the history) is said to be unknown, never shown
as unresolved. Like every read-context file it is a convenience, never read
back.

`loop_guard.recurring_chains` puts an open finding in class mode when its
`same_root_cause_as` links, followed through the links of the findings they
name, reach at least one earlier finding whose round's FIX resolved it
`fixed`. An instance fix of that root cause was tried, and the reviewer says
the problem came back. For such a finding the FIX prompt's `{{CLASS_MODE}}`
renders `class_mode.md`: one line per finding naming its chain, newest first,
with each member's resolution and commit, and the rule that another instance
fix will not resolve it. Without such a finding the variable is `""` and the
prompt has no such section; the template still requires the variable, so a
render without it fails.

In `_check_fix_claims` (a successful FIX and a partial one alike), a
`fixed` resolution of a finding in class mode must carry a `rationale` of at
least `MIN_RATIONALE_CHARS` characters naming the change of mechanism; one
without is refused through the ordinary correction, with nothing pushed.
The controller checks only that the rationale is present and within the
parser's bounds; whether it holds is the next reviewer's to judge. The
chain is read from state the FIX does not change, so the prompt and the
check agree.

The prompt also names the way out for a demand no bounded design can meet
as worded (an open-ended set to enumerate one instance at a time, or a
conflict with the issue or another finding): `"status": "blocked"` with a
`message` that states the requirement question for a human, never another
instance patch reported as `fixed`. Such a result is an ordinary agent
block: the engine stores the redacted, bounded `message` as `block_reason`
and stops `agent-blocked`, or, with `unresolved`, it is a partial fix
(below).

### A blocked FIX's partial fix

A `FIX` result whose `status` is `blocked` is a plain block, and the
controller reads only its `message`, unless it carries `unresolved` (#433).
That key, and nothing else, makes it a partial fix: the fixer resolved some
findings, at least one by a commit, and needs a human for the others. A
blocked result shaped like a fix but without `unresolved` stays a plain
block, and the step's message says that none of its other fields was read. A
partial fix is validated by the parser as strictly as a successful result,
so a malformed one is corrected, never read as a plain block:

| Key | Rule |
|---|---|
| `message` | required and non-blank, as for every block; stored redacted and bounded by `MAX_BLOCK_REASON_CHARS` with the plan, and quoted by the stop |
| `previous_head_sha`, `head_sha` | required SHAs, the same cross-checks as a successful result's |
| `resolutions` | required, non-empty, every rule of a successful result's (each kind, the one acceptance action, never with operator actions, one PR description); at least one is `fixed`, since a partial fix publishes the commits it made |
| `unresolved` | required, non-empty list of exactly `{"finding_id", "reason", "blocks_publication"}`; `reason` non-blank, multi-line, at most `MAX_FIX_RATIONALE_CHARS`; `blocks_publication` a JSON boolean, never absent or null |
| `tests` | optional, as a successful result's |

Every resolution kind is accepted because a partial fix is published exactly
as a successful result is (PR #475 R1-F2): an acceptance action, operator
actions and a PR description update are planned before the push and hold
it, waiting for the operator as they would. Accepting `fixed` alone, as the
first version did, told the fixer to leave such a finding `unresolved`, and
the push then went out without the approval or verification a successful
FIX would have waited for. The prompt says a finding the fixer can resolve
by any kind belongs in `resolutions`, and `unresolved` holds only what no
kind expresses.

A kind can be unavailable, though: `safety.acceptance_actions` or
`safety.pr_body_updates` is `off`, the entry offers no operator target or no
body to replace, or the operator declined the action this round. The need is
still a write that a FIX plan orders before every push, and no plan can
order it now, so leaving the finding `unresolved` must not let the push go
out ahead of it (PR #475 R2-F2). Which need an unresolved finding has is not
knowable to the controller, and its `reason` is the fixer's prose, never
read to decide. So each entry carries the fixer's typed answer,
`blocks_publication`: `true` when what the finding needs must be on GitHub
before the commits are (always for such an unavailable write, and whenever
the commits would mislead a reviewer without it), `false` only when the
commits can be pushed and reviewed while it stays open (a secret, a
setting, a decision that does not change them). The prompt requires `true`
for an unavailable write, and a correction of an unavailable kind in a
partial fix names it. A result with one `true` entry is *held*: the engine
checks none of its claims, plans and sends nothing, and stops
`agent-blocked` with the fixer's message, the commits left in the agent
worktree for the next fixer launch. The answer is not stored: only a result
that is published is planned.

The two lists name distinct findings, at most `MAX_RESOLUTIONS_PER_FIX`
together. What the parser cannot see is the engine's, before a result that
is not held is accepted, each refusal a correction with nothing pushed: the
two lists name exactly the open findings; each resolution meets a successful
FIX's engine rules (`_check_fix_claims`), so a finding with a follow-up
issue the entry found is resolved with that issue or left unresolved; and
the candidate meets every FIX candidate rule, which, as one resolution is
`fixed`, makes it a descendant of the reviewed HEAD
([github-safety.md](github-safety.md), "A blocked FIX's partial fix").

### REPLAN_REEXECUTE fields

The replan agent publishes nothing (ADR 0004 K1 and K7, #164): it commits on
its worktree's detached `HEAD`, built on the default branch head the
controller fetched and named, and the controller pushes that commit to the
branch it derives from the issue and the transaction id and creates the
replacement PR with the agent's text. The result therefore names no
replacement PR, branch or push target; `replacement_pr_url`,
`replacement_branch` and `replacement_head_sha` are not keys of this phase
any more.

| Key | Rule |
|---|---|
| `issue_url`, `previous_pr_url`, `previous_branch`, `previous_head_sha`, `execution_attempt` | required; cross-checks only: the engine refuses any value other than the transaction's checkpoint (URLs by identity) |
| `head_sha` | required SHA; a cross-check only: the engine reads the worktree's `HEAD` itself and refuses a value that differs from it |
| `historical_findings_considered`, `unique_failure_constraints` | required non-negative integers, the second at most the first; the engine refuses fewer findings than the controller preserved, and renders both into the transaction marker it publishes |
| `verification` | required object: `tests_run` (list of strings) and `tests_passed` (boolean); the engine rejects `false` |
| `previous_pr_disposition`, `fresh_review_round` | required, exactly `superseded` and `1` |
| `pr_title`, `pr_body` | the bounds, line rules and published-content policy of `ANALYZE_EXECUTE`'s (above), shared through `validate_pr_title` / `validate_pr_body` |

`pr_body` carries no marker: the controller follows it with `Closes #n`,
the issue's implementation marker and the transaction marker it renders
from the validated counts (`replacement_pr_body`), and judges that composed
body as a whole with `published_payload_problem`. What the parser cannot
see is the engine's (`_check_replan_result`), and it splits two ways. What
the agent can repair is an ordinary correction with nothing pushed or
created: the composed body, a `HEAD` attached to a local branch or not
readable, and the commit messages of the published range
(`commit_message_problem`). What contradicts the checkpoint is a rejection,
persisted as `REJECTED` before any effect: a cross-check that does not
match, `tests_passed: false`, too few findings considered, a `head_sha`
that is not the worktree's `HEAD`, and a `HEAD` that is the recorded base
itself or does not descend from it
([replan-transaction.md](replan-transaction.md), "The controller publishes
the replacement").

### UPDATE_EPIC fields

The agent publishes nothing in `UPDATE_EPIC` (ADR 0004): the controller posts
`progress` as the EPIC progress comment and writes `roadmap_section` into the
EPIC body, so both are validated as text that will be published under the
operator's identity.

`progress` is required in the phase's launch result (the `FULL` request of
`result_parser.UpdateEpicRequest`): non-blank, multi-line text with no other
control character, at most `MAX_PROGRESS_CHARS` (16384, rejected by size,
never clipped), with no marker and no URL at all: `://` of any scheme or a
`www.` host, refused even inside code (`_PROGRESS_URL_RE`, #160). The
controller appends the `ai-epic-progress` marker itself, and the marker
names the issue and the PR; the prompt asks for `#n` references instead of
links. `roadmap_section` is not under this rule and may link PRs.

`progress` and `roadmap_section` both pass the published-content policy
(`published_text_problem`; [github-safety.md](github-safety.md),
"Published content"): no controller marker opener (`<!-- ai-` or
`<!-- autoforge-`, any spacing or case, `AGENT_MARKER_OPEN_RE`), no
credential class (named, never quoted), no closing keyword followed by an
issue reference, and no `@`-mention outside code. The engine also judges the
comment exactly as it would be posted (the text, a blank line, the marker)
with `published_payload_problem` before anything is saved or posted, and a
refusal is an ordinary correction.

A re-request (D4.7, `prompts/update_epic_rerequest.md`) is launched only
after the progress comment is published, for an input a persisted rejection
voided. Its result carries exactly the keys of its request, and any other
key is refused, `progress` included, even as `null`. The refusal counts the
unknown keys without quoting them:

| Request | Keys |
|---|---|
| `SELECTION` | `next_issue_url` (required key) |
| `SELECTION_WITH_ROADMAP` | `next_issue_url` (required key), `roadmap_section` (optional) |
| `ROADMAP` | `roadmap_section` (required, non-blank) |

`next_issue_url` is required (`null` when the EPIC is complete) and shaped
as above. `roadmap_section` is optional at parse time: absent, `null` or
blank is "none returned"; a present value must be a string, is bounded by
`MAX_ROADMAP_SECTION_CHARS` (rejected by size, never clipped: the controller
writes it verbatim into the EPIC body, so a truncated roadmap would be
published), may contain newlines and tabs but no other control character,
and must not contain any `<!-- ai-` controller marker (the roadmap markers
are written by the controller around the section; any other marker would
plant a durable claim in an open issue the controller scans). The refusal
is the scanner's own opening, `CONTROLLER_MARKER_OPEN_RE` (`<!--`, any
whitespace or none, `ai-`), on which every `autoforge.claims` marker
pattern is built, so `<!--ai-` and `<!--\nai-` are refused exactly because
the scanner would read them. Whether a
section is *required* is the engine's decision from persisted state
(`workflow.epic_update_every`, or the EPIC being reported complete), made
after the result parses ([github-safety.md](github-safety.md), "EPIC
updates"). A required section that is missing is a
`ControlResultValidationError` ("missing required field 'roadmap_section'"),
so it takes the correction path before anything is posted.

### Whole-block bound and truncated stdout

The accepted payload is persisted whole (`control-result.json` and one
`events.jsonl` line per invocation) and its fields are what the next phase
acts on, so the block as a whole is bounded where it is accepted:
`MAX_CONTROL_RESULT_CHARS` (`src/autoforge/result_parser.py`) is the most
raw JSON text the parser will decode. It is checked by size alone, before
`json.loads`, and an oversized block is rejected, never clipped, through the
same correction retry as any other malformed result; the rejection states the
size and the limit, never the text. The bound sits above the largest `REVIEW`
the field bounds admit in the worst JSON encoding (every character escaped as
`\uXXXX`), and `tests/test_result_parser.py` pins that relation, so the
field bounds -- not the block bound -- are what a reviewer is held to. The
common prompt states the block bound through a template variable filled from
the same constant.

Agent stdout is itself bounded before the parser sees it. The executor keeps
at most `DEFAULT_MAX_OUTPUT_BYTES` (`src/autoforge/executor.py`) of each
stream -- the first half and the last half of what the agent wrote, with an
omission marker between -- so a runaway or adversarial transcript costs the
controller a bounded amount of memory, not its size. The block is the last
thing the agent writes, so the kept tail preserves a legitimate one. The
engine therefore searches only `stdout_tail`, the part captured contiguously
up to EOF, never the head: a block before the cut is either stale (the agent
wrote more after it) or spans the cut (head, marker and tail could assemble
into a document the agent never wrote), and neither is the agent's final
result. When the search of a truncated stdout fails, the rejection says so,
so the correction prompt tells the agent to keep its transcript short and end
it with the block. The whole marked stdout still reaches `stdout.log`, and
`execution.json` records `stdout_truncated` / `stderr_truncated`.

The FIX prompt these findings are rendered into is bounded by a constant
factor of the parser bounds, not by their sum: the renderer's safety measures
each cost characters (a control character in a one-line field becomes its
`\xNN` or `\uNNNN` escape, a newline inside a `required_resolution` is
indented under its finding, and the fence grows one past the longest backtick
run in the findings). The engine test for the largest round covers each of
those shapes, not only plain text; the shapes the parser now refuses (#78)
are seeded into state directly, since no review can deliver them any
more, and the bound must still hold for them.

---

## Findings versus observations

A **Finding** means the current PR lifecycle still requires an explicit action.

Finding severity may be:

- blocked
- non-blocked
- nit

Severity does not change workflow behavior. If there is any actionable finding, another FIX round is required.

Use **Observations** for:

- optional improvements
- future ideas
- educational notes
- informational comments
- preferences that do not require action in the current lifecycle

Do not create endless review loops by labeling every optional suggestion as a Finding.

Finding IDs should remain stable and explicit, for example:

```text
R1-F1
R1-F2
R2-F1
```

---

A `CONTROL_RESULT` that validates is still only a *claim*: what the controller
must independently re-verify on GitHub after each phase is in
[github-safety.md](github-safety.md).
