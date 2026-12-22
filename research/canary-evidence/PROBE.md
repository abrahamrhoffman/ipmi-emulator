# When addition order changes a prediction

This CPU probe constructs an example of a binary classifier whose **overall
positive rate stays exactly the same** despite eight changed predictions.
The changes occur in just one of eight cells. A check that pairs each
prediction with its reference can see all eight.

## Reproduce

Run in this directory with a C++17 compiler, IEEE binary32 floats and the
default round-to-nearest mode. Avoid fast math and reassociation.

```sh
work=$(mktemp -d) || exit 1
g++ -std=c++17 -O2 -Wall -Wextra -Wpedantic -Werror -ffp-contract=off probe.cpp -o "$work/probe"
"$work/probe" control > "$work/control.csv"
"$work/probe" candidate > "$work/candidate.csv"
for csv in "$work/control.csv" "$work/candidate.csv"; do
  awk -F, 'NR>1 {n[$3]++; d[$3]+=($5!=$6); delta[$3]+=$6-$5}
           END {for (i=0;i<8;i++) print i, n[i], d[i], delta[i]}' "$csv"
done
rm "$work/probe" "$work/control.csv" "$work/candidate.csv"
rmdir "$work"
```

The columns printed by `awk` are cell, session count, disagreements and
change in positive count. Each CSV is a separate replay. Both deliberately
use release `toy`, epoch `1` and the same session IDs for paired comparisons.
Do not concatenate them.

| Replay | Cells 0–6 combined | Cell 7 | All cells | Change in positives |
| --- | ---: | ---: | ---: | ---: |
| Control | 0 / 1,603 | 0 / 229 | 0 / 1,832 | 0 |
| Candidate | 0 / 1,603 | 8 / 229 (3.49%) | 8 / 1,832 (0.44%) | 0 |

Checked with GCC 14.2. Each file contains 229 unique sessions per cell,
with 1,832 distinct IDs overall. Four predictions changed in each direction.
The probe also checks every reference score against a binary64 sum, which
is exact for these inputs.

## How the counterexample works

All four weights are one. A positive score predicts class 1, otherwise 0.
The reference and control add the four features in pairs,
`(x0 + x2) + (x1 + x3)`. The candidate switches to
`((x0 + x1) + x2) + x3` only in cell 7. Cell IDs encode
`4 * kernel_path + 2 * large_batch + long_context` with binary flags.
Those flags simulate dispatch. No accelerator, batch or context is required.

Every cell contains the same deliberate stress pattern. Zero-based row
numbers 0, 29, …, 203 in the smaller panel use `[a, s/2, -a, -s/4]` where the sign `s`
alternates and `a = s × (2²⁴ + 2 × session_number)`. Binary32 values
around this magnitude are spaced two units apart. Adding `s/2` to `a`
rounds back to `a`. Pairing the two large terms first gives `s/4`,
while sequential addition gives `-s/4`. The code computes both labels
from their scores. All remaining rows use small multiples of one quarter
whose sums are exact in either order.

The workload, stress frequency and affected path are chosen by construction.
The fractions describe this finite fixture only. They cannot estimate a
serving failure rate, establish statistical confidence for real traffic
or demonstrate a GPU or compiler fault. The control checks the comparison
path by replaying the reference itself. It supplies no independent evidence
about real model quality.

## Larger panel

With `./probe candidate combined`, each cell continues to row 322. IDs use
a stride of 323 in both designs, so each smaller panel is a prefix within
each cell. The same stress pattern yields 12 differences in 323 cases in
cell 7 and zero in the remaining 2,261 cases. Six predictions change each
way. The combined check vetoes this candidate on its cell count alone.
Run each design as a separate demonstration. Never extend a real experiment
in response to its interim result and reuse the fixed-sample bounds.
