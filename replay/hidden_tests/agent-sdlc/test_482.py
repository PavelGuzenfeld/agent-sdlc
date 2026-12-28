from sol_table import GB, derive_table

ISOLATED_MS = 250.0
SHARED_MS = 2000.0


def test_a_lone_node_above_the_knee_keeps_its_own_bandwidth(tmp_path):
    assert derive_table(tmp_path, {"a": 4 * GB})["a"] == (ISOLATED_MS, "units.a.sustained_bytes")


def test_a_serial_chain_above_the_knee_keeps_its_own_bandwidth(tmp_path):
    table = derive_table(tmp_path, {"a": 4 * GB, "b": 4 * GB}, [("a", "b")])
    assert [table[node][0] for node in "ab"] == [ISOLATED_MS] * 2


def test_parallel_producers_share_the_knee_while_their_consumer_does_not(tmp_path):
    table = derive_table(tmp_path, {"p": 4 * GB, "q": 4 * GB, "r": 4 * GB}, [("p", "r"), ("q", "r")])
    assert [table[node][0] for node in "pqr"] == [SHARED_MS, SHARED_MS, ISOLATED_MS]


def test_a_node_degraded_by_overlap_names_the_knee_as_its_winning_row(tmp_path):
    assert derive_table(tmp_path, {"p": 4 * GB, "q": 4 * GB})["p"][1] == "fabric.knee"
