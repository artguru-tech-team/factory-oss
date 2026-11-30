# Result package

What the builder agent hands back for every brief, whether it succeeded or stopped.
The reviewer checks every claim against evidence; a claim with no evidence counts
as not done.

```markdown
## Result <brief ID>

Status:      <done | stopped | failed>                              (required)
             done = every "Done means" check proven below;
             stopped = a stop condition of the brief applied (say which);
             failed = the agent could not complete and no stop condition explains why
Level:       <L1 | L2>                                              (required)

### Diagnosis                                                       (required for L1)
<cause, evidence paths, and what a fix would need>

### Change                                                          (required for L2)
Branch:      agent/<slug>
Base -> tip: <base SHA> -> <agent's tip SHA>
Files:       <changed files, lines added/removed>
Patch / PR:  <patch file path or PR URL, base_sha <...>, tree_sha <...>>

### Proof
- Fail on base:  <command> -> <exit code and the failing assertion>   evidence: <path>
                 (Kind refactor, docs, copy or deps with no fail-first test: write
                 "none, Kind <kind>" and give the whole suite of every touched
                 project under Other checks)
- Pass on tip:   <command> -> <exit code and summary>                  evidence: <path>
- Mutation:      reverted the non-test part of the patch -> test failed again: <yes/no>   evidence: <path>
- Done means:    <each acceptance check> -> <how it was proven>        evidence: <path>
- Other checks:  <type-check, lint, the whole suite of each touched test file>

### Not claimed                                                     (required)
- <what was not tested or checked, e.g. "not run on mobile", "staging not tried">

### Notes for the reviewer
- <surprises, assumptions, follow-ups found but not done>

### Stopped or failed because                                      (required unless done)
<which stop condition applied, or what went wrong, and what is needed to continue>
```

Evidence files are raw command output, saved under `evidence/<brief ID>/` (or the
path reported in Proof). Never summarise a failing test as passing: paste the output.

The agent's own evidence is a claim. Before any merge, the reviewer re-runs:
the fail-first command on `base_sha` (must fail on the assertion), the same
command on `tree_sha` (must pass), and each "Done means" check on `tree_sha`.
Those runs, not the agent's, are the proof that counts.
