"""Intent: #578 (decisions 7, 8 and 13 of #573) — /done step 5 and 6 work on a
Jira tracker as well as GitHub, and every follow-up is linked both ways to its
source ticket."""

from pathlib import Path

DONE = " ".join((Path(__file__).parents[2] / "commands" / "done.md").read_text().split())


def test_handoff_skip_accepts_the_jira_link_line_in_place_of_closes():
    assert "`Closes #N` or the Jira link line `Jira: [KEY-123](<url>)`" in DONE


def test_jira_duplicate_check_is_a_jql_title_search():
    assert "On Jira the duplicate check is a JQL title search" in DONE


def test_jira_followups_use_the_configured_type_and_labels():
    assert "`jira_followup_type`, the labels `rules/tickets.md` requires" in DONE


def test_jira_followups_are_created_unassigned_one_per_call():
    assert "assignee explicitly unassigned, one create per call" in DONE


def test_followup_links_to_its_source_ticket_and_source_gets_a_comment():
    assert (
        "link each follow-up to its source ticket and comment on the source ticket"
        " listing its follow-ups" in DONE
    )
