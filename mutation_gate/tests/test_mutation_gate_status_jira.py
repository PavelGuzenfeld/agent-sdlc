"""Intent: #580 (decisions 1, 3 and 10 of #573) — /status reads the ticket behind each open PR from Jira when the tracker is Jira, every Jira call passes `fields` or `responseFields`, and the report names the Jira key."""

from pathlib import Path

STATUS = Path(__file__).parents[2] / "commands" / "status.md"


def _normalized() -> str:
    return " ".join(STATUS.read_text().split())


def test_status_reads_the_ticket_behind_each_pr_from_jira_when_tracker_is_jira():
    normalized = _normalized()
    assert 'When the gate config sets `tracker = "jira"`' in normalized
    assert "read the ticket behind each open PR from Jira through the Atlassian MCP" in normalized


def test_status_jira_reads_pass_fields_or_response_fields():
    assert "every Jira call passes `fields` or `responseFields`" in _normalized()


def test_status_reports_the_jira_key_for_each_pr():
    assert "report the Jira key" in _normalized()


def test_status_github_pr_read_is_unchanged():
    assert "(`gh pr list --assignee @me --state open`)" in _normalized()
