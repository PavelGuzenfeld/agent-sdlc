"""Intent: #641 — /runby never loses an open point: it asks one at a time, keeps
the queue on disk, and carries answers out only after the last one."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _command(name: str) -> str:
    return " ".join((ROOT / "commands" / f"{name}.md").read_text().split())


def test_bare_runby_collects_from_the_session_and_the_lane_handoff():
    assert "`/runby` — everything open in this session and in this lane's block of `project_current_work.md`" in _command("runby")


def test_runby_with_an_argument_collects_what_is_open_there():
    assert "`/runby <issue, doc or topic>` — everything open there" in _command("runby")


def test_queue_file_is_rewritten_after_every_answer():
    assert "Keep it in `runby-queue.md` in the session scratchpad, rewritten after every answer" in _command("runby")


def test_existing_queue_file_is_resumed():
    assert "If the file already exists, resume it" in _command("runby")


def test_questions_are_plain_text_one_at_a_time():
    assert "Ask **one question at a time**, as plain text" in _command("runby")


def test_interruption_or_background_report_returns_to_the_queue():
    text = _command("runby")
    assert "then ask the next queued question in the same reply" in text
    assert "The same holds when a background task reports." in text


def test_answers_wait_for_an_empty_queue():
    assert "An answer is banked, not carried out, until the queue is empty" in _command("runby")


def test_decisions_are_printed_before_any_is_carried_out():
    text = _command("runby")
    assert text.index("Print the banked decisions as a numbered list") < text.index("Carry them out in order")


def test_points_raised_by_the_work_start_another_round():
    text = _command("runby")
    assert "A point the work raises joins the queue" in text
    assert "Done when the queue and the work are both empty" in text


def test_unnamed_outward_step_becomes_a_question():
    assert "a push, merge, delete or post it did not name is a new question" in _command("runby")


def test_goon_stops_at_the_questions_queued_when_it_was_typed():
    assert "for **every** question queued right now, not for later rounds" in _command("runby")


def test_stop_done_and_enough_pause_without_carrying_out():
    assert '"stop", "done", "enough" — pause: print what is banked and what is still open, and carry out nothing' in _command("runby")


def test_deferred_point_goes_to_parked_ideas():
    assert '"later" moves the point to `parked-ideas.md`' in _command("runby")


def test_done_hands_off_points_runby_never_reached():
    assert "Points still open in the scratchpad's `runby-queue.md` go in the block" in _command("done")


def test_done_does_not_skip_the_handoff_while_runby_has_unfinished_points():
    assert "`runby-queue.md` holds no open point and no decision still to carry out, and every commit" in _command("done")


def test_commands_doc_lists_runby():
    doc = (ROOT / "docs" / "commands.md").read_text()
    assert "| `/runby` |" in doc
    assert "### /runby" in doc
