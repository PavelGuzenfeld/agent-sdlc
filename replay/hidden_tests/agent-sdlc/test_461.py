from mutant_run import REFUSED, score_mutant  # noqa: F401

RAISES_OUT_OF_MEMORY = 'raise RuntimeError("CUDA out of memory. Tried to allocate 2.00 MiB")\n'


def test_a_gpu_out_of_memory_raised_inside_a_test_refuses_the_run(score_mutant):  # noqa: F811
    assert score_mutant(f"def test_it():\n    {RAISES_OUT_OF_MEMORY}") == REFUSED


def test_a_gpu_out_of_memory_raised_at_import_refuses_the_run(score_mutant):  # noqa: F811
    assert score_mutant(RAISES_OUT_OF_MEMORY) == REFUSED


def test_a_run_ended_by_the_out_of_memory_killer_refuses_the_run(score_mutant):  # noqa: F811
    assert score_mutant("", command=": {tests}; exit 137") == REFUSED


def test_a_mutant_that_breaks_an_import_is_a_kill(score_mutant):  # noqa: F811
    assert score_mutant("import no_such_module\n") == "KILLED"


def test_a_mutant_that_fails_an_assertion_is_a_kill(score_mutant):  # noqa: F811
    assert score_mutant("def test_it():\n    assert 1 == 2\n") == "KILLED"
