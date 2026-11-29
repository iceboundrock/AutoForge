## Recurring findings: fix the class, not the instance

The reviewer linked these findings of round {{REVIEW_ROUND}} to earlier
findings of this pull request that share their root cause
(`same_root_cause_as`), and an earlier FIX resolved at least one of those
`fixed`. The problem came back after an instance fix, so another instance
fix will not resolve it. Each line names a finding of this round, then the
earlier findings of its chain, newest first, with what the FIX of their
round reported for them (the commit it named, when it named one). The ids,
resolutions and commits are the controller's records. The links are the
reviewer's claims: judge them against the code, and read
`review-history.md` for each earlier round.

{{CLASS_MODE_CHAINS}}

For each finding listed above:

- Look for the mechanism that lets the problem recur, not only for the next
  place it shows up. Example mechanisms are a guard at the one entry point
  every case goes through, a check that enumerates the cases from the code
  instead of from a list, or a test that fails for every instance of the
  class rather than for the one the reviewer named.
- A `fixed` resolution of it must carry a `rationale` (between
  {{MIN_RATIONALE_CHARS}} and {{MAX_FIX_RATIONALE_CHARS}} characters) that
  names the change of mechanism: what makes the class impossible, or caught,
  where the earlier commits patched instances. The controller refuses a
  `fixed` resolution of such a finding without one and asks you again. The
  reviewer judges whether the rationale holds.
- When no bounded design can satisfy the finding's demand as worded, do not
  resolve it as `fixed` with another instance patch. Report
  `"status": "blocked"` instead, as "When a finding needs a human" below
  describes, with a `"message"` that states the requirement question a human
  must answer.
