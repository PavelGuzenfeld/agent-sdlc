from gate_repo import commit_files, run_gate, stage_files

ADD = "int add(int a, int b) { return a + b; }\n"


def test_the_next_language_loads_build_output_of_the_restored_source(tmp_path):
    root = tmp_path / "work"
    commit_files(root, {
        ".mutation-gate.toml": (
            "[languages.cpp]\n"
            'test_paths = []\ntest_globs = ["tests/test_add.py"]\n'
            "test_command = \"cp src/add.cpp lib.out && grep -q 'a + b' lib.out\"\n"
            "[languages.python]\n"
            'test_paths = ["tests"]\n'
            "test_command = \"grep -q 'a + b' lib.out && grep -q 'return 3$' src/ext.py\"\n"
            'coverage_command = "exit 1"\n'
        ),
        ".gitignore": "lib.out\n",
        "src/__init__.py": "",
        "tests/test_add.py": "def test_add():\n    assert 'add'\n",
        "tests/test_ext.py": "from src.ext import three\n\n\ndef test_three():\n    assert three() == 3\n",
    })
    stage_files(root, {"src/add.cpp": ADD, "src/ext.py": "def three():\n    return 3\n"})
    run = run_gate(root, "--staged", "--no-adversary")
    assert run.returncode == 0, run.stderr
    assert (root / "lib.out").read_text() == ADD
