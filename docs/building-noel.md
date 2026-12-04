# NOEL-V — Building Guide

## Overview

This documents building a Space Grade Linux (meta-sgl) image for the NOEL-V
cores of the Frontgrade Gaisler **GR765** SoC. NOEL-V is a fault-tolerant
RISC-V processor.

| Configuration | Machine | Target |
| --- | --- | --- |
| `sgl-wrynose-noelv-gr765.yml` | `noelv-gr765` | the NOEL-V cores of the GR765 SoC |

The image includes the kernel modules, among them the GRLIB drivers, and the
GRLIB userspace tools (`grlib-user`). The userspace is built for `rv64imafdc`
with the Zba, Zbb, Zbc, Zbs, Zcb, Zfa, Zfbfmin, Zfh, Zicbom, Zicond and Zkn
extensions, so the image also runs on 64-bit NOEL-V designs in FPGAs that
have these extensions, with the device tree of the design.

The BSP comes from the **meta-gaisler** repository, which holds the common
layer and both BSP layers. Two of them are used here:

- **meta-gaisler-core** — shared Gaisler support: the `linux-gaisler` 6.18
  kernel, console configuration and the GRLIB driver-package integration
  used by both the NOEL-V and LEON families.
- **meta-noel** — the NOEL-V BSP: the NOEL-V machines, their kernel
  configuration and the OpenSBI configuration.

## Step 1: Build Space Grade Linux

Follow the [meta-sgl building guide](https://github.com/space-grade-linux/meta-sgl/blob/main/docs/building.md):

```bash
python3 -m venv venv
source venv/bin/activate
pip3 install kas

git clone https://github.com/space-grade-linux/meta-sgl
mkdir $PROJECT_DIR
KAS_WORK_DIR=$PROJECT_DIR kas build meta-sgl/kas/sgl-wrynose-noelv-gr765.yml
```

This produces, under `$PROJECT_DIR/build/tmp/deploy/images/noelv-gr765/`:

- `fw_payload.elf` / `fw_payload.bin` — OpenSBI with the kernel as its payload
- `Image-initramfs-noelv-gr765.bin` — the kernel with the root filesystem
  bundled
- `core-image-minimal-noelv-gr765.rootfs.cpio.gz` and `.tar.zst` — the root
  filesystem

The configuration bundles `core-image-minimal` into the kernel as its
initramfs, so the whole system boots from RAM with no root device, and builds
OpenSBI as a target of its own, since the image does not depend on it.

## Step 2: Boot

NOEL-V designs are loaded over the GRMON debug link, for example `-eth <ip>`
for Ethernet, with the device tree of the design. Linux needs `-nswb`, so
that GRMON does not stop on the software breakpoints (`ebreak`) Linux handles
itself:

```
grmon -u -nswb <debug link>
grmon> dtb <design>.dtb
grmon> load fw_payload.elf
grmon> run
```

The console is the one the device tree's `bootargs` names, for example
`console=ttyGR0,115200` for an APBUART, and the login prompt follows it.
