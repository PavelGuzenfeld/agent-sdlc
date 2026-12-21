# Tickets

Intent-bearing prose lives in the repo's own tracker, never in the tree. A file
survives only if something other than a human reads it — CI config, lint config,
a gate config — or it is README, LICENSE, or CONTRIBUTING. Never write a design
doc, an RFC, or a decision log as a file in the repo; open a ticket and point to
it instead.

This binds this repo. An upstream tree keeps its own doc conventions.

## Model spec

model-vv.md Layer 0 no longer defaults to a file. Its `MS-n` lines live in one
pinned ticket, named by `model_spec = "issue:N"` in the repo's own gate config.
Where the tracker itself lives is that repo's business, never named in a rule
file.

## One ticket, one branch, one PR

An approved ticket is the plan, and satisfies diff-discipline's stop on its own
— no ticket, no change past the line-count limit; open one first. A ticket maps
to exactly one branch and one PR, and the PR body carries `Closes #N`. This
repo defaults to squash-only merges with delete-branch-on-merge.

The one carve-out: a batch of confirmed `size:tiny` follow-ups may share one
worker, one branch and one PR, with a `Closes #N` line per ticket.

When the ticket lives in an external tracker, the PR title leads with its key
(`KEY-123: …`) and the ticket gets the PR URL the moment the PR opens.
`Closes #N` fires only on the default branch: a merge into any other branch
is followed by closing its linked issues by hand and moving the ticket to its
merged state.

A decision record lists its step tickets as `- [ ] #N`; each step
links back to the record and names the step it depends on.

When the gate config sets `tracker = "jira"`, access goes through the
Atlassian MCP and every call passes `fields` or `responseFields`. The PR body
carries `Jira: [KEY-123](<url>)` in place of `Closes #N`. The label is
`model:<name>`, the same as GitHub. The queue is a JQL search
on the project, that label, `assignee = currentUser()` and a status category
that is not Done. Branches and worktrees are named `<KEY-123>-<slug>`. After
merge kata applies `jira_done_transition`; a missing transition is reported,
never guessed.

On Jira a follow-up is filed in the same project with type
`jira_followup_type`, labels `follow-up` plus one category, no `model:*` label,
and the assignee explicitly unassigned. A JQL title search runs before each
create, and creates go one per call.

In tracker text — ticket bodies, comments, PR bodies — and in skill reports
(the `/done` handoff, `/status`, `/activity`, `/debrief-agent`, the
`/grill plan` record), published artifacts and docs pages, every ticket key,
issue, PR, commit and branch is written as a link to it, a mentioned parent,
child or associated ticket included. A bare key or SHA counts as unwritten. A
technical term is linked on its first mention in a document; later mentions
stay plain. It is linked only when a stable defining source exists: a repo
rule or skill file, a spec, standard or ICD clause, or a tool's upstream doc.
General vocabulary stays plain.

Chat replies in the live session are not covered. On a public surface a
reference to a private target is omitted, neither linked nor written bare.
Commit messages keep `#N` and SHAs bare. A code block renders no links, so a
tree of references is a nested list. No other exception holds unless a rule
names it.

Every new ticket and PR carries a relations block naming parent, children,
blocked-by and blocks, each as a link. An absent relation is omitted, never
written as "none". Associated tickets are listed only when the text already
mentions them. A PR's relations block sits next to `Closes #N` and repeats its
ticket's parent and dependencies. Where the tracker has native relations they
are set as well: GitHub `addSubIssue` and `addBlockedBy`, Jira issue links.
On Jira, parent/child is set
through the issue's parent field and blocked-by through
the link type named "Blocks"; a missing link type is reported, never guessed.
A follow-up is not a child of its source ticket: it keeps the source link and
the source comment, never `addSubIssue`. The reverse side of a relation,
children and blocks, filed after a ticket is carried by the native relation;
earlier bodies are not edited, except the decision record's step list.

Every ticket and its PR name one responsible person as assignee. Triage
sets it alongside the `model:*` label — the label approves, the assignee
names who works it. An agent works only tickets assigned to the `gh` user
it runs as, `@me`, and its PR carries that same assignee.

A PR waits for CI in one foreground call — `gh pr checks <PR> --watch
--fail-fast` or `gh run watch <run> --exit-status` — with the Bash timeout at
its 600000 ms maximum and the output to a file, re-issued on timeout. The call
blocks until CI settles, so no turn is spent on a status check: every turn
re-reads the whole context. Unless the session is ending with the PR open: skip
the wait and record CI as unwatched in the handoff.
A CI run is never cancelled unless the user asks.
A job over ten minutes is watched in the background and the turn ends. A `/kata`
worker still exits only once CI is green on the pushed sha.

Send non-idempotent creates one per call, never in a parallel batch. After a
rejected or interrupted create, search the tracker for the summaries before
creating again: one of the batch may already have gone through.

## Follow-ups

A follow-up starts from `/done`, a kata worker, any agent mid-task, or the
maintainer — this section binds all of them, and nowhere else restates it.

Every follow-up carries `follow-up` and exactly one category: `correctness`,
`clarity`, `security`, `performance`, or `scope`. `scope` covers work deferred
with nothing broken — a deferred scope, an added `TODO`/`FIXME`, a waiver, a
parked idea. `bug` never goes on a follow-up; it stays the outside-reporter
form's label.

A follow-up links to its source ticket, and the source ticket gets a comment
listing its follow-ups. On Jira these links are issue links.

The filer proposes `size:tiny` when the ticket is tiny: its evidence names
one location, it leaves no design choice open, and it needs no new file,
dependency or config key. The maintainer confirms the proposal by adding its
model label. A follow-up is never born with a `model:<name>` label or an
assignee — triage sets both — and a label-creation step must never add the
label to an untriaged follow-up.

Labels are created if missing; if creation is refused, file without them
rather than drop the item.
