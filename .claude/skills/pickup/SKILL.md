---
name: pickup
description: Start a fresh session from the last handoff: read .orchestration/HANDOFF.md and progress.json, check the repo matches, and continue with the next step. Use at the start of a new session, after /clear, or when the user says pickup / continue where we were.
---

1. Read `.orchestration/HANDOFF.md` and `.orchestration/progress.json`. Do not read PLAN.md or source files yet.
   If HANDOFF.md is missing, say so and fall back to progress.json and `git log --oneline -5`.
2. Check that the repo still matches: `git branch --show-current`, `git status --short`, `git log --oneline -3`.
   Report any difference from the handoff (another branch, new commits, files changed since) in one line each.
3. Check the jobs the handoff lists as running: is their log or report there now?
4. Reply in at most 10 lines: where we are (phase, task, %), what changed since the handoff, the next step. Then do the
   first next step, unless it needs the user's decision or the handoff lists open questions: then ask them first.
5. Read source files only as the next step needs them (targeted reads, per the global token rules).
