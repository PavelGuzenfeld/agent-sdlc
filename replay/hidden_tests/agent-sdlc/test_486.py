from sol_table import GB, derive_table

HALF_THE_KNEE_MS = 2000.0
QUARTER_OF_THE_KNEE_MS = 4000.0


def test_a_node_beside_a_two_link_chain_is_charged_one_link(tmp_path):
    table = derive_table(tmp_path, {node: 0.6 * GB for node in "abc"}, [("b", "c")])
    assert [table[node][0] for node in "abc"] == [HALF_THE_KNEE_MS] * 3


def test_an_uneven_load_beside_a_chain_scales_the_node_by_one_link(tmp_path):
    table = derive_table(tmp_path, {"a": GB, "b": 0.5 * GB, "c": 0.5 * GB}, [("b", "c")])
    assert table["a"][0] == 1500.0


def test_a_node_beside_a_three_link_chain_is_charged_one_link(tmp_path):
    table = derive_table(tmp_path, {node: 0.6 * GB for node in "abcd"}, [("b", "c"), ("c", "d")])
    assert table["a"][0] == HALF_THE_KNEE_MS


def test_a_node_beside_two_separate_chains_is_charged_a_link_of_each(tmp_path):
    rates = {"a": 0.25 * GB, "b": 0.5 * GB, "c": 0.25 * GB, "d": 0.25 * GB, "e": 0.5 * GB}
    table = derive_table(tmp_path, rates, [("b", "c"), ("d", "e")])
    assert table["a"][0] == 5000.0


def test_four_mutually_parallel_nodes_still_share_the_knee_equally(tmp_path):
    table = derive_table(tmp_path, {node: 0.5 * GB for node in "abcd"})
    assert [table[node][0] for node in "abcd"] == [QUARTER_OF_THE_KNEE_MS] * 4
