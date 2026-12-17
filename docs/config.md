# Config

Every key `.mutation-gate.toml` accepts. An unknown top-level, `languages.*`
or `[[golden]]` key is a `GateError` at load time.

## A starting file

An empty `.mutation-gate.toml` works: every key below has a default. A typical
Python repo with tests in Docker:

```toml
test_paths = ["tests"]
test_command = 'docker run --rm -u "$(id -u):$(id -g)" -v "$PWD":/repo -w /repo my-image python -m pytest -q {tests}'
exclude_paths = ["vendor/"]

[[doc_allow]]
glob = "docs/**/*"
reason = "mkdocs site content"
```

A repo with model code:

```toml
model_paths = ["filters/"]
model_spec = "issue:19"
model_test_paths = ["tests/filters/"]
```

A repo gating two languages:

```toml
[languages.python]
test_paths = ["tests"]
test_command = "python -m pytest -q {tests}"

[languages.typescript]
test_paths = ["web/tests"]
test_command = "npm --prefix web run test"
```

- Each table overrides `test_paths`, `test_globs`, `test_command`,
  `coverage_command` and `coverage_data_file` for that language.
- `.tsx` files are their own language, `tsx`, and need their own table.
- `[languages.cpp]` `test_globs` match tests in any language, such as GDScript
  tests of a GDExtension. Every match covers each C++ file, and the adversary
  reviews it.

## Keys

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | Opts this repo out of the gate entirely when `false`. |
| `language` | `"python"` | Language the flat fields below describe. |
| `test_paths` | `["tests"]` | Repo-root-relative directories; everything under them counts as a test. |
| `test_globs` | `[]` | `Path.glob` patterns for tests that sit beside their sources, not under `test_paths`. |
| `test_command` | `"pytest -q {tests}"` | Shell command that runs the tests; `{tests}` is the full candidate set for the baseline run, or the covering test ids per mutant, falling back to the full set. |
| `coverage_command` | `"pytest -q --cov={file} --cov-context=test --cov-report= {tests}"` | Shell command that runs the candidate tests under coverage; `{file}` is the mutated file's containing directory, not the file itself. |
| `coverage_data_file` | `".coverage"` | Where the coverage command writes its data; read per line to map which tests cover the mutated file. |
| `languages` | `{}` | `[languages.<name>]` tables, each a `test_paths`/`test_globs`/`test_command`/`coverage_command`/`coverage_data_file` override, for a repo gating more than one language. |
| `exclude_paths` | `[]` | Path prefixes the gate never touches; announced on every skip. |
| `model_paths` | `[]` | Path prefixes in scope for model V&V, declared, never inferred; `rules sync` also builds `model-vv.md`'s `paths:` frontmatter from this. |
| `model_spec` | `"docs/model-spec.md"` | Where the model spec's `MS-n` lines live: `issue:N` under `tracker = "github"`, `jira:KEY-N` under `tracker = "jira"`. Required once `model_paths` is set; a file path, including this default, is refused there. |
| `tracker` | `"github"` | `"github"` or `"jira"`; any other value is refused. |
| `jira_project` | `""` | Jira project key. Required when `tracker = "jira"`; ignored under `"github"`. |
| `jira_done_transition` | `"Done"` | Transition that closes a Jira issue. Must be non-empty under `tracker = "jira"`; ignored under `"github"`. |
| `jira_followup_type` | `"Task"` | Issue type for a Jira follow-up. Must be non-empty under `tracker = "jira"`; ignored under `"github"`. |
| `jira_spec_command` | `""` | Command template for fetching a `jira:KEY-N` model spec: `{key}` is replaced by the issue key, the command runs without a shell and prints the issue body on stdout. Required when `model_spec` is a `jira:` key; the gate reads no Jira credentials. The body is cached, and the cache is used when the command fails. |
| `model_test_paths` | `[]` | Test paths that must cite an `MS-n` spec line. |
| `model_exclude` | `[]` | `[[model_exclude]]` entries, each a `path` and a `reason`: a keyword-probe hit (two distinct keywords, or wrap with pi) outside `model_paths` that isn't model code. |
| `golden` | `[]` | `[[golden]]` entries, each a `source` and an `artifact`: a generated F/Q artefact and the SymPy source its hash is checked against. |
| `pass_pattern` | `""` | Regex the test output must contain to count as green; empty trusts the exit code. |
| `force_gate` | `false` | Gates a fork or an out-of-namespace checkout anyway. |
| `baseline_timeout` | `900.0` | Seconds allowed for the unmutated baseline run, and for the coverage run that maps tests to lines. |
| `mutant_timeout` | none (derived from the baseline) | Seconds allowed per mutant, when the derived cap is wrong. |
| `timeout` | `[]` | `[[timeout]]` entries, each a `path` prefix with a `mutant_timeout` and/or a `baseline_timeout` in seconds: the per-mutant cap and the baseline cap for files under that path, where their tests run much slower than the rest. For each key the longest matching `path` that sets it wins; a file under none falls back to the global `mutant_timeout` or `baseline_timeout`. |
| `closure_depth` | `1` | Import hops from a test to the mutated file that still count as covering it. |
| `import_roots` | `[]` | Extra repo-root-relative import roots for a src layout with no `sys.path.insert` in the test files. |
| `no_comments` | `false` | Blocks on a comment line the diff added. |
| `vocabulary` | `""` | Path to the repo's own vocabulary file, layered over the packaged core dictionary; empty turns the gate's vocabulary checks off, and `vocabulary lookup` uses the core dictionary alone. |
| `vocabulary_molds` | `{}` | Per-kind naming molds `vocabulary lookup --kind` checks names against; narrows the built-in set, never widens. |
| `vocabulary_synonyms` | `"report"` | `"report"` prints a WordNet-synonym collision on a dictionary addition as a report line; `"block"` fails it. |
| `own_namespaces` | `[]` | Origin substrings this checkout is allowed to gate under; outside all of them reads as a fork. The `MUTATION_GATE_OWN_NAMESPACES` env var overrides this when set. |
| `doc_allow` | `[]` | `[[doc_allow]]` entries, each a `glob` and a `reason`: a new `.md` file the built-in allowlist doesn't cover. |
| `banned_names_file` | `""` | Path to a file of `X → Y` lines `no-leaks` must reject from the staged diff and commit message. |
| `test_image` | `""` | Docker image the host-exec PreToolUse hook runs host `python3`, `pytest`, `make`, `cmake`, `colcon` and `pip install` in; empty denies those commands. Applies only in a repo with `.mutation-gate.toml`, never inside a container. |
| `is_test_image_used` | `true` | `false` turns that rewrite and the empty-image deny off, so those commands run on the host. The deny on `docker run` without `--user` stays. |

Source: [`mutation_gate/repo.py`](https://github.com/PavelGuzenfeld/agent-sdlc/blob/main/mutation_gate/repo.py).
