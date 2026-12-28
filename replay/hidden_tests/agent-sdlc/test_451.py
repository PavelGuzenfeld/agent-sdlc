import pytest
from mutant_run import score_mutant  # noqa: F401

PASSING = "def test_it():\n    assert True\n"
FAILING = "def test_it():\n    assert 1 == 2\n"


@pytest.mark.parametrize("options", ["--no-such-option", "-k matches_no_test"])
def test_a_run_where_no_test_failed_is_not_a_kill(score_mutant, options):  # noqa: F811
    assert score_mutant(FAILING, options) != "KILLED"


def test_a_run_where_a_test_failed_is_a_kill(score_mutant):  # noqa: F811
    assert score_mutant(FAILING) == "KILLED"


def test_a_run_that_passes_is_a_survivor(score_mutant):  # noqa: F811
    assert score_mutant(PASSING) == "SURVIVED"
