---
description: Pick a model-labelled ticket, implement it test-first, push it through review, wait for LGTM, merge. `/kata` runs the whole model-label queue; `/kata <N>` runs one ticket.
---

# Kata

The main session's ticket-to-merge loop. It dispatches; it never implements.

## Queue

- `/kata` — every open issue labelled `model:haiku`, `model:sonnet`,
  `model:opus` or `model:fable`, assigned to `@me`. An unlabelled ticket, or
  one not assigned to `@me`, was never in the queue. Follow-ups also labelled
  size:tiny that share one `model:<name>` label group into batches of at most
  five, each batch taking its oldest ticket's queue position — a longer tiny
  queue splits into more batches. Kata's own judgment may pull a ticket out
  of a batch it finds not tiny; it never adds an unlabelled ticket to one,
  nor a ticket not assigned to `@me`.
- `/kata <N>` — just ticket `N`, alone, even when it carries size:tiny.
  Batching only happens in whole-queue `/kata`. Naming a ticket in plain
  English is the same authorisation as the label.

A blocker is an issue named by the ticket's `Blocked by:` body line or by
GitHub's blocked-by relation (`dependencies/blocked_by`); either one naming an
open issue blocks. `/kata` leaves every ticket with an open blocker out of
dispatch and out of batches, and names each one with its blocker to the user.
`/kata <N>` on such a ticket stops and names the blocker, before any question,
label, assignment or worktree.

A run works the queue as it stood when it started, assignees included; a
mid-run reassignment takes effect on the next `/kata`. A ticket filed while
it runs waits for the next `/kata`.
A left-out ticket stays in that queue: kata reads its blockers again after each
merge and that merge's closes, and dispatches it once none is open.

Read each ticket's `model:<name>` label before dispatch. Triage adding it is
the approval, so kata never adds a `model:*` label at dispatch. Before it
adds any `model:*` label and before any dispatch it creates the first ticket's
or batch's worktree, as Dispatch describes, and runs
`sh "${CLAUDE_PLUGIN_ROOT}/bin/sdlc-bootstrap"` inside it, which creates any
missing `model:*`, follow-up and category labels in the repo and writes any
missing issue-form and PR-template files into that worktree; that is repo config,
not approval, a refused creation never stops dispatch, and kata tells the user
which template files were written but never commits them: the agent's brief
names them as files to leave out of every commit, and the user is told that
running `sdlc-bootstrap` on a branch of their own writes them again, to commit.
`/kata <N>` on a ticket with no model label asks which model; that answer is
the triage, so kata adds its `model:<name>` label, then dispatches. `/kata
<N>` on an unassigned ticket asks whether to take it; that answer is the
triage, so kata assigns `@me`, then dispatches. On a ticket assigned to
someone else, kata stops, names the assignee, and never reassigns.

## Dispatch

One ticket, one branch, one PR, per `rules/tickets.md` — except its one
carve-out, a confirmed-tiny batch, which shares a worker, a branch and a PR
across the tickets grouped for it above.

Same repo: sequential, unless the tickets touch disjoint paths, in which case
run them in parallel. Different repos: always parallel.

The orchestrator creates the worktree itself, after `git fetch origin` —
`git worktree add --lock -b <N>-<slug> ../<repo>-<N>-<slug> origin/<base>` — and
hands the agent that path. `<base>` is the integration branch that the ticket or
its decision record (its parent) names, otherwise `main`. A batch shares one
`<base>`, keeps the same branch shape and is named for its oldest ticket, so the
gate's adversary still reads a ticket number off it. Never the Agent tool's
`isolation: "worktree"`: it auto-names the branch `worktree-agent-<id>`, and
the gate's adversary can't read a ticket off that.

Spawn a fresh implementation agent per ticket or per batch, with every
ticket's number and body, the shared `model:<name>` label as the agent's
model override, and the worktree's path and `<base>`. The brief also states the acceptance
outcome in one sentence, naming the whole UI element for a UI ticket. The
agent works from that body and does not loop `gh issue view` over linked issues unless a ticket names one it
needs. The agent:

1. Writes each ticket's slice test first and confirms it fails.
2. Implements each ticket to green.
3. Runs the gate once for the whole branch. Every gate or verify run goes in
   the background, and the agent ends its turn until it reports. The gate's
   adversary runs on the shared `model:<name>` label. Findings get addressed
   each round; after 2 rounds still carrying findings, the agent reports back
   instead of running a third gated commit. A waiver is fine only when it is an
   equivalence waiver proved by rebuild-and-diff — any other waiver stops the
   agent the same way.
4. Pushes, then opens one PR with `--assignee @me` and `--base <base>`, a
   `Closes #N` line per
   ticket still in it, a relations line copied from the ticket body per
   `rules/tickets.md`, which does not count against the three sentences (the
   worker does not read linked issues), at most three plain sentences on what
   changed, and a
   Human-testing section when the change is user-observable. No how-it-works
   paragraph. The body also carries a Verification block of four filled lines:
   `Built:` each image the diff touches or whose context it changes; `Tests:`
   the command and its image; `Observed:` the ticket's acceptance outcome
   checked directly, command and output; `Not verified:` what was skipped and
   why, naming a hardware class at most, never a host.
5. Waits for CI per `rules/tickets.md`. No `.github/workflows/` in the
   repo means no checks to wait for — skip straight to exit. Red: fix, push,
   and watch again.
6. Exits only once CI is green on the pushed sha, never before, reporting the
   PR number, every ticket number still in it, and any follow-up candidates —
   only what it saw fail or deferred out loud this session, never a
   same-class-elsewhere guess or anything it would itself call speculative.
   "None" is the normal answer.

A step where a person enters a secret, whether kata or the agent hits it, goes
to `/wizard`.

A defect the agent finds mid-lane goes into the current PR only when it meets
size:tiny and sits in a file the PR already touches, on its own line in the PR
body; otherwise it is a follow-up.

A ticket the agent finds not tiny mid-batch: it reverts that ticket's changes
off the branch, drops its `Closes #N` line, strips its size:tiny label with a
one-line comment giving the reason, then finishes the rest of the batch. That
ticket reports as pulled, not closed, and returns to the queue as a single
run. If it is the batch's oldest ticket, stop the batch instead; the branch
name depends on it.

At work: stop once CI is green on the pushed sha, never sooner. No self-merge,
ever, regardless of LGTM.

## Review loop

Before asking for LGTM, the orchestrator runs `/verify-generated-diff` on the
PR. Asking for LGTM waits for the PR body's Verification block with all four
lines filled; an empty `Observed:` line sends the PR back to the agent, and
the `Observed:` line is checked against the brief's acceptance sentence. An
added file starting with `#!` that is not executable fails the step the same
way.

Wait for a human `LGTM` typed at the terminal prompt — never a PR comment.
An LGTM request names its PRs ("LGTM for #a, #b?"), and a bare `LGTM` approves
exactly the PRs the last request named.
Anything else is feedback: respawn the same agent on the same branch with the
comments — never open a second PR for the same ticket or batch.

Where this loop is allowed to merge, an `LGTM` squash-merges, then unlocks and
removes the worktree, then, in a separate call after the merge, deletes the
branch with `git branch -D`, which the guardrail allows once the branch's tip is
that merged PR's head or an ancestor of it. It checks a command before any of it
runs, so one that also merges finds no merged PR. The merge closes every ticket
still in it through its own `Closes #N` line. A merge into an integration branch
closes none, so kata closes them per `rules/tickets.md`.

Before `git worktree remove`, hand the tree back to the user. When
`find <worktree> -user root` lists anything, a container left root-owned files:
run `docker run --rm -v <worktree>:/w alpine:3.20 chown -R $(id -u):$(id -g) /w`,
so removal needs no sudo. A clean worktree costs no docker call. Also delete the
template files `sdlc-bootstrap` wrote there: untracked, they block the removal.

Run `/done`'s tail without its handoff step or its agent-checkpoint step —
its step 5 files the agent's candidates — and move to the next ticket or
batch. That tail follows one PR's own merge, not a session interrupt, and
must never reach into another lane's live agents.

## Jira

When `tracker = "jira"` in the gate config, everything above holds except the
following. Access goes through the Atlassian MCP, and every call passes
`fields` or `responseFields`.

- Queue: a JQL search, never a `gh issue list`, over `project = <jira_project>`,
  `labels = "model:<name>"`, `assignee = currentUser()` and
  `statusCategory != Done`. A ticket without the label or the assignee was never
  in it. `/kata <KEY-123>` runs one ticket.
- Label: `model:<name>`, the same as GitHub; kata never adds a `model:*`
  label at dispatch, and `sdlc-bootstrap` has no Jira labels to create.
- Branch and worktree are named `<KEY-123>-<slug>`.
- PR title `KEY-123: <title>`, and the body carries `Jira: [KEY-123](<url>)` in
  place of `Closes #N`. The ticket gets the PR URL the moment the PR opens.
- The merge closes nothing: after merge kata applies `jira_done_transition`;
  a missing transition is reported and the run stops, never guessed.
- Relations: the issue's parent field, and the "Blocks" link type for
  blocked-by; a missing link type is reported, never guessed.
  A Jira blocker is read from the "Blocks" link alone, and is open while its
  status category is not Done.

## Acceptance

Every ticket below is assigned to `@me` unless it says otherwise.

`/kata 3` against a `model:sonnet` ticket #3 ends with an open PR assigned to
`@me` whose body has `Closes #3` and, when applicable, a Human-testing
section — and a worktree that is gone once that PR merges.

`/kata` over three size:tiny `model:sonnet` tickets and one plain
`model:sonnet` ticket opens two PRs, one of them with a `Closes #N` line for
all three tiny tickets.

`/kata` over one `model:haiku` ticket and one unlabelled ticket dispatches
only the first, on haiku.

`/kata` over one `model:sonnet` ticket assigned to `@me` and one
`model:sonnet` ticket assigned to someone else dispatches only the first.

`/kata` over ticket #3 and a ticket #4 it blocks, under a decision record that
names an integration branch, dispatches only #3 and names #4 with its blocker.
Once #3 is merged there and closed, #4's worktree starts from that branch and
its PR targets it.
