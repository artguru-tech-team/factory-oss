---
name: factory-policies
description: Working policies for software factory builds and PRs. Use before building any feature (prototype-first policy) and before merging any PR (mandatory review loop and merge gate).
---

# Factory working policies

Two rules govern every feature build and every pull request in the software factory.

## 1. Prototype first

Before coding any feature:

1. Build a functional prototype first using the `factory-prototyper` agent: real screens, realistic mock data, all reachable states (empty, loading, error, toggled), and key interactions working.
2. Hand it to the owner via `factory proto add --product <key> --project <id> --feature "<name>" --file <proto.html> --thread <id> --look-at "..."` (served on `127.0.0.1` by `factory serve`), and wait for explicit validation from the owner. Passing your own checks is not validation.
3. Bug fixes and pure refactors are exempt from prototyping.
4. Write down every decision made during prototype validation (for example in `docs/DECISIONS.md` or the feature brief); the `factory-builder` agent and implementation must follow those recorded decisions over any preference.
5. Once the validated prototype is built, mark it with `factory proto built <id> --pr <N>`.

See `BRIEF.md` and `RESULT.md` in this skill directory for the standard build brief and result package templates used by `factory-triage` and `factory-builder`.

## 2. Review loop (every PR, no exceptions)

Every PR goes through the full loop before it can be merged. The PreToolUse merge gate hook (`hooks/merge_gate.py`) enforces step 4 by blocking `gh pr merge` and `gh api .../pulls/<n>/merge` unless the exact head SHA carries `factory/review=success` from a trusted account (`FACTORY_REVIEW_TRUSTED`, `review.trusted` in `factory config`, or the active `gh` login).

1. **Resolve the PR's risk-routed review plan:** run `factory review plan <owner/repo>#<pr>` first to get the enabled lenses, model per lens, quota-routed account, and max rounds. Untriaged PRs use the `high` plan; a migration or auth path needs at least `high`. The `money` tier, any PR touching a money path and any PR whose signals cannot be read are locked to every lens and at least 2 rounds (overrides cannot lower a money lock).
2. **Simplification pass:** when `simplify` is in the plan, run the `factory-simplifier` agent on the PR diff (reuse, simplification, efficiency, altitude) with its planned model. Apply behaviour-preserving fixes and push them first so reviewers inspect the simplified head.
2b. **Design pass (screens):** when the diff touches UI files (tsx, jsx, css, html, vue, svelte, e-mail templates), run the `factory-designer` agent (model sonnet; opus when the PR is the first build of a screen) on the PR with the preview URL when there is one. It judges the changed screens with Impeccable (`npx -y impeccable@4.13.16 detect` on the changed files, `impeccable-scan <url>` on the live page, desktop and mobile, then critique and audit), fixes blockers and important findings on the branch within the validated prototype and design system, and pushes. Review rounds then run on its head. A `needs-owner` finding (would change a validated design) is not fixed: file it with `factory ask` (kind applied, its recommendation) and go on. A round is not clean while the designer reports `DESIGN: NOT CLEAN` on the current head; re-run it after any later push that touches UI files.
3. **Review rounds:** run `factory-reviewer` agents in parallel for every reviewer lens in the plan (with each lens's planned model, falling back to the next healthy account per `factory quota route` if quota is hit) at the exact head SHA, and record verdicts with `factory review record <owner/repo>#<pr> <sha> --lens <lens> --model <model> --file <json>`. Fix actionable findings, push, and repeat on the new head SHA until a round finds nothing actionable. After the plan's max rounds with remaining blockers or unresolved disagreements, stop and escalate to the owner with `factory ask`. The plan is a floor: a reviewer still adds the security or money lens when the diff calls for it.
   **OpenCode Go lenses:** a lens whose planned model is `opencode-go/*` (a flat-rate plan) is not a subagent: run it with `python3 /usr/local/bin/factory-lens --agent <factory-reviewer|factory-simplifier> --lens <lens> --model <model> --repo <clone> --sha <head-sha> --task "<what to review and return>"`; it reviews a detached copy at that SHA and prints its findings. Exit code 3 means every OpenCode model failed: run that lens as a subagent instead (sonnet for simplify, opus for the others) and record the model that actually ran.
4. **Post the review status:** once a round is clean, post the commit status on the exact head SHA, recording the base branch the review ran against:
   ```sh
   gh api repos/<owner>/<repo>/statuses/<full-head-sha> \
     -f state=success \
     -f context=factory/review \
     -f description="base:<base-branch>; review loop clean after K round(s)"
   ```
   A new push changes the head SHA and invalidates the status, requiring a new review round. Retargeting the PR to a different base branch also invalidates the status and requires re-running the review against the new base.
5. **Never merge yourself:** once the status is posted, file one `factory ask --project <id> --kind action` for the owner to merge (or hand back for the owner/merge flow), and wait.
