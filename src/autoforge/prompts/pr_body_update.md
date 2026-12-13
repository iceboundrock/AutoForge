A finding whose only remedy is a change to the description or the title of
this pull request may be resolved as `pr_body_update`: you ask the controller
to replace the description, the title, or both, of this run's own PR
({{PR_URL}}). Use it only when the review says the description or the title is
stale or wrong, or the finding is otherwise resolved by what they say. It is never a way to defer a finding, and never a
claim that any code, test or other external change was made.

You write the whole new description, as it should read, the whole new title,
or both. The current ones are in `pull-request.md` of the read context, the
description whole and as GitHub holds it: this resolution is offered only when
that file can show it so. Leave out the part you do not change: a title the
finding asks to change needs no new description, and the other way round.
When what the PR does has changed so that its title no longer says it, change
the title with the description in the same resolution. The controller derives
everything else: the target is always this PR, and it keeps its own closing
reference to issue #{{ISSUE_NUMBER}} and its own markers above your text, byte
for byte. So do not write them: your text holds no marker and no closing
reference, and the request names no URL, PR, issue, repository, target, method,
path or command. A result carrying any of them is refused.

{{PR_BODY_AUTHORIZATION}}

The controller replaces the description and the title only if each part you
replace is still exactly what you read when this phase began, and, when you
replace the title alone, the description is too. Otherwise it writes nothing
and stops, and a human decides. If they already read exactly as you ask,
nothing is written. Either way the finding is resolved only after the
controller has read them back from GitHub byte for byte, and the next review
still reads them and judges whether they are right. The controller keeps no
convention of its own in a title: it publishes yours as you write it.

No commit is needed for this resolution. When every finding is resolved this
way, or otherwise without a commit, report `{{REVIEWED_HEAD_SHA}}` as `head_sha`:
the controller replaces the description and returns to review at the same HEAD,
pushing nothing. When you also commit fixes for other findings, describe the
commit you report: the controller replaces the description first and pushes
only after that is verified.

Shape (in `resolutions`):

```json
{"finding_id": "<finding id>", "resolution": "pr_body_update",
 "rationale": "<why this description resolves the finding>",
 "pr_body_update": {"body": "<the whole new description, Markdown>",
                    "title": "<the new title, one line>"}}
```

- `pr_body_update` carries `body`, `title` or both, and nothing else.
- `body` is Markdown of at most {{MAX_PR_BODY_UPDATE_CHARS}} characters, under
  the rules of "What published text may contain" below.
- `title` is one non-blank line of at most {{MAX_PR_TITLE_UPDATE_CHARS}}
  characters, under the same rules.
- `rationale` follows the rules of `no_change_with_rationale` (at least
  {{MIN_RATIONALE_CHARS}} characters of concrete reasoning).
- No `commit_sha`, `follow_up_issue_url` or `follow_up_issue` on this
  resolution.
- A result holds one update. When several findings are resolved this way, each
  carries the same `body` and the same `title`, byte for byte, or leaves the
  same one out; a result whose updates differ is refused. Write one update that
  resolves them all.

Replacements of this round the operator declined:

{{DECLINED_PR_BODY_UPDATES}}
