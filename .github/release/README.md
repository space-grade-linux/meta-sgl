<!-- SPDX-License-Identifier: CC-BY-4.0 -->

# SGL release workflow (prototype)

The release workflow reuses `build-sgl.yml`. Its scope is the seven existing
Scarthgap CI configurations and, once their actual callers and KAS configs are
present, the three proposed Wrynose configurations of PR #76. It has not run
on GitHub Actions. All ten targets were built locally and packaged with this
tooling (see Evidence still required).

## Target contract and evolution

`targets.json` declares the exact stable artifact names and SBOM format for each
KAS configuration. `release.py plan .` derives the matrix from actual reusable
workflow callers; the runner/profile values come from those callers. It fails
if a caller has no contract, if the configuration is absent, or if a non-pending
contract has no caller. Pending #76 rows are omitted only when both the caller
and config are absent. When #76 merges, clear `pending_pr` after verifying the
real artifacts. A removal must delete both the CI caller and contract row. Add
one row for a new build and use the existing CI workflow pattern; no change to
release orchestration is required. Historical/manual-only KAS configs are not
silently treated as release targets. Any other release scope is a maintainer
policy decision.

Two format-specific checks (`VALIDATORS`, `SUFFIX`) have a common interface:

- SPDX 2.2: native TAR/Zstandard integrity, JSON objects, unique flat names,
  image document and package identity, index membership/SHA-1/namespace,
  unique namespaces, and every external document reference of every document
  resolves to a document in the archive with the SHA-1 it declares. OE-Core's
  `combine_spdx` builds the archive that way and only writes SHA1 references.
- SPDX 3.0: OE-Core's own model (`meta/lib/oe/spdx30`, generated and
  stdlib-only) from the OE-Core checkout of the build, passed with `--oe-lib`.
  These are the checks of OE-Core's oe-selftest for this file: the model reads
  it, and no SPDX ID is left unresolved apart from declared imports (the
  generator only warns about those). Writing the objects back checks required
  properties and cardinality. The image SBOM, named for the image, must be the
  document's only root, as `create_sbom` makes it, with a 3.0-series
  specVersion.

Neither is a semantic SPDX validator, proof that the SBOM describes every
released file (see below), nor vulnerability or certification assurance. The
SPDX 3 check also ran on the real image SBOMs of the three PR #76 targets
(4.4 MB and about 6,000 elements each) in about 0.5 s each with a peak near
90 MB; it reads the JSON document into memory. SPDX 2 reads one member at a
time. No timestamp match between image and SBOM is assumed. Add a new format
explicitly to the two maps and add fixtures; do not silently accept unknown
formats. No conversion is performed.

## What the SBOM covers

Three different guarantees:

- `SHA256SUMS`, at release and bundle level: integrity of every released file.
- The format checks above: the SBOM has the structure its generator writes.
- Which released files the SBOM describes by hash: decided by OE-Core's
  generator and the recipes, not by this workflow.

In the pinned revisions OE-Core hashes the files of packages and, in SPDX 3,
the files an image task writes (`IMAGE_OUTPUT_MANIFEST`). Neither version
hashes what other recipes deploy. Observed in the local builds:

| Target | Hash in the SBOM | No hash in any SPDX document |
| --- | --- | --- |
| qemux86-64-sgl, qemux86-64-spaceros (SPDX 2.2) | `bzImage`, as the identical file of the installed `kernel-image-bzimage` package | `rootfs.ext4`, `rootfs.tar.bz2`, manifest, `qemuboot.conf` |
| qemuarm64-sgl, qemuarm64-spaceros, qemuriscv64-spaceros (SPDX 2.2) | `Image`, as the identical file of the installed `kernel-image-image` package | `rootfs.ext4`, `rootfs.tar.bz2`, manifest, `qemuboot.conf`; `fw_jump.elf` on RISC-V |
| beaglev-fire-spaceros (SPDX 2.2) | none | `wic.gz`, `wic.bmap`, manifest |
| pic64hpsc-sgl (SPDX 2.2) | none: `Image` and `u-boot.bin` are hashed only in their package documents | `rootfs.cpio.gz`, manifest |
| leon-gr740-sgl (SPDX 3.0.1) | `rootfs.cpio.gz`, `rootfs.tar.zst` | `.ram`, `vmlinux-initramfs-leon-gr740.bin`, manifest |
| leon-gr765-sgl (SPDX 3.0.1) | `rootfs.cpio.gz`, `rootfs.tar.zst` | `.ram`, `vmlinux-initramfs-leon-gr765.bin`, manifest |
| noelv-gr765-sgl (SPDX 3.0.1) | `rootfs.cpio.gz`, `rootfs.tar.zst` | `fw_payload.elf`, `Image-initramfs-noelv-gr765.bin`, manifest |

The LEON `.ram` and `vmlinux-initramfs` contain the hashed `rootfs.cpio.gz`
byte for byte. The NOEL-V `fw_payload.bin` and `fw_payload.elf` contain
`Image-initramfs` byte for byte, which in turn contains the uncompressed cpio,
exactly the decompressed `rootfs.cpio.gz`. `fw_payload.bin` is hashed only in
the `opensbi` package document, which the image SBOM does not include. On the
five boards, the kernel, firmware and boot loader have no hash in the image
SBOM. Closing these gaps belongs in OE-Core or the BSP layers, not in this
workflow.

## Version names (proposal)

| Tag | Example | Kind | GitHub draft |
| --- | --- | --- | --- |
| `vMAJOR.MINOR.PATCH` | `v0.1.0` | release | draft |
| `vMAJOR.MINOR.PATCH-alphaN`, `-betaN`, `-rcN` | `v0.1.0-rc1` | pre-release | draft marked pre-release |

N starts at 1. Numbers have no leading zeros. Anything else, such as `-rc.1`,
`-RC1`, `-rc0` or build metadata (`+...`), is refused before a build starts.
The suffix is part of every asset name (`sgl-v0.1.0-rc1-<target>.tar.zst`),
so a pre-release and its release never share an asset name. Publication
checks that the draft carries the expected pre-release flag. The maintainers
still decide when a draft is published and which release is the latest.

The names follow PX4 (`v1.18.0-alpha1`, `-beta1`, `-rc1`) and Zephyr
(`v4.5.0-rc1`). They are Semantic Versioning 2.0.0 pre-releases, ordered
alpha < beta < rc < release. SemVer compares `rc10` and `rc2` as text, so
`rc10` sorts first. Past nine candidates of one version, the dotted form
`-rc.10` (Kubernetes) sorts numerically; that is a one-line change to
`VERSION`. What each stage requires (PX4's alpha, beta and rc exit criteria,
Zephyr's release criteria) is release policy for the maintainers and the TSC.
This workflow only names and marks the release.

- Semantic Versioning 2.0.0, items 9 and 11: https://semver.org/spec/v2.0.0.html
- PX4 release process:
  https://github.com/PX4/PX4-Autopilot/blob/main/docs/en/releases/release_process.md
- Zephyr release process: https://docs.zephyrproject.org/latest/project/release_process.html

## Release lifecycle

- `vMAJOR.MINOR.PATCH` or one of its pre-releases (see Version names)
  triggers the workflow. The tag must resolve to a commit on the history of
  upstream main. The exact commit is carried through the matrix and publication.
- Each existing build job runs with shared APT/download/sstate cache steps
  disabled in release mode. Verify the actual runner, mirrors, and IAM settings
  before claiming isolation. Normal CI keeps its existing cache and collection
  behavior; the kas command also receives the quoting correction.
- Each build packages its own target, following only symlinks inside the deploy
  directory, keeping the documented aliases and refusing empty/missing files.
  The bundle includes the SBOM and `SHA256SUMS`. The build emits a receipt with
  commit, version, run ID, attempt, target, size, and SHA-256. A single target
  archive must be smaller than 2 GiB. The archive lists its members in name
  order with owner 0, mode 0644 and the epoch as date, so two bundles of one
  deploy are identical byte for byte. Reproducing the deploy is up to Yocto.
- A read-only job verifies all expected bundles in this run/attempt, including
  inner checksums, and a separate publishing job repeats verification before
  using its write-capable token. No artifacts from another run are selected.
  A partially re-run matrix fails closed; use a full rerun. The verification
  and publishing jobs download bundles independently (an explicit bandwidth
  trade-off); hardlinks avoid another full copy on the same filesystem.
- Publication is limited to the upstream repository and tag push events. It
  refuses to run if the whole release list, drafts included, has a release for
  the tag (GitHub accepts several drafts for one tag). A list that fails, on
  any page, stops it; `gh release view` is not used for this, because it can
  answer "release not found" when one of its lookups fails (cli/cli#15101).
  It creates an `UNVERIFIED` draft, then lists again: the draft gh created, by
  the `html_url` gh printed, must be the only release for the tag. It compares
  remote names, byte lengths, SHA-256 digests and states, checks the release
  tag again (see Release tag), then renames that draft by its release ID.
  GitHub has no atomic "create if absent" for releases: someone with write
  access can still add or change a release between two of these steps. The
  second list catches a release added before it; later changes are left to
  the `release` environment and the maintainers' review of the draft.
  It does **not** make the release public. The maintainers decide when to
  publish. A failed draft is never clobbered; recover manually after inspection.
  Tag rules, branch restrictions, environment approval and action/layer pinning
  are administrative prerequisites, not implemented policy. A check inside a
  workflow loaded from a tag is not an independent authorization boundary.

The manual `workflow_dispatch` performs the same build and verification but
never publishes. It requires the workflow on the default branch and authorized
RunsOn capacity. Test locally first; do not dispatch in upstream without approval.

## Release tag (proposal)

On a tag push, `prepare` runs `release.py check-tag`. Any failure, including
an unreachable GitHub API, stops the run before a build starts.

- Annotated tag with an exact identity. Lightweight tags are refused. The tag
  object must name this tag and the checked-out commit: no tag of a tag, no
  tag object pushed under another name. The commit must be on upstream `main`.
- Valid signature. GitHub must report the tag object
  (`GET /repos/{owner}/{repo}/git/tags/{sha}`) as `verified`, reason `valid`.
- Authorized signer. The signature must also verify, with `git verify-tag`,
  against the signing keys now in the GitHub profile of exactly one release
  signer: `/users/{login}/gpg_keys` in a scratch GnuPG home and
  `/users/{login}/ssh_signing_keys` in an SSH allowed-signers file. A valid
  signature by anyone else is refused, and so is S/MIME, which GitHub
  verifies against certificate authorities, not account keys. GitHub keeps a
  signature verified after its key is revoked; this check uses current keys.
- Pinned tag object. `prepare` outputs the tag object SHA.
- Checked again at publication. After the `release` environment approval,
  `publish` repeats the whole check before it creates the draft, and once more
  before the draft loses its `UNVERIFIED` title: the same tag object and
  commit, the commit still on `main`, GitHub's verification, and the signers
  and keys of that moment. A signer removed from `MAINTAINERS.md`, a signing
  key removed or revoked, or `main` rewritten without the commit while the
  targets build stops the publication. After a signer or key change, the tag
  must be signed again by a current signer. An unreachable GitHub API stops
  it too. The last check runs right before the draft is renamed. Making the
  verified draft public stays a maintainer's decision; the workflow does not
  check at that moment, and only the protection of `main` covers it.

Proposal: the release signers are the current maintainers in `MAINTAINERS.md`
on `main`, the list the committers already keep. A narrower list, such as
release managers, only changes `signers()`. PR #45 states the meta-sgl rule
for commits ("a gpg key that matches a key pair stored in their github
profile"); this applies it to the release tag. SSH keys are accepted because
GitHub and Zephyr's process accept them; keep OpenPGP only if preferred.

The workflow and `release.py` come from the tagged commit, so this gate does
not replace repository settings. Administrative prerequisites: a tag ruleset
limiting who can create, move or delete `v*` tags (PX4 has one), protection of
`main` and the `release` environment. GitHub immutable releases, if enabled,
lock the tag and assets once a maintainer publishes the draft.

- PX4: "Tags must be GPG-signed", by maintainers with registered keys:
  https://github.com/PX4/PX4-Autopilot/blob/main/docs/en/releases/release_process.md
- Zephyr: annotated `git tag -s`, PGP or SSH, not the GitHub release UI:
  https://docs.zephyrproject.org/latest/project/release_process.html
- Linux kernel: "always sign Git tags":
  https://docs.kernel.org/process/maintainer-pgp-guide.html
- meta-sgl PR #45:
  https://github.com/space-grade-linux/meta-sgl/pull/45#issuecomment-4185938408
- GitHub signature verification:
  https://docs.github.com/en/authentication/managing-commit-signature-verification/about-commit-signature-verification
- GitHub immutable releases:
  https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases

## Assets

One `sgl-vX.Y.Z-<target>.tar.zst` per target (including its original SBOM), plus a
release-level `SHA256SUMS` and `release-manifest.json`. Names inside packages are
unchanged for boot tools. For example:

```sh
sha256sum -c SHA256SUMS
tar --zstd -xf sgl-v1.2.3-qemux86-64-sgl.tar.zst
sha256sum -c SHA256SUMS # inner manifest after extraction in a fresh directory
```

Each bundle also holds `kas.lock.yml`, which `kas dump --lock` writes after the
build: the commit of every layer repository kas checked out. meta-sgl itself is
the release commit. `release.py` checks only its form, one full commit per
repository; the list is complete because kas writes it in the same job, from
the configuration it built. Saved next to the KAS configuration as
`<config>.lock.yml`, it makes kas check out the same commits again. It does not
pin kas, the host tools or the downloads.

Use a fresh directory when extracting a bundle so that its `SHA256SUMS` does not
replace the release-level manifest. Package names are target-specific; aliases
and timestamps are not duplicated by this workflow.

## Provenance attestation (proposal)

On an upstream tag push, a separate `attest` job signs SLSA build provenance
for every release asset with `actions/attest` v4.2.2 (GitHub's recommended
action; `attest-build-provenance` v4 wraps it). The subjects are the lines of
the release-level `SHA256SUMS` that `verify` computed: each bundle and
`release-manifest.json`, by name and SHA-256. `publish` waits for the
attestation and refuses to upload any other set. The SBOMs are covered as
members of the attested bundles: `actions/attest` reads SBOMs only as SPDX 2
JSON documents or CycloneDX, and this workflow does not convert them.

The `SHA256SUMS` file itself is not a subject, so `gh attestation verify
SHA256SUMS` finds nothing: verify the assets. `sha256sum -c SHA256SUMS` shows
that the files match the list, not who wrote it.

The job has only `id-token: write` and `attestations: write`, no checkout and
no project code. Because it holds the OIDC token, the action is pinned to a
commit SHA, as GitHub's security guide recommends; a new version is a reviewed
change of that SHA. The other workflows keep their version tags (proposal).

What it states and what it does not:

- It binds each asset digest to this repository, `release.yml`, the tag, the
  commit and the run, signed with a short-lived Sigstore certificate. For a
  public repository that is the public-good instance, so the statement is
  also published in the Rekor transparency log.
- It is provenance of the packaging by this run, not of the compilation. The
  Yocto builds run in the `build` jobs on self-hosted RunsOn runners; the
  provenance names the GitHub-hosted runner of `attest`. It records no layer
  revisions, sstate or build host state.
- GitHub describes artifact attestations alone as SLSA v1.0 Build Level 2.
  No SLSA level is claimed here.
- Only GitHub Actions can produce it. The tests cover the job definition and
  its shell steps, not the action.

Check a downloaded asset:

```sh
gh attestation verify sgl-v1.2.3-qemux86-64-sgl.tar.zst \
  --repo space-grade-linux/meta-sgl \
  --signer-workflow space-grade-linux/meta-sgl/.github/workflows/release.yml \
  --source-ref refs/tags/v1.2.3
```

With immutable releases enabled, publishing the draft also creates GitHub's
release attestation (`gh release verify v1.2.3`,
`gh release verify-asset v1.2.3 FILE`). The two answer different questions:
which run produced the asset, and whether it is an asset of that release.
Kubernetes and CPython (PEP 761) also sign releases with Sigstore identities
instead of long-lived keys.

- actions/attest: https://github.com/actions/attest
  (v4.2.2 = commit 1e69f48acb82d1966a394da916b4c1698aa569d6)
- Pinning actions to a commit SHA:
  https://docs.github.com/en/actions/reference/security/secure-use
- Artifact attestations and SLSA levels:
  https://docs.github.com/en/actions/concepts/security/artifact-attestations
- SLSA v1.0 levels: https://slsa.dev/spec/v1.0/levels
- Kubernetes: https://kubernetes.io/docs/tasks/administer-cluster/verify-signed-artifacts/
- PEP 761: https://peps.python.org/pep-0761/

## Local checks

Requires Python 3.12+, PyYAML for plan, GNU tar and zstd; the tag check and
its tests also need git, GnuPG and `ssh-keygen`. The SPDX 3 tests
need `SGL_OE_LIB` set to an OE-Core `meta/lib` that has `oe/spdx30`, as the
release test workflow fetches it from the Wrynose revision in
`kas/yocto/wrynose.yml`; without it they are skipped.

```sh
python3 .github/release/release.py plan .
SGL_OE_LIB=/path/to/openembedded-core/meta/lib \
  python3 -m unittest discover -s .github/release/tests -v
```

Actual deploy validation without running CI (adjust paths and target):

```sh
KAS_WORK_DIR=/path/to/kas-work kas dump --lock kas/sgl-scarthgap-qemux86-64.yml > /path/to/kas.lock.yml
python3 .github/release/release.py bundle \
  --oe-lib /path/to/kas-work/layers/openembedded-core/meta/lib \
  --kas-lock /path/to/kas.lock.yml \
  qemux86-64-sgl /path/to/deploy /path/to/new/output v0.0.0 "$(git rev-parse HEAD)" 1 1
```

This produces local files only. Do not call `publish` locally.

## Evidence still required

- Nine targets were built locally from PR #76 (b59c933) and qemux86-64-sgl
  from main (f5a226c); PR #76 adds files for its three targets and changes
  only documentation otherwise. The real deploys were packaged with this
  tooling: every catalog name present, the real SBOM accepted, bundle
  contents identical to the deploy. Five QEMU targets
  booted to a login prompt: Scarthgap x86-64 and ARM64, and the x86-64, ARM64
  and RISC-V SpaceROS images, on which two ROS 2 nodes also exchanged a
  message with Cyclone DDS and with Fast DDS. The three Wrynose targets of
  PR #76 (LEON GR740, LEON GR765, NOEL-V GR765) were not booted: GRMON, TSIM,
  a NOEL-V simulator or hardware is needed. The two other boards were checked
  offline: the BeagleV-Fire image against its `.wic.bmap`, and the PIC64
  kernel and U-Boot headers and `.cpio.gz`. PIC64 boot depends on Microchip's
  SDK/emulator. The other packaging cases in the tests are synthetic.
- PIC64's vendor layer fetches its kernel and U-Boot over SSH from public
  GitHub repositories. Release builds restore no download cache, so they
  fetch both. Without an SSH key that fetch fails, and bitbake falls back to
  the HTTPS rule OE-Core adds to `MIRRORS` (`mirrors.bbclass`), with a
  warning. Checked locally for U-Boot with SSH disabled and an empty
  download directory; the kernel URL matches the same rule. Trying HTTPS
  first, in `kas/machine/pic64hpsc.yml`, is a separate change.
- SPDX 2.2 (Scarthgap): a document restored from an sstate cache made by
  another build can declare the SHA-1 of that build's copy of a document it
  refers to, because OE-Core leaves some dependencies out of task signatures
  (`SIGGEN_EXCLUDE_SAFE_RECIPE_DEPS`, `SIGGEN_EXCLUDERECIPES_ABISAFE`). Four
  local builds that shared one sstate between machines had such references;
  the archive check refused their SBOMs until the documents were made again.
  In release mode the build jobs skip the cache steps, and this repository
  sets no `SSTATE_MIRRORS` and no upstream hash equivalence server, so no
  document should come from another build. The runner images were not
  inspected: the bitbake sstate summary of the first release build should
  show `Local 0 Mirrors 0`. Two local builds with no sstate from another
  build were accepted as built: qemux86-64-sgl, from empty caches, and
  pic64hpsc-sgl, one of the four, whose other files came out byte-identical
  to those of its shared-sstate build.
- Wrynose (OE-Core 6.0.3): the three PR #76 builds confirmed SPDX 3.0.1,
  `${IMAGE_LINK_NAME}.spdx.json` and the image SBOM as the document's only
  root.
- Runner capacity: per-target packaging limits aggregation of raw deploy
  files; verify/publish still need enough room for every compressed bundle.
  Older CI sizes are not a guaranteed bound. Measure both free space and peak.
- This workflow uses the upstream RunsOn setup and host dependency choices.
  actionlint 1.7.12, with ShellCheck 0.11.0, reports nothing for the release,
  build and test workflows. GitHub Actions execution, the GitHub API answers
  (tag verification, signing keys, releases), `actions/attest` and all actual
  builds require a run on GitHub. The tests replace gh; the tag tests use real
  git, GnuPG and SSH signatures. `publish` needs gh 2.48 or later
  (`gh api --slurp`); the Ubuntu 24.04 runner image lists 2.106.0.
- Some KAS configurations follow layer branches. Each bundle records the
  commits a build used (`kas.lock.yml`) but pins nothing for the next build.
  kas (`pip install kas`), actions and other external dependencies are not
  pinned either, so builds are not guaranteed to be reproducible. The
  project/TSC controls that policy.

## Source references

- Issue #38: https://github.com/space-grade-linux/meta-sgl/issues/38
- Current shared CI: https://github.com/space-grade-linux/meta-sgl/blob/f5a226c6e6ce0bd323ac857c69ab7f0939a623a4/.github/workflows/build-sgl.yml
- PR #76: https://github.com/space-grade-linux/meta-sgl/pull/76
- LEON guide: https://github.com/kristoffermodig/meta-sgl/blob/b59c933f018c32f87b4e218c8e2616a088655069/docs/building-leon.md
- NOEL-V guide: https://github.com/kristoffermodig/meta-sgl/blob/b59c933f018c32f87b4e218c8e2616a088655069/docs/building-noel.md
- PIC64 guide: https://github.com/space-grade-linux/meta-sgl/blob/main/docs/building-pic64hpsc.md
- OE-Core Wrynose: https://github.com/openembedded/openembedded-core/blob/ef022bf82d79015802309d14c28b13373ebe53f5/meta/classes/create-spdx-3.0.bbclass
- OE-Core generator: https://github.com/openembedded/openembedded-core/blob/ef022bf82d79015802309d14c28b13373ebe53f5/meta/lib/oe/spdx30_tasks.py
- RFC-0004: https://github.com/space-grade-linux/TSC/pull/4
- GitHub releases API (the list includes drafts with push access): https://docs.github.com/en/rest/releases/releases
- gh release lookup by tag, cli/cli#15101: https://github.com/cli/cli/issues/15101 and
  https://github.com/cli/cli/blob/v2.106.0/pkg/cmd/release/shared/fetch.go
