# Building Space Grade Linux on Apple Silicon

<!-- SPDX-License-Identifier: CC-BY-4.0 -->

This guide documents a tested approach to building and running the full Space ROS Jazzy World configuration on an Apple Silicon Mac.

The goal is to help developers working with limited hardware resources avoid some of the challenges encountered during the initial build, including missing dependencies, memory limitations, and interrupted compilation.

## Tested environment

| Component | Configuration |
|---|---|
| Host computer | MacBook Pro M1 |
| Host memory | 16 GB |
| Virtualization | UTM |
| Development operating system | Ubuntu ARM64 |
| Virtual CPUs | 4 |
| Available VM memory | 7.2 GiB |
| Swap allocation | 12 GiB |
| Build environment | Debian Bookworm container |
| Container engine | Podman |
| Build tool | kas 5.1 |
| Yocto release | Scarthgap |
| Target architecture | qemuarm64 |
| Space ROS release | Jazzy 2026.04 World |
| Tested meta-sgl revision | f5a226c |

This configuration was successfully built and booted in QEMU. It represents one tested development environment, rather than a minimum hardware requirement.

## Preparing the build environment

Create an ARM64 Ubuntu virtual machine using UTM.

For this build, four virtual CPUs and approximately 8 GiB of virtual machine memory were allocated.

The virtual machine had a 148 GiB root filesystem. Allow additional disk space for downloaded sources, compilation artifacts, build caches and swap.

Inside Ubuntu, install the required development tools:

```bash
sudo apt update
sudo apt install git kas podman tmux
```

Create a project directory and clone the official repository:

```bash
mkdir -p ~/Projects/SpaceGradeLinux
cd ~/Projects/SpaceGradeLinux
git clone https://github.com/space-grade-linux/meta-sgl.git
cd meta-sgl
```

To reproduce the tested repository revision:

```bash
git checkout --detach f5a226c
```

## Preparing the build container

A Debian Bookworm container was used to provide a consistent Linux build environment.

During the initial build, BitBake reported that the gfortran host dependency was missing. Installing gfortran inside the build container resolved this failure.

Create a custom kas container:

```bash
podman build -t localhost/sgl-kas:5.1 -f - . <<'EOF'
FROM ghcr.io/siemens/kas/kas:5.1-debian-bookworm
USER root
RUN apt-get update && apt-get install -y gfortran
USER builder
EOF
```

Create the image tag expected by kas-container:

```bash
podman tag localhost/sgl-kas:5.1 localhost/sgl-kas:5.1-debian-bookworm
```

Verify that the Fortran compiler is available:

```bash
podman run --rm --entrypoint gfortran \
  localhost/sgl-kas:5.1-debian-bookworm --version
```

The missing host dependency is also discussed in
[meta-ros issue #1723](https://github.com/ros/meta-ros/issues/1723).

## Managing memory during compilation

One of the challenges encountered during this build was managing memory on a machine with limited physical resources.

The initial configuration used two BitBake threads and two parallel compilation jobs.

During OpenCV compilation, Ubuntu ran out of memory and terminated the C++ compiler.

The following command helped identify the cause:

```bash
sudo journalctl -k --no-pager | grep -Ei 'oom-kill|out of memory'
```

The kernel logs confirmed that the out-of-memory killer had terminated the cc1plus compiler process.

Two changes were made:

- Increasing total swap allocation from 4 GiB to 12 GiB.
- Reducing BitBake and compilation parallelism.

### Checking available resources

Before making any changes, inspect the available memory, swap and disk space:

```bash
free -h
swapon --show
df -h /
```

### Increasing swap

On the tested Ubuntu system, an additional 8 GiB swap file was created.

Only perform these steps if sufficient disk space is available and the additional swap file does not already exist.

```bash
sudo fallocate -l 8G /swap-extra.img
sudo chmod 600 /swap-extra.img
sudo mkswap /swap-extra.img
sudo swapon /swap-extra.img
```

Verify that the additional swap is active:

```bash
swapon --show
free -h
```

To make the additional swap available after restarting Ubuntu, add the following entry to `/etc/fstab` if it does not already exist:

```text
/swap-extra.img none swap sw 0 0
```

Swap provides additional virtual memory but is considerably slower than physical RAM.

### Limiting compilation parallelism

Create a file named `local-m1.yml` in the root of the meta-sgl repository.

Add the following configuration:

```yaml
header:
  version: 16

local_conf_header:
  m1_resources: |
    BB_NUMBER_THREADS = "1"
    PARALLEL_MAKE = "-j1"
    BB_DISKMON_DIRS = "STOPTASKS,${TMPDIR},15G,100K"
```

The purpose of each setting is:

| Setting | Purpose |
|---|---|
| BB_NUMBER_THREADS | Limits simultaneous BitBake tasks. |
| PARALLEL_MAKE | Limits parallel compilation jobs for recipes that honor this setting. |
| BB_DISKMON_DIRS | Stops scheduling new tasks when the configured storage or inode threshold is reached. |

This configuration prioritizes stability over compilation speed.

These settings are specific to the tested resource-constrained environment and are not intended as universal hardware requirements.

### Reducing unnecessary background services

Additional memory was recovered by temporarily stopping unused server applications running inside Ubuntu.

Before stopping any services, verify that they are not required by other applications or development projects.

Podman and SSH remained available throughout the build.

## Building Space ROS World

The full Space ROS Jazzy World configuration was selected rather than the smaller Core configuration.

Start a persistent terminal session:

```bash
tmux new -s sgl-build
```

Using tmux allows compilation to continue if the SSH connection is disconnected.

Inside the tmux session, configure the build environment:

```bash
export KAS_CONTAINER_ENGINE=podman
export KAS_CONTAINER_IMAGE_DISTRO=debian-bookworm
export KAS_CONTAINER_IMAGE=localhost/sgl-kas:5.1
export KAS_WORK_DIR="$HOME/Projects/SpaceGradeLinux"
```

From the root of the meta-sgl repository, execute the build:

```bash
kas-container build kas/sgl-scarthgap-spaceros-jazzy-2026.04-qemuarm64.yml:local-m1.yml
```

The initial build can take a considerable amount of time on hardware with limited resources.

During this build, some individual components, including Clang, required several hours to compile.

### Monitoring compilation

From a second Ubuntu terminal, monitor memory and disk usage:

```bash
watch -n 10 'free -h; df -h /'
```

To inspect the compilation output without interrupting it:

```bash
tmux capture-pane -t sgl-build -p | tail -15
```

## Recovering from an interrupted build

One of the more useful things discovered during this process was that an interrupted build did not require starting over completely.

After resolving the memory failure, the same build command was executed again. BitBake was able to reuse previously completed build tasks.

Preserve the following when restarting compilation:

- The build directory.
- Downloaded source files.
- The shared-state cache.
- The local build configuration.

If the computer needs to be shut down, stop compilation gracefully using Ctrl+C and allow BitBake to return to the command prompt before shutting down Ubuntu.

After restarting the virtual machine, restore the build environment variables and execute the same kas-container build command.

In the tested build, 10,056 tasks did not need to be rerun.

## Verifying the generated image

After compilation completes, inspect the generated ARM64 image files:

```bash
ls -lh "$KAS_WORK_DIR/build/tmp-glibc/deploy/images/qemuarm64/"
```

The completed build produced a Linux kernel image, an EXT4 root filesystem, a package manifest and additional deployment artifacts.

Although the image filename contains `core-image-minimal`, the installed package manifest can be used to verify that the World configuration is present.

```bash
grep 'packagegroup-spaceros-jazzy-world' \
  "$KAS_WORK_DIR/build/tmp-glibc/deploy/images/qemuarm64/core-image-minimal-qemuarm64.rootfs.manifest"
```

The tested image contained the Space ROS World package group.

## Booting Space Grade Linux

Launch the generated operating system using QEMU:

```bash
kas-container shell kas/sgl-scarthgap-spaceros-jazzy-2026.04-qemuarm64.yml:local-m1.yml -c "runqemu qemuarm64 nographic slirp snapshot"
```

The nographic option allows the operating system to run directly inside the terminal without requiring a graphical display.

Snapshot mode protects the original root filesystem image from persistent changes during testing.

At the login prompt, enter:

```text
root
```

The tested image allowed root login without a password.

Verify the operating system, kernel architecture and Python installation:

```bash
cat /etc/os-release
uname -a
python3 --version
```

## Initializing Space ROS

After successfully booting Space Grade Linux, the installed Space ROS executables were not immediately available through the shell.

The Space ROS installation was located at:

```text
/opt/ros/spaceros/
```

In the tested image, the ROS environment was not initialized automatically at login.

The following environment variables were configured manually:

```bash
export PATH=/opt/ros/spaceros/bin:$PATH
export LD_LIBRARY_PATH=/opt/ros/spaceros/lib
export PYTHONPATH=/opt/ros/spaceros/lib/python3.12/site-packages
export AMENT_PREFIX_PATH=/opt/ros/spaceros
export ROS_DISTRO=spaceros
export ROS_VERSION=2
export ROS_PYTHON_VERSION=3
```

These settings were sufficient for the command-line and Python node tests described below.

They apply only to the current shell session and are documented here as a tested workaround, rather than a permanent upstream configuration change.

### Verifying the ROS command-line interface

```bash
ros2 --help
```

Count the available ROS packages:

```bash
ros2 pkg list | wc -l
```

The tested installation discovered 366 ROS packages.

### Verifying Python support

```bash
python3 -c "import rclpy; print('Space ROS Python is working')"
```

### Verifying available demonstrations

```bash
ros2 pkg list | grep demo
```

The following demonstration packages were discovered:

- canadarm_demo
- curiosity_rover_demo

Their full simulation environments were not tested.

## Testing a Python robotics node

To go beyond confirming that the software was installed, a basic Python robotics node was created and executed.

Start Python:

```bash
python3
```

Enter the following Python code:

```python
import rclpy

rclpy.init()

node = rclpy.create_node("first_space_node")

node.get_logger().info("Hello from Space Grade Linux")

node.destroy_node()
rclpy.shutdown()
```

The node successfully initialized and produced the following logging message:

```text
[INFO] [first_space_node]: Hello from Space Grade Linux
```

This verified that the Python ROS library could initialize the runtime, create a node, produce a log message and shut down.

## Verified results

| Test | Result |
|---|---|
| Build tasks | 18,236 successful |
| Tasks not requiring a rerun | 10,056 |
| Failed build tasks | 0 |
| Operating system | Space Grade Linux 0.1 (Wone) |
| Linux kernel | 6.6.147 |
| Architecture | aarch64 |
| Root filesystem | Approximately 1.7 GiB |
| Python | 3.12.13 |
| Discoverable ROS packages | 366 |
| Space ROS World package group | Verified |
| OpenCV | 4.9.0 |
| QEMU boot | Successful |
| ROS command-line interface | Successful |
| Python robotics node | Successful |

## Known limitations

- Some development packages produced TMPDIR build-path QA warnings.
- The Space ROS environment required manual initialization.
- Publisher and subscriber communication was not independently tested.
- The Canadarm and Curiosity Rover demonstration packages were present, but full simulations were not tested.
- The default QEMU guest had approximately 227 MiB of usable RAM.
- The results represent one tested Apple Silicon configuration rather than a general hardware compatibility guarantee.

## Related documentation

- [Building Space Grade Linux](building.md)
- [Contributing to Space Grade Linux](contribute.md)
