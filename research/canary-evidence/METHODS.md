# How much evidence is enough?

A release is evaluated once against a frozen reference. A **cell** is a predeclared combination of runtime path, batch class and context class. A case is a paired comparison on the same input. Count one mismatch when two binary labels differ. A veto signals a change. Calling that change harmful requires a trusted reference or a separately validated quality criterion.

## Decision model

There are eight cells. For cell $i$, take $n_i$ independent cases with common mismatch probability $p_i$. Let $X_i$ be the mismatch count. The tables assume independence across cells as well. Under the healthy envelope each $p_i$ is at most 0.005. A localized alternative has at least one $p_i$ at or above 0.05. The diffuse alternative sets every $p_i$ to 0.01. These illustrative design points were selected for the study. They need empirical justification for each workload. Intermediate behaviors have no promised classification.

Let $F(n,p,c)$ denote the binomial CDF through $c$. For local limits $c_i$, promote if all $X_i$ are within limits. Its probability is

$$
P(\text{promote})=\prod_i F(n_i,p_i,c_i).
$$

The pooled rule checks only the sum. Its probability follows by multiplying the eight binomial probability generating functions and summing coefficients through the total limit. This preserves heterogeneity. Substituting a binomial at the mean probability generally changes the answer.

## Fixed cost and an allocation tradeoff

[design.py](design.py) sets each local limit to the smallest integer with a healthy upper tail at most $0.05/8$. By a union bound the chance of any healthy veto is then at most 5%, even with dependence **between** cells if each count retains its binomial marginal. For the pooled rule use the whole 5% allowance. Discreteness means the achieved healthy risks differ.

With equal allocation, a bad release can pass only if its bad cell passes. Making all other cells perfect maximizes promotion by monotonicity. Seek the first $n,c$ satisfying

$$
8[1-F(n,0.005,c)] \le 0.05, \qquad F(n,0.05,c) \le 0.01.
$$

At fixed $c$, the bad-cell CDF decreases with $n$. The first feasible $n$ for that bound also gives the best healthy risk for that $c$. Searching from $c=0$ finds $n=229,c=4$. Increasing $c$ cannot lower the required $n$. The independent exhaustive check in [test_design.py](test_design.py) scans smaller sample sizes directly.

Traffic weights are 55, 15, 10, 8, 5, 4, 2 and 1 percent. Largest remainders, breaking ties by smaller index, assign 1,008, 275, 183, 146, 92, 73, 37 and 18 probes. Uniform allocation assigns 229 each. This compares fixed quotas, not random arrivals. One probe is the unit of cost. Long sequences and expensive hardware can break cost equivalence.

| Allocation and rule | Healthy veto | Promote with common fault | Promote with rare fault | Promote with diffuse fault |
|---|---:|---:|---:|---:|
| Traffic, pooled | 4.65% | <0.001% | 91.90% | 18.65% |
| Traffic, per cell | 2.33% | <0.001% | 75.82% | 57.00% |
| Equal, pooled | 4.65% | 12.34% | 12.34% | 18.65% |
| Equal, per cell | 4.89% | 0.93% | 0.93% | 50.62% |

The common and rare columns use the 55% and 1% slices. Their other seven cells are at 0.5%. In the stricter worst case with perfect peers, uniform local promotion rises to 0.974%. The [44 comparisons](results/risks.csv) include each possible fault location. The [36 calibration cases](results/sensitivity.csv) vary the number of cells and the healthy and faulty rates. Reducing the localized alternative from 5% to 2.5% at eight cells increases the local design to 5,976 cases.

## Joint calibration

Require $X_i \le c$ for every cell and $\sum_i X_i \le g$. With equal $n$ and identical $p$, the probability of both events is

$$
J(n,p,c,g)=\sum_{t=0}^{g}[z^t]\left(\sum_{j=0}^{c}\binom{n}{j}p^j(1-p)^{n-j}z^j\right)^8.
$$

[combined.py](combined.py) uses integer numerators and denominators. The only rounding occurs when serializing tables. The search scans $n$ from 1 through 512 and stops at the first feasible size. For each $n$ it checks local counts in increasing order.

1. We can assume $c\le g$ because replacing a larger local limit by $g$ changes no decisions. Skip any $c$ failing the single-bad-cell bound with perfect peers. All larger $c$ fail too.
2. If local limits alone violate healthy risk, no extra veto can fix it. Otherwise take the smallest $g$ giving $J(n,0.005,c,g)\ge0.95$. Any larger $g$ can only increase diffuse promotion.
3. Accept if $J(n,0.01,c,g)\le0.10$. The first solution is $n=323,c=6,g=19$. At 322 per cell with these limits, diffuse promotion is 10.053%.

The [comparison at both budgets](results/combined.csv) shows the gain over each single check. Minimum applies to deterministic, symmetric local and total cutoffs with equal allocation and a single look. Adaptive sampling, randomization, prior probabilities and uneven costs are open alternatives. The diffuse target is an exploratory addition prompted by the first comparison.

## A deliberate failure of independence

In [the block model](results/clustered.csv), each full block of $b$ rows repeats one Bernoulli outcome. A shorter final block has an independent draw. The per-cell generating function is

$$
(1-p+p z^b)^{\lfloor n/b\rfloor}(1-p+p z^{n\bmod b}).
$$

The last factor equals one for an exact multiple. Local truncation and convolution proceed as before. This preserves per-row risk but destroys the original count law. With $b=2$, every combined target is missed. Rejecting duplicate IDs alone cannot fix correlation among distinct rows. A retry, shared cache entry or common hardware failure can make two observations dependent.

A fixed-sample rule also loses its guarantees under repeated looks, cherry-picked reruns, incomplete cases, changing traffic labels or selective sampling after observing outcomes. A/A rates, cohort definitions, error budgets and a stopping rule must be frozen independently of evaluation. There are no production confidence claims.

## Prior work and scope

- [Google SRE, Canarying Releases](https://sre.google/workbook/canarying-releases/) motivates representative samples, attribution and the cost of exposure.
- [Argo Rollouts architecture](https://argo-rollouts.readthedocs.io/en/stable/architecture/) describes existing deployment and analysis mechanics. This study concerns how much evidence a metric should require.
- [Anthropic's incident analysis](https://www.anthropic.com/research/a-postmortem-of-three-recent-issues) documents sticky routing and configuration-specific behavior. [Its API migration](https://www.anthropic.com/research/migrating-api-to-rust) describes replay and fine-grained comparisons. These motivate the question. The experiment reproduces neither system.
- [Abe Hoffman and Martin Smith, SREcon26 Americas](https://www.usenix.org/conference/srecon26americas/presentation/hoffman) discuss heterogeneous GPU fleet reliability. The connection here is that a single aggregate can hide a problematic operating condition.

The statistical ingredients are standard. The contribution is the reproducible comparison of allocation and decision rules, a finite search for their joint cost and an executable failure case.
