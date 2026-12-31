# Negative fixtures

Each `tr*-fail.json` file is named for the rule it tests.
`test_negative_fixtures.py` holds each file it lists to the exact set of issue codes it must report.

## Source of the solid fixtures

These five are scripted changes to topo-feature's `cube.json`
([`4e01f5d1`](https://github.com/ogcincubator/topo-feature/blob/4e01f5d1/_sources/features/topo-feature-multi-collection/examples/cube.json), Apache License 2.0):

| File | Change to the cube |
| :- | :- |
| `tr04-open-ring-fail.json` | The last edge of one ring is removed, and the solid is removed. |
| `tr06-missing-opposite-faces-fail.json` | Two opposite faces and their rings are removed; the declared volume is 666.333 m³. |
| `tr11-dangling-edge-reference-fail.json` | One edge references a point that does not exist; only that edge and the points are kept. |
| `tr27-flipped-face-fail.json` | One face is reversed in the shell; the declared volume is 666.333 m³. |
| `tr27-flipped-opposite-faces-fail.json` | Two opposite faces are reversed in the shell; the declared volume is 333.167 m³. |

One more is a scripted change to `cube-with-void.json` from the same commit and folder:

| File | Change to the cube with a void |
| :- | :- |
| `tr30-void-outside-fail.json` | The void shell's points are moved 20 m east, outside the outer shell. |

The declared volumes match what the changed topology gives, so that TR-26 does not also fail.
The other `tr*-fail.json` files are copies of topo-feature's tests of the same names.
