# Fresh install fixtures

Fake client data used by `scripts/fresh-install-test.sh` (through `scripts/fresh_install_driver.py`), written
into throwaway directories inside a clean container. Nothing here is real conversation data.

* `claude-transcript.jsonl`: a Claude Code transcript with two decisions, an open question, injected scaffolding,
  hidden reasoning, a tool result, a side chain row and one damaged line. Capture must keep only what a person
  said and the visible replies.
* `codex-rollout.jsonl` and `codex-session-index.jsonl`: a Codex rollout and its thread name index.

`@PROJECT_DIR@` is replaced with the fake project directory when the fixture is installed.
