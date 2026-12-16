# SparkDeploy

A two-host controller for changing the routing policy of a running Go service. The first rollout stage exposes ten of 100 synthetic request IDs on spark0. A failed health gate restores the previous baseline before further promotion. The two routing containers are isolated from the IPMI lab and serve no external traffic.

From the IPMI checkout run `./spark-deploy/deploy demo --drill` to reproduce the failure locally. The expected exit code is 1 after a verified rollback. Run `./spark-deploy/deploy doctor --live` to check the two real hosts without deploying.
