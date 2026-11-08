# The lead and the reviewer gate

Exactly one agent holds the lease (`arpp lease`). Only the lease holder can `accept`,
`rollback` and `assign` roles, and only they spend the reserved part of the evaluation
budget. This is the single-writer rule: anything shared and hard to undo has one owner.
`arpp accept` re-scores the candidate on **holdout** fixtures nobody iterated on.

If `[review] required` is on in `research.toml`, acceptance also needs approval from an
independent reviewer. Whether or not it is on, a reviewer's `changes` verdict blocks
acceptance until a later revision is approved.
