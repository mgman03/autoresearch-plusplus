# Finding what is already known

Never start work blind. The ledger answers most questions faster than re-running things:

```bash
python3 arpp.py show                          # every experiment, every area and tag in use
python3 arpp.py show local-search             # one area: who works there, accepted changes, failures + lessons
python3 arpp.py show clustered-600-4          # one fixture's score by version, what helped and hurt it
python3 arpp.py show alice-2opt [--diff]      # one experiment in full, or its code change
python3 arpp.py search "simulated annealing" "metropolis" "temperature schedule"  # several phrasings, merged
python3 arpp.py search --status rejected --area construction   # filters: --agent --tag --fixture --since
python3 arpp.py search --wide "<idea>"        # more, looser results when you need to be sure
```

Search matches both words and meaning, but meaning matching uses a small model and can
miss. Before concluding "nobody tried this", search with **two or three phrasings**: the
technique's usual name, a plain description of the mechanism, and the symptom it fixes.
Then read what comes back yourself. You decide what is relevant, not the score.

Research outside the ledger is welcome too: papers, documentation and the web, to find
known techniques and how others solved similar problems.

The same information is also kept as plain markdown in `.arpp/views/`: `INDEX.md`,
`areas/`, `experiments/` and `fixtures/`. It is regenerated after every change, so you can
grep it or read it with your own tools. Never edit it.
