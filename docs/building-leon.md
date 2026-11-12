# LEON — Building Guide

## Overview

This documents building a Space Grade Linux (meta-sgl) image for Frontgrade
Gaisler **LEON** processors, a fault-tolerant SPARC V8 family widely used in
flight hardware. Two SoCs are supported:

| Configuration | Machine | SoC | Core |
| --- | --- | --- | --- |
| `sgl-wrynose-leon-gr740.yml` | `leon-gr740` | GR740 | LEON4 |
| `sgl-wrynose-leon-gr765.yml` | `leon-gr765` | GR765 | LEON5 |

Both images include the kernel modules, among them the GRLIB drivers, and the
GRLIB userspace tools (`grlib-user`). Everything below applies to both —
substitute the machine name where it appears.

The BSP comes from the **meta-gaisler** repository, which holds the common
layer and both BSP layers. Two of them are used here:

- **meta-gaisler-core** — shared Gaisler support: the `linux-gaisler` 6.18
  kernel, console configuration and the GRLIB driver-package integration
  used by both the LEON and NOEL-V families.
- **meta-leon** — the LEON BSP: SPARC tunes, LEON machines and their kernel
  configuration.

## Step 1: Build Space Grade Linux

Follow the [meta-sgl building guide](https://github.com/space-grade-linux/meta-sgl/blob/main/docs/building.md)
with the machine target you want:

```bash
python3 -m venv venv
source venv/bin/activate
pip3 install kas

git clone https://github.com/space-grade-linux/meta-sgl
mkdir $PROJECT_DIR
KAS_WORK_DIR=$PROJECT_DIR kas build meta-sgl/kas/sgl-wrynose-leon-gr740.yml
```

This produces, under `$PROJECT_DIR/build/tmp/deploy/images/leon-gr740/`:

- `core-image-minimal-initramfs-leon-gr740.ram` — the RAM image to load with GRMON
- `core-image-minimal-leon-gr740.rootfs.cpio.gz` and `.tar.zst` — the root
  filesystem
- `vmlinux-initramfs-leon-gr740.bin` — the kernel ELF with the root
  filesystem bundled (`KERNEL_IMAGETYPE` is `vmlinux` on LEON)

The configuration bundles `core-image-minimal` into the kernel as its
initramfs, so the whole system boots from RAM with no root device.
`meta-leon`'s `linux-ramimage`, built as a target of its own, then wraps that
kernel with `mklinuximg`: a small loader that builds a device tree from AMBA
plug-and-play before entering the kernel. GRMON and TSIM load the result
directly.

## Step 2: Boot

Load the image with GRMON over the board's debug link, for example
`-eth <ip>` for Ethernet. Linux needs `-nb`, so that GRMON does not stop on
the error traps Linux handles itself:

```
grmon -u -nb <debug link>
grmon> load core-image-minimal-initramfs-leon-gr740.ram
grmon> run
```

The console is the APBUART's `ttyS0` at 115200 baud, from the kernel command
line `linux-ramimage` builds into the image, and the login prompt follows it.
