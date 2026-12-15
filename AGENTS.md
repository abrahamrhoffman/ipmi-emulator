# Working in this checkout

The Mac is the SSH client and editor. Build and run the lab on the two DGX Sparks with `./labctl`. The [operations guide](docs/operations.md) lists the endpoints, commands and recovery procedures.

- Run `./labctl status` and `./labctl jobs` before rolling out changes. A source sync updates bind mounts. Wait for active provisioning and user sessions to finish before restarting services.
- Keep host changes within the `ipmilab` project and `~/ipmi-emulator`. Preserve unrelated containers, Docker caches, physical networking and RDMA settings. Use the existing SSH aliases and key trust.
- Keep credentials out of the checkout and logs. Use `./labctl credentials` only in the user's interactive terminal. The CA returned by `./labctl ca` is public.
- Run `python3 -B tests/launcher_smoke.py` for the client fixtures. After `./labctl build`, run `cd ~/ipmi-emulator/source && tests/check` on Spark 0 for the service tests. See [validation](docs/validation.md) for live checks.
- Treat disk cleaning, undeployment, forced power changes and destruction as destructive operations. Use existing active guests for read-only integration checks.
