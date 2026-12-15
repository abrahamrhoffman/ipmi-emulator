# Provisioning with Ironic

Spark 0 runs OpenStack Ironic 39.1.0 in one process with its API, conductor and SQLite database. A single dnsmasq instance serves the two known MAC addresses on `br-pxe`. The web and CLI controls share a per-node operation lock. Ironic uses the IPMI driver for power and boot requests and the in-band Ironic Python Agent (IPA) for inspection, cleaning and disk writes.

Run these commands as the lab user on Spark 0 after both workers and the lab network are ready.

```bash
cd "$HOME/ipmi-emulator"
source/deploy/ironic/prepare-assets
docker build -t ipmilab-ironic:local source/deploy/ironic
source/scripts/compose up -d --no-deps ironic
source/scripts/compose exec -T ironic curl -fsS http://127.0.0.1:9385/health
source/scripts/compose exec -T ironic lab-ironic status
```

For a fresh VM, select `node-arm-01` or `node-x86-01`. **Provide erases disk metadata. Deploy writes Debian 13 to the VM disk.** Only run these operations against a lab VM whose disk may be replaced.

```bash
node=node-x86-01
for action in enroll inspect provide deploy verify
do
    source/scripts/compose exec -T ironic lab-ironic "$action" "$node" || break
done
```

The sequence moves through manageable, available and active. The verify command compares Ironic's inspection inventory with the selected guest architecture, MAC, boot mode and disk. Disk boot and cloud-init can continue after the node becomes active. Cloud-init installs Debian ipmitool using packages on the isolated HTTP server and the digest list delivered on the config drive. The tools installer waits for cloud-init, supplies missing packages over SSH, and checks the guest service, KCS, FRU and sensors. The second command repeats the checks without changing the guest.

```bash
source/deploy/ironic/install-guest-tools "$node"
source/deploy/ironic/check-guest "$node"
source/deploy/ironic/guest-ssh "$node" 'sudo ipmitool -I open sdr list'
```

The SSH helper uses the private bridge and stores host keys in `state/ironic/guest_known_hosts`. Host key aliases include the deployment generation. If a key changes within a generation, verify the fingerprint against that guest's serial console before replacing the cached key. The VM receives only the public key and the guest service files.

## Operations

- Inspect progress with `source/scripts/compose exec -T ironic lab-ironic status` and `source/scripts/compose logs --tail=100 ironic`. Keep logs private. Config files and ramdisk boot messages can contain temporary deployment credentials.
- An interrupted CLI invocation leaves the Ironic task running. Check node state before retrying. An inspection failure can be retried with `inspect` after fixing the cause. `undeploy` tears down an instance and triggers automatic metadata cleaning. Metadata cleaning does not sanitize the disk.
- The loopback controller accepts POST requests to `/{verb}/{node}` with the Ironic bearer credential. Supported verbs are `status`, `prepare`, `enroll`, `inspect`, `provide`, `deploy`, `verify` and `undeploy`. A target of `all` runs serially. The CLI uses the same functions and returns JSON. Ironic records power changes made through other IPMI clients at the next sync. The readiness endpoint checks the IPMI driver. It does not check guest reachability.
- Preserve the whole `state/ironic` directory across service restarts. The ramdisk cache and HTTP directory must share a filesystem because Ironic uses hard links. Avoid restarting the controller during an operation.
- Run `python3 -B deploy/ironic/test_lab.py` with Python 3 and Requests for offline tests.

## Asset provenance

The asset script checks the [Debian 13 image digests](https://cloud.debian.org/images/cloud/trixie/20261130-2678/SHA512SUMS) and the [stable 2026.2 AMD64 IPA checksums](https://tarballs.openstack.org/ironic-python-agent/dib/files/ipa-debian-stable-2026.2.sha256). Upstream rebuilds the IPA files under the same URLs. A cache miss after a rebuild will fail verification until the new pair's hashes are reviewed and updated together in `fetch-assets.py`. Preserve the verified cache for repeat installs.

For ARM64, a temporary Debian VM uses KVM, 3 vCPUs and 6 GiB of memory inside a build container. No host devices besides KVM are passed to this builder. The VM runs [IPA Builder](https://docs.openstack.org/ironic-python-agent-builder/2026.2/admin/dib.html) 7.4.1 and diskimage-builder 3.42.0 with IPA 13.0.1 and the same source revisions recorded by the [OpenStack Debian job](https://tarballs.openstack.org/ironic-python-agent/dib/files/ipa-debian-stable-2026.2.d/dib-manifests/dib-manifest-git-ipa-debian-stable-2026.2). The new files get a local checksum manifest. Package mirrors change over time, so separate builds can produce different hashes. The checked-in Python constraint file comes from [OpenStack 2026.2](https://releases.openstack.org/constraints/upper/2026.2).

The guest tool lock records SHA-256 checksums after APT signature validation of the Debian 13 package indexes for each architecture. The installer checks those digests both on Spark 0 and inside the guest. It skips installed versions and refuses downgrades. No guest Internet access is required.
