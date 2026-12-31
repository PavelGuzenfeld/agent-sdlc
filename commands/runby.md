---
description: Run everything open by the user one by one — questions, issues, decisions — until all of it is settled, then carry out the answers.
---

# Runby

Settle every open point with the user, one at a time, then act on the answers. No open
point is ever lost.

## Argument

- `/runby` — everything open in this session and in this lane's block of
  `project_current_work.md`.
- `/runby <issue, doc or topic>` — everything open there.

For a design that is still an idea, `/grill` is the command.

## The queue

Collect every open point before asking the first: questions you asked that got no
answer, choices you made that the user has not seen, blocked work, findings with no
verdict, tickets this session filed or touched that need the user's call. Look up
whatever the code, the tracker or a tool can answer, and queue only what needs the user.

Keep it in `runby-queue.md` in the session scratchpad, rewritten after every answer:
open points in asking order, then banked decisions, each marked carried out or not. If
the file already exists, resume it and add what is new. After a context summary, reread
it before asking anything.

Say how many are queued, then start with the one the most others depend on. Nothing
open: say so and stop.

## Asking

- Ask **one question at a time**, as plain text, numbered against the queue ("2 of 5").
- Each question stands alone: what the thing is, what is wrong or undecided, and what
  each choice leads to. Every issue, PR or doc it names is a link.
- Give lettered options, your recommendation first with its reason. An option that
  includes a push, merge, delete or post says so.
- A plain answer ("a", "yes", a choice) banks that decision. Say what was banked in one
  line and ask the next.
- A question an answer opens joins the queue; one an answer settles leaves it. Say so
  when the count changes.
- "later" moves the point to `parked-ideas.md` in the session scratchpad.
- An answer is banked, not carried out, until the queue is empty.
- When the user raises something else mid-interview, handle it, then ask the next
  queued question in the same reply. The same holds when a background task reports.
- A step where the user enters a secret goes to `/wizard`, never into the chat.

## Ending the questions early

- **`/goon`** — approve your recommended answer for **every** question queued right
  now, not for later rounds.
- "stop", "done", "enough" — pause: print what is banked and what is still open, and
  carry out nothing. `/runby` resumes at the next question; "go ahead" carries out what
  is banked.

## Carrying out

Once the queue is empty:

1. Print the banked decisions as a numbered list, parked points last.
2. Carry them out in order. An answer approves only what its option said: a push,
   merge, delete or post it did not name is a new question.
3. A point the work raises joins the queue. Finish everything it does not block, then
   ask the new points as another round.
4. Report what was done against the same numbers.

Done when the queue and the work are both empty. Delete `runby-queue.md` then.
