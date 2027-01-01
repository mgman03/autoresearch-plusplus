"""Working together, whatever the profile: post, idea, handoff, review and reject."""
import os

from .. import profile
from ..ledger import append, locked, require_init
from ..permissions import caps_of, owns, require, require_agent
from ..search import closest_experiments, norm_area, similar_areas
from ..state import CLOSED, family, known_areas, lease_holder, open_ideas, outcome, replay
from ..util import Fail
from ..work import tidy_fields


def cmd_idea(args, cfg):
    """Write an idea down for later, by you or anyone else, or drop one of yours."""
    agent = require_agent(args)
    require_init()
    if args.drop:
        with locked():
            s = replay()
            i = s["ideas"].get(str(args.drop))
            if not i or i["status"] != "open":
                raise Fail(f"no open idea #{args.drop}")
            if i["agent"] not in family(s, agent) and lease_holder(s, cfg) != agent:
                raise Fail(f"idea #{args.drop} is {i['agent']}'s")
            append("idea_drop", agent, n=args.drop)
        print(f"dropped idea #{args.drop}")
        return
    if not args.text:
        raise Fail('usage: arpp idea "<one line>" [--area <area>] [--why "<evidence>"]   (or --drop <n>)')
    text, raw = tidy_fields(cfg, {"text": args.text, "why": args.why or ""})
    if args.area:
        area = norm_area(args.area)
    else:                              # the area the author works in, else "general"
        s = replay()
        mine = [e for e in s["experiments"].values() if e["agent"] == agent and e["status"] not in CLOSED]
        area = mine[-1]["area"] if mine else "general"
    with locked():
        s = replay()
        me = s["agents"].get(agent)
        if not me or me["retired"]:
            raise Fail(f"{agent} is not an active agent")
        mine = sorted(n for n, i in open_ideas(s, cfg).items() if i["agent"] == agent)
        cap = cfg["roles"][me["role"]].get("max_open_ideas") or cfg["workflow"]["max_open_ideas"]
        if len(mine) >= cap:
            raise Fail(f"you already have {cap} open ideas (#{', #'.join(mine)}). Keep the best: drop one with "
                       "`arpp idea --drop <n>`, or take one up with " + profile.take_hint(cfg))
        n = len(s["ideas"]) + 1
        append("idea", agent, n=n, area=area, **text, **({"raw": raw} if raw else {}))
    print(f"idea #{n} recorded in '{area}'; anyone can take it up with {profile.take_hint(cfg, n)}")
    if area not in known_areas(s) and similar_areas(s, area):
        print(f"⚠ new area '{area}' looks like existing {', '.join(similar_areas(s, area))}")
    for h in closest_experiments(cfg, s, f"{area}. {text['text']}. {text['why']}", kinds=("exp", "idea"))[:2]:
        d = h["doc"]
        if h["very_similar"] and d["exp"]:
            print(f"⚠ looks like {d['id']} ({outcome(d['exp'])}); check `arpp show {d['id']}`")
        elif h["very_similar"]:
            print(f"⚠ looks like {d['id']} (open idea by {d['agent']})")


def cmd_handoff(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require(s, cfg, agent, "handoff")
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if not owns(s, agent, e):
            raise Fail(f"{args.exp} is not yours or your sub-agent's")
        if not e["evals"]:
            raise Fail("evaluate before handing off")
        parent = s["agents"][agent]["parent"]
        to = parent if parent and args.to in ("lead", "parent") else args.to
        if parent and to != parent:
            raise Fail(f"sub-agents hand off to their parent ({parent}), who combines or forwards it")
        to = recipients(cfg, s, to, agent)
        if len(to) != 1:
            raise Fail(f"hand off to one agent, not {args.to!r} ({', '.join(to)}); usually the lead")
        text, raw = tidy_fields(cfg, {"text": args.text})
        append("handoff", agent, exp=args.exp, to=to[0], **text, **({"raw": raw} if raw else {}))
        asked = []
        if cfg["review"]["required"] and not parent:          # ask the reviewers now, not at someone's next look
            asked = [n for n, a in sorted(s["agents"].items()) if not a["retired"] and n not in family(s, agent)
                     and n != to[0] and "review" in caps_of(s, cfg, n) and not s["agents"][n]["parent"]]
            for n in asked:
                append("msg", agent, to=n, exp=args.exp, text=f"please review {args.exp} (`arpp next` hands it to you)")
    print(f"handed {args.exp} to {to[0]}" + (f"; asked for a review: {', '.join(asked)}" if asked else ""))


def cmd_review(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        require(s, cfg, agent, "review")
        e = s["experiments"].get(args.exp)
        if not e or not e["evals"]:
            raise Fail(f"{args.exp} has no evaluated candidate to review")
        if agent in family(s, e["agent"]):
            raise Fail("you cannot review your own (or your family's) experiment")
        if e["status"] in CLOSED:
            raise Fail(f"{args.exp} is already {e['status']}")
        rev = e["evals"][-1]["rev"]
        text, raw = tidy_fields(cfg, {"text": args.text})
        append("review", agent, exp=args.exp, rev=rev, verdict=args.verdict, **text, **({"raw": raw} if raw else {}))
    print(f"{args.verdict} recorded on {args.exp} r{rev}")


def cmd_reject(args, cfg):
    agent = require_agent(args)
    require_init()
    with locked():
        s = replay()
        e = s["experiments"].get(args.exp)
        if not e:
            raise Fail(f"no experiment {args.exp}")
        if not owns(s, agent, e) and lease_holder(s, cfg) != agent:
            raise Fail("only the author, its parent or the lease holder can reject")
        if e["status"] in CLOSED:
            raise Fail(f"{args.exp} is already {e['status']}")
        by = args.superseded_by
        if by and by not in s["experiments"]:
            raise Fail(f"no work called {by}")
        if not by and not args.lesson:
            raise Fail("a failure needs --lesson \"<one line others should know>\" (or --superseded-by <id> when "
                       "other work already does the job)")
        text, raw = tidy_fields(cfg, {"reason": args.reason, "lesson": args.lesson or ""})
        append("reject", agent, exp=args.exp, **text, **({"superseded_by": by} if by else {}),
               **({"raw": raw} if raw else {}))
    print(f"closed {args.exp} as superseded by {by} (not a failure)" if by
          else f"rejected {args.exp}: recorded so nobody repeats it blindly")


def recipients(cfg, s, to, sender):
    """Agents a message for `to` reaches: an agent's name; `lead` (the lease holder, unless an
    agent is called that); or a role, meaning every active agent in it except the sender."""
    if to in s["agents"]:
        return [to]
    if to == "lead" and lease_holder(s, cfg):
        return [lease_holder(s, cfg)]
    if to in cfg["roles"]:
        names = [n for n, a in sorted(s["agents"].items()) if a["role"] == to and not a["retired"] and n != sender]
        if names:
            return names
        raise Fail(f"nobody has the role '{to}' right now")
    active = sorted(n for n, a in s["agents"].items() if not a["retired"])
    raise Fail(f"no agent or role called {to!r}; agents: {', '.join(active)}; roles: {', '.join(cfg['roles'])}")


def cmd_post(args, cfg):
    """A message (--to: one or more agents or roles). An agent's post without --to is a note: it is in the ledger for
    whoever searches or watches, but is sent to nobody, because each message costs every receiver a new session.
    Without --to, a person's post still reaches everyone."""
    agent = require_agent(args)
    require_init()
    text, raw = tidy_fields(cfg, {"text": args.text})
    note = not args.to and bool(os.environ.get("ARPP_TOKEN")) and not agent.startswith("@")
    with locked():
        s = replay()
        to = list(dict.fromkeys(n for part in args.to.split(",") if part.strip()
                                for n in recipients(cfg, s, part.strip(), agent))) if args.to else [None]
        for name in to:
            append("msg", agent, to=name, **text, **({"note": True} if note else {}), **({"raw": raw} if raw else {}))
    print("posted" + (f" to {', '.join(to)}" if args.to else " as a note: `arpp search` finds it; nobody is sent it (--to "
                      "<agent>[,<agent>] does that)" if note else " to everyone"))
    if args.to:
        from ..permissions import running_agents
        s = replay()
        off = [n for n in to if n not in running_agents(s)]
        if off:
            print(f"not running now: {', '.join(off)}. No answer will come until the human starts "
                  f"{'it' if len(off) == 1 else 'them'} again, so don't wait for one: go on without it.")


def register(add):
    p = add("handoff", cmd_handoff, "pass a checked result to the lead (sub-agents: to their parent)")
    p.add_argument("exp")
    p.add_argument("--to", required=True)
    p.add_argument("text")
    p = add("review", cmd_review, "reviewer: approve or request changes on someone else's work")
    p.add_argument("exp")
    p.add_argument("verdict", choices=["approve", "changes"])
    p.add_argument("text")
    p = add("reject", cmd_reject, "close a piece of work as failed, with the reason and the lesson")
    p.add_argument("exp")
    p.add_argument("reason", help="what happened")
    p.add_argument("--lesson", help="one line others should know before trying something similar")
    p.add_argument("--superseded-by", metavar="ID", help="not a failure: this other work already does the job")
    p = add("idea", cmd_idea, "write an idea down for anyone to take up later (or --drop <n> one of yours)")
    p.add_argument("text", nargs="?")
    p.add_argument("--area", help="default: the area of your open work, else general")
    p.add_argument("--why", help="the evidence or reasoning behind it")
    p.add_argument("--drop", type=int, metavar="N", help="drop your open idea #N")
    p = add("post", cmd_post, "write a note into the ledger, or message --to an agent, several (a,b), a role or lead")
    p.add_argument("text")
    p.add_argument("--to")
