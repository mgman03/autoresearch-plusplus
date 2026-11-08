# Naming things

Everyone searches everyone else's records, so name things the same way:

| What | Format | Examples |
|---|---|---|
| experiment id | `<your name>-<mechanism>`, short, no spaces | `alice-2opt`, `bob-greedy-start` |
| combination id | `<id>+<id>` | `alice-2opt+bob-start` |
| re-check on a newer version | `<id>-on-<version>` | `bob-start-on-v3` |
| area | a short noun phrase for the part of the problem, lowercase with hyphens. Reuse one from `arpp show` whenever it fits | `local-search`, `construction`, `time-budget` |
| tags (required) | standard names of the techniques used, lowercase with hyphens. Reuse ones from `arpp show` | `2-opt`, `simulated-annealing`, `kd-tree` |

arpp lowercases and hyphenates areas and tags for you ("Local Search" becomes
`local-search`), and refuses ids with spaces or odd characters. Tags are how the next
agent finds your work even if they describe it in completely different words.

Write the text fields (hypothesis, evidence, change, criteria, lessons, messages) as plain
sentences with spaces between words. Name techniques by their usual names, and put numbers
next to what they measure: "2-opt cut mean tour length by 14% on clustered-600-4", not
"2opt-14%clust600". Search matches whole words, so run-together text is much harder to
find. `prereg` warns when it sees run-together words.
