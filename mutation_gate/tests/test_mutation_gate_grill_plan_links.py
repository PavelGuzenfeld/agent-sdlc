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
