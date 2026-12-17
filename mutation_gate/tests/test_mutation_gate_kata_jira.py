"""Intent: #577 (decisions 4, 5, 9, 10 of #573) — with `tracker = "jira"`,
kata reads a JQL queue, maps labels and branch names, and applies the done
transition after merge. Pinned as text because the command is prose."""

from pathlib import Path

import pytest

KATA = Path(__file__).parents[2] / "commands" / "kata.md"


def _kata() -> str:
    return " ".join(KATA.read_text().split())


@pytest.mark.parametrize(
    "statement",
    [
        'When `tracker = "jira"`',
        "JQL search",
        "`project = <jira_project>`",
        "`labels = \"model:<name>\"`",
        "`assignee = currentUser()`",
        "`statusCategory != Done`",
        "every call passes `fields`",
    ],
)
def test_jira_queue_is_a_jql_search_with_fields(statement):
    assert statement in _kata()


def test_jira_label_is_model_colon_name_with_no_mapping():
    assert "Label: `model:<name>`, the same as GitHub;" in _kata()


def test_jira_dispatch_never_adds_a_model_label():
    assert "kata never adds a `model:*` label at dispatch, and `sdlc-bootstrap` has no Jira labels to create" in _kata()


def test_jira_branch_and_worktree_are_named_key_then_slug():
    assert "Branch and worktree are named `<KEY-123>-<slug>`" in _kata()


def test_jira_pr_title_leads_with_key_and_body_links_the_ticket():
    text = _kata()
    assert "PR title `KEY-123: <title>`" in text
    assert "`Jira: [KEY-123](<url>)` in place of `Closes #N`" in text


def test_jira_merge_applies_the_done_transition():
    assert "after merge kata applies `jira_done_transition`" in _kata()


def test_jira_missing_transition_is_reported_never_guessed():
    assert "a missing transition is reported and the run stops, never guessed" in _kata()
