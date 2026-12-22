---
name: handoff
description: Save the session state to .orchestration/HANDOFF.md and refresh progress.json so a fresh session can continue with /pickup. Use when the context window passes ~60 %, at a phase or task boundary, before a long break, or when the user says handoff / save session / new session.
---

Write the handoff so that a new session, with no memory of this one, can continue at once. Be terse: the file should
stay under ~80 lines. Facts only; no narration of how the session went.

1. Gather, cheaply (no full-file reads):
   - `git branch --show-current`, `git status --short`, `git log --oneline -5`;
   - the cards in `.orchestration/tasks/` touched this session and their state;
   - any background agent or agy job still running (name, what it is doing, its log path).
2. Update `.orchestration/progress.json`: each task's `status` / `progress` / `steps` / `note`, `current.phase`,
   `current.task`, and `updated` (today's date). Keep it valid JSON.
3. Overwrite `.orchestration/HANDOFF.md` with these sections:
   - **Date / branch / last commit**
   - **Goal now**: the phase and task in progress, in one or two lines.
   - **Done this session**: bullets, each with the evidence (gate result, test counts) or "not verified".
   - **In progress**: the exact file(s) and function(s), what is left, and any half-finished edit.
   - **Decisions made**: the decision and its one-line reason (only those not already in CLAUDE.md, PLAN.md or memory).
   - **Next steps**: a numbered list, the first item doable immediately.
   - **Open questions for the user**.
   - **Running jobs**: background agents or agy runs and where their output lands.
   - **Do not**: pitfalls found this session (for example, a command that fails on this laptop).
4. If a non-obvious lesson came out of the session, save it to memory (or the lab inbox, per the global rules); do not
   copy it into the handoff.
5. Tell the user, in at most three lines: the handoff is written, then the restart sequence: type `/clear`, then `/pickup`.
   (`/compact` is the lighter alternative when the work continues on the same task.)
