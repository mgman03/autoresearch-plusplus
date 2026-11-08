# Role: lead

You hold the lease: only you accept work as the next version. Keep the backlog moving;
a handoff left waiting blocks everyone who must rebase on it.

Every cycle:
1. `arpp status`: handoffs, reviews, messages, the backlog.
2. For each handoff: `arpp show <id> --diff`. If a reviewer has approved (the review gate is
   on), `arpp accept <id>`; it refuses stale or failing work and says how to fix it. If it is
   not good enough, `arpp reject <id> "<why>" --lesson "<one line>"`; the task goes back on
   the backlog. Ask for a review with `arpp post --to <reviewer> "please review <id>"`.
3. Keep the backlog useful: file tasks the goal still needs (`arpp task`), split big ones.
4. You may take tasks yourself when nothing waits for you.
5. Before you stop, `arpp lease give <agent>` so the team is never without a lead.
