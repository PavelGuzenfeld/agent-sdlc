"""Intent: #579 (decision 13 of #573) — the /grill plan Output section says the
decision record lists its filed steps and each step names its dependency."""

from pathlib import Path

GRILL = Path(__file__).resolve().parents[2] / "commands" / "grill.md"


def _output_section() -> str:
    text = " ".join(GRILL.read_text().split())
    return text[text.index("## Output"):]


def test_decision_record_is_edited_to_list_filed_steps_as_checkboxes():
    assert "edit the decision record to list the steps as `- [ ] #N`" in _output_section()


def test_step_issue_names_the_step_it_depends_on():
    assert "naming the step it depends on" in _output_section()


def test_each_step_is_a_vertical_slice_never_a_layer():
    section = _output_section()
    assert (
        "Each step is a vertical slice: one thin path from a consumer's entry point "
        "to a visible outcome, named in its acceptance line. Never cut by layer."
    ) in section


def test_step_without_a_visible_outcome_merges_into_the_step_that_needs_it():
    assert (
        "A step with no visible outcome merges into the first step that needs it"
    ) in _output_section()


def test_refactor_or_migration_step_may_stand_alone():
    assert (
        "A pure refactor or migration is the exception: its acceptance line names "
        "the behaviour that must not change."
    ) in _output_section()


def test_first_step_touching_an_external_system_runs_against_the_real_one():
    """Intent: #636."""
    assert (
        "The first step that touches an external system has a run against the real one "
        "in its acceptance line, never saved for a last step; with no real one to run "
        "against, getting one is the first step."
    ) in _output_section()
