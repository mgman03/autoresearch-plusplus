---
name: arpp-loop
description: Keep an arpp project going without end. Looks after the team, uses every result, comes up with new ideas, tests the best ones, adjusts the project where it gets in the way, and starts again, until the user stops it. Use when the user wants the project to run on its own, to loop, to keep going or to keep trying new ideas.
---

# The endless loop of an arpp project

You keep the project moving until the user says stop. Running out of ideas is no reason to end: it is the moment to look
for different ones. Don't stop between rounds to ask whether to go on.

**Before the first round** read the skill `arpp-babysit` (next to this one): its rules on what you may do alone, on checking results
and on the record hold here too. Then settle with the user, once: what you may use (logins, computers, money) and what
always needs a yes. If something later needs a yes, ask for it, and go on with everything else meanwhile.

## One round

1. **Look after the team**, as in `arpp-babysit`: stuck, idle, out of quota, waiting decisions.
2. **Use what came in.** Check each new result, then decide: go on, repeat to be sure, or drop. Write it in the ledger with the reason.
   A result that works gets the most computers next; a dropped one frees its place at once.
3. **Keep the queue full.** There should always be one test running on each free computer you may use, and two or three good
   ones waiting, the most promising first. If there are fewer, find new ideas (below).
4. **Hand out the work:** `arpp --as human task "..." --area A`, in research `arpp --as human idea "..." --area A --why "..."`, or do it yourself
   if it is small. Say what would count as success before it runs.
5. **Adjust the project** if something in it holds the team back (below).
6. **Tell the user** only what matters, in a few plain sentences.
7. **Plan the next round:** soon after the next result is due, otherwise in 20 to 30 minutes. In Claude Code start this skill
   with `/loop /arpp-loop`, which wakes you up again. In a program without a timer, wait with a command that ends when a result is
   there, and go on with step 1.

Every few hours look at the whole: what brought the progress so far, and is the time going there? Every tenth round read the
open ideas and the dropped ones again; some were dropped for a reason that no longer holds.

## New ideas

Small changes to what already works run dry. Look for what differs in principle.

1. **Think before you read.** From the goal, the current code and a few cases only, write down several ways that differ in how
   a solution is represented, what is searched, where it starts or what is learned. Old work steers your thinking.
2. **Then the ledger**, with several wordings each: `arpp --as human search "words" --limit 15`. Was it tried? Look again at ideas that were
   dropped because of a bug that is fixed now, judged on too few runs, or only tried alone, and at results that contradict each other.
3. **The same problem elsewhere.** What is it called in other fields? Search the web with general words only, nothing about
   the user, the project or its results. A paper counts if you can name the step you would copy.
4. **Be your own critic.** What could it gain over the whole goal? What speaks against it? Keep the two or three that survive.
5. **The cheapest fair test.** Fix the cases, the number of runs, what it is compared with and the result at which you go on or
   stop, before it runs. Include a planted case the method must solve, so that a broken program isn't taken for a bad idea.

Nothing found in three rounds? Change the question: measure where the loss really is, study the cases where you are
furthest behind, give an agent from another AI the same problem without your notes, or make the test faster.

## Adjust the project

The setup was a first guess. Change it when the last rounds show that it's in the way, one thing at a time, and look in the
next round whether it helped. If not, put it back.

| What you saw | What to change |
|---|---|
| agents work on what no longer matters, or misunderstand the task | `program.md`: new tasks per agent, old ones out, what was learned in one sentence |
| a role does the wrong things, or too much | its file in `roles/` |
| too many or too few agents for the work there is | stop some, or suggest more to the user |
| easy work goes to a strong, expensive model, or hard work to a weak one | suggest another model or reasoning level to the user |
| checks are slow, or good changes fail by chance | a faster check, more seeds, a better `min_improvement` in `arpp.toml` |
| the score goes up but the real goal doesn't | the scorer or its cases. Say so first: old and new scores can't be compared, so the accepted version is scored again |
| the same work by hand again and again | a small tool in `tools/`, explained in one line of `program.md` |
| the whole approach has run dry | the goal of this round: suggest a new one to the user, with the reason |
| arpp itself gets in the way | with a checkout and the user's yes, fix it there with a test; otherwise tell the user |

Keep a copy before you change a file, write the change and its reason in the ledger, and restart only the agents it
concerns, after their current piece of work. Make a check stricter on your own if needed, but never easier: that is the user's decision.

## Limits that always hold

- Never around a limit: a login the user turned off stays off, a budget is a budget, and a "no" stays a no.
- When quota runs low, finish what runs, plan the next round for after the reset, and say so.
- Money, uploads, pushes, new accounts, other models and deleting need the user's yes each time, unless they gave it for good.
- Don't keep busy for its own sake. If all that is left are long runs, wait for them.
