import pytest
from mutant_run import REFUSED, score_mutant  # noqa: F401

ECHOED_IN_SOURCE = 'def fits(message):\n    return False\n\ndef test_it():\n    assert fits("CUDA out of memory")\n'
ECHOED_AS_ARGUMENT = (
    'def check(message):\n    assert message == "x"\n\ndef test_it():\n    check("Cannot connect to the Docker daemon")\n'
)
RAISED = 'def test_it():\n    raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 MiB")\n'


@pytest.mark.parametrize("style", ["auto", "short"])
@pytest.mark.parametrize("source", [ECHOED_IN_SOURCE, ECHOED_AS_ARGUMENT], ids=["source", "argument"])
def test_a_marker_pytest_only_echoed_from_test_code_is_a_kill(score_mutant, source, style):  # noqa: F811
    assert score_mutant(source, f"--tb={style}") == "KILLED"


@pytest.mark.parametrize("style", ["auto", "short"])
def test_a_marker_the_failure_itself_raised_refuses_the_run(score_mutant, style):  # noqa: F811
    assert score_mutant(RAISED, f"--tb={style}") == REFUSED
