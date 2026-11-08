"""arpp: a team of agents, one goal, one ledger.

Everything shared lives in .arpp/. The ledger (.arpp/ledger.jsonl) is append-only and is
the single source of truth; state is rebuilt by replaying it (see core/state.py). Versions
and candidates are immutable snapshots, also kept as git commits in .arpp/history.git.
.arpp/views/ is generated markdown for reading.

Packages:
  core/       what any team of agents needs, whatever the work is
    paths, util, config     where things live, small helpers, arpp.toml
    ledger, server          the append-only event log, through the file or `arpp serve`
    state                   the state replayed from the ledger
    permissions             identities, roles, the lease, sub-agent rules
    workspace, history      snapshots, private workspaces, three-way merges, git history
    text, search            making notes searchable; word + meaning search
    work                    registering plans (claims), snapshotting candidates, the budget
    reports                 status, area and work pages, generated views, notices
    onboarding              prompts and launching agents in any runtime
    profile                 the interface a workflow implements
    commands/               setup, coordination, the lead, reading, hooks
  research/   the research profile: experiments scored on fixtures, holdout, combinations
  tasks/      the tasks profile: a backlog, a check command, review and accept
  cli         argument parsing and dispatch
"""
