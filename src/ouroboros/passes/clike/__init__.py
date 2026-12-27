"""Passes over the `clike` dialect: what every language of C's family shares.

Its modules by what they are for:

- to make the tree: `raiser`, with `structure`, `nested` and `build`;
- variables: `copies`, `coalesce`, `returns`, `narrow`, `declare`;
- expressions: `operators`, and `abstractions` with `choices`, `rotations`, `bit_counts` and
  `swaps`;
- loops: `loops` with `for_loops`, `first_tests`, `into_tests`, `last_steps` and `ways_out`,
  and `counted` with `indexed`, `walks` and `runs_once`;
- branches: `branches`, `guards`, `leaps`, `labelled`;
- a function in several: `parts`;
- what all of them ask about the tree: `expressions`, `statements`, `effects`, `needs`,
  `liveness`, `signatures`, `numbers`.
"""
