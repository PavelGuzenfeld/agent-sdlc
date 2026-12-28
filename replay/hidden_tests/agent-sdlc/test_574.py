import pytest

from mutation_gate.repo import CONFIG_NAME, Config, GateError

JIRA = 'tracker = "jira"\njira_project = "KEY"\n'


def _load(tmp_path, text: str) -> Config | str:
    (tmp_path / CONFIG_NAME).write_text(text)
    try:
        return Config.load(tmp_path)
    except (GateError, TypeError) as refusal:
        return f"refused: {refusal}"


def test_a_jira_tracker_with_a_jira_model_spec_loads(tmp_path):
    config = _load(tmp_path, JIRA + 'model_paths = ["filters/"]\nmodel_spec = "jira:KEY-12"\n')
    assert isinstance(config, Config), config
    assert (config.tracker, config.jira_project, config.model_spec) == ("jira", "KEY", "jira:KEY-12")


def test_the_followup_type_defaults_to_task(tmp_path):
    config = _load(tmp_path, JIRA)
    assert isinstance(config, Config), config
    assert config.jira_followup_type == "Task"


def test_the_done_transition_and_followup_type_are_read_from_the_file(tmp_path):
    config = _load(tmp_path, JIRA + 'jira_done_transition = "Closed"\njira_followup_type = "Bug"\n')
    assert isinstance(config, Config), config
    assert (config.jira_done_transition, config.jira_followup_type) == ("Closed", "Bug")


def test_an_explicit_github_tracker_loads(tmp_path):
    config = _load(tmp_path, 'tracker = "github"\nmodel_paths = ["filters/"]\nmodel_spec = "issue:24"\n')
    assert isinstance(config, Config), config
    assert config.tracker == "github"


@pytest.mark.parametrize("tracker", ["linear", ""])
def test_any_other_tracker_is_refused(tmp_path, tracker):
    assert isinstance(_load(tmp_path, f'tracker = "{tracker}"\n'), str)


def test_a_config_with_no_tracker_behaves_as_before(tmp_path):
    loaded = _load(tmp_path, 'model_paths = ["filters/"]\nmodel_spec = "issue:24"\n')
    assert isinstance(loaded, Config), loaded
    assert isinstance(_load(tmp_path, 'model_paths = ["filters/"]\nmodel_spec = "docs/spec.md"\n'), str)
