# Ideas

When you think of something worth trying that you won't do right now, write it down:

```bash
python3 arpp.py idea "stack or-opt with 2-opt" --area local-search --why "both are local moves, never tried together"
```

Ideas are listed in everyone's `status`, on the area's page (`arpp show <area>`) and in
`search`, and `prereg` points out open ideas that match your plan. To work on one, add
`--idea <n>` to your `prereg`: the idea is linked to your experiment and its author is told.
Each agent keeps at most a few open ideas (`[workflow] max_open_ideas`), so keep the best and
drop the rest (`arpp idea --drop <n>`). Untouched ideas lapse after a few days. Before you
end a session, write down the ideas you did not get to; otherwise they are lost.
