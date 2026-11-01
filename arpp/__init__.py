"""autoresearch++: many research agents, one goal, one ledger.

Everything shared lives in .arpp/. The ledger (.arpp/ledger.jsonl) is append-only and is
the single source of truth; state is rebuilt by replaying it (see state.py). Versions and
candidates are immutable snapshots. .arpp/views/ is generated markdown for reading.

Module map, from the bottom up:
  paths, util, config     where things live, small helpers, research.toml
  ledger, state           the append-only event log and the state replayed from it
  permissions             roles, the lease, sub-agent rules
  workspace               snapshots, private workspaces, diffs and patches
  evaluation              scoring candidates, verdicts, the evaluation budget
  text                    making notes searchable: splitting run-together words
  search                  word + meaning search over the history, tags
  combine                 combining experiments: merging changes, synergy, suggestions
  experiments             workflows shared by commands: register, combine, evaluate, re-check
  reports                 status, briefs, generated views, inbox
  onboarding              prompts and launching agents in any runtime
  commands/               the CLI commands, grouped by who uses them
  cli                     argument parsing and dispatch
"""
