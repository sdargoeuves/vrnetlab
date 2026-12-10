# Windows Server (Evaluation) for vrnetlab

A containerlab `generic_vm` image of Windows Server 2022 (Desktop Experience by
default), installed unattended from Microsoft's **Evaluation** ISO. Meant for lab
helper nodes, e.g. a jump box running a firewall management GUI over RDP.

> The image contains an evaluation copy of Windows. Keep it local: don't push it to
> a registry and don't share it.

## Build

Nothing to download by hand, no account, no product key. Two commands, run in this folder
(`microsoft/windows`):

```bash
make golden     # step 1, once: ~5 GB download, then ~20 min unattended Windows install
make            # step 2: the docker image vrnetlab/microsoft_windows:2022, a few minutes
```

Then use `vrnetlab/microsoft_windows:2022` in a lab (see [Run](#run)).

| Command | What it does | Result | When |
| --- | --- | --- | --- |
| `make golden` | 1. downloads the Windows Server 2022 Evaluation ISO from Microsoft's Evaluation Center (`download-iso.py`, skipped if the file is already there) 2. installs Windows from it in a VM, no interaction (`prepare-golden.py`) | `windows-server-2022-eval.iso` (can be deleted afterwards) and `windows-server-2022.qcow2` (the installed disk, ~5 GB) | once, then again when the evaluation gets close to expiry (see [Evaluation period](#evaluation-period)) |
| `make` | wraps `windows-server-2022.qcow2` into a docker image | `vrnetlab/microsoft_windows:2022` | after `make golden`, or after changing files in `docker/` |

Both can simply be run again: an existing ISO is not downloaded twice, and `make golden`
rebuilds the disk from scratch.

Needs on the host: `/dev/kvm`, `qemu-system-x86_64`, `qemu-img`, `genisoimage`, docker,
internet access. No sudo.

**Options** (all optional, add them after `make golden`):

| Option | Example | Effect |
| --- | --- | --- |
| `WIN_ISO=` | `make golden WIN_ISO=~/Downloads/server2022.iso` | use an ISO you already have, no download |
| `WIN_LANG=` | `make golden WIN_LANG=fr-fr` | ISO language (default `en-us`; also de-de, es-es, it-it, ja-jp, ru-ru, zh-cn) |
| `WIN_MODE=core` | `make golden WIN_MODE=core` | Server Core (no desktop) -> `windows-server-2022-core.qcow2` (untested) |

`./download-iso.py --print-url` only shows the download link Microsoft currently offers.
To watch the install screen, run the second step by hand with
`./prepare-golden.py windows-server-2022-eval.iso windows-server-2022.qcow2 --vnc 127.0.0.1:71`
and open a VNC viewer on port 5971. Progress lines (`VRNETLAB: ...`) are printed either way.

What the golden image contains (`prepare-golden.py`):

- Windows Server 2022 Datacenter Evaluation, BIOS boot, AHCI disk, e1000e NIC
  (inbox drivers, no virtio-win)
- local admin `clab` / `clab@123`, and the same password for `Administrator`
  (change with `--user` / `--password`); no auto-logon
- RDP enabled, firewall open for RDP, ICMP echo and SSH on all profiles
- OpenSSH Server, best effort: on 2022 it is downloaded from Windows Update during
  the build; if that fails the build continues without SSH (see the build log)
- one online activation attempt (`slmgr /ato`) and its result in the build log
- Windows Update off, timezone UTC, Server Manager not opened at logon

## Run

With containerlab (`win.clab.yml`):

```yaml
name: win
topology:
  nodes:
    win1:
      kind: generic_vm
      image: vrnetlab/microsoft_windows:2022
      ports:                             # optional: reach it via the host's IP too
        - "3389:3389/tcp"                # RDP
        - "8006:8006/tcp"                # web console
      binds:
        - win-files:/extras:ro           # optional, see "Files"
```

```bash
containerlab deploy      # finds win.clab.yml in the current folder; ready about a minute later
containerlab destroy
```

With netlab, the same node goes under `clab:` (netlab passes it to containerlab);
`device: none` because netlab has no Windows device type and leaves the node unconfigured:

```yaml
nodes:
  win1:
    device: none
    image: vrnetlab/microsoft_windows:2022
    clab:
      kind: generic_vm
      ports: ["3389:3389/tcp", "8006:8006/tcp"]
      binds:
        - win-files:/extras:ro
```

- **Mgmt is host-forwarded only.** Windows gets 10.0.0.15 by DHCP from qemu's
  user-mode network; the container's mgmt IP forwards TCP 3389 (RDP) and 22 (SSH)
  to it. Traffic from Windows to the lab mgmt network is NATed behind the container's
  mgmt IP. `CLAB_MGMT_PASSTHROUGH=true` is ignored with a warning.
- Log in with the credentials baked into the golden image (`clab` / `clab@123`).
  The `--username`/`--password` passed by containerlab are not applied, nor is the
  node name (the Windows computer name stays `vrnetlab-win`).
- **Web console** (like dockur/windows): `http://<container mgmt IP>:8006` shows the VM
  screen in a browser (noVNC). qemu exports the display over VNC on the container's
  loopback only (`127.0.0.1:5900`); `websockify` serves noVNC on 8006 and proxies to it.
  A USB tablet keeps the pointer in sync. Publish it on the host with
  `ports: ["8006:8006/tcp"]` (as for 3389). RDP is unchanged; both can be used at
  the same time. `WEB_CONSOLE=false` (env) disables it. Ctrl+Alt+Del: noVNC side menu.
- Ready = the RDP listener answers (checked from inside the container), typically a
  minute after start.
- Data interfaces (eth1+) appear as extra Ethernet adapters left at Windows defaults.
- Defaults: 8 GB RAM, 2 vCPU; override with `QEMU_MEMORY` / `QEMU_SMP`.
- Every container starts from a fresh overlay of the golden image: changes made in
  Windows are lost when the container is destroyed (`containerlab destroy`).

### Files (`/extras`)

To get files from the host into Windows (installers, scripts, ...): put them in a folder
on the host and mount that folder at `/extras`. Windows then sees them on a CD drive,
`D:` labelled `EXTRAS`.

Example: a `win-files` folder next to the topology file, with a text file in it.

```text
my-lab/
├── win.clab.yml
└── win-files/
    └── hello.txt
```

1. In the lab folder, create the folder and put the files in it:

   ```bash
   cd my-lab
   mkdir win-files
   echo "hello from the host" > win-files/hello.txt
   ```

2. In the topology, mount it at `/extras` (left: the folder, relative to the topology
   file; right: always `/extras`; `:ro` = read-only). For netlab, the same line goes
   under `clab: binds:` (see [Run](#run)).

   ```yaml
   topology:
     nodes:
       win1:
         kind: generic_vm
         image: vrnetlab/microsoft_windows:2022
         binds:
           - win-files:/extras:ro
   ```

3. Deploy, log in to Windows: File Explorer > This PC > `EXTRAS (D:)` shows
   `hello.txt`. Installers (`.exe`, `.msi`) work the same way: run them from `D:`.

Good to know:

- It is a CD: read-only, and Windows can't save anything back to the host.
- Copied when the node starts: files added to the host folder later only appear after
  the next redeploy (destroy + deploy).
- No `/extras` mount, or an empty folder: no `D:` drive, nothing else changes.
- Behind the scenes, `launch.py` packs the folder into an ISO (`genisoimage`) at container
  start and attaches it to the VM as a CD-ROM.

## Evaluation period

Microsoft: the evaluation runs 180 days and must activate online within the first
10 days, otherwise it shuts down automatically. Nodes reach the internet through the
NAT path above if the host does. Check the state inside Windows with `slmgr /dlv`, and
rebuild the golden image when it gets close to expiry (about every 6 months). Re-arming
cloned eval images is deliberately not automated (licensing).

## Credits

Approach inspired by
[Unaware-Kerbin/windows-server-clab](https://github.com/Unaware-Kerbin/windows-server-clab)
(install Windows once into a disk image, then boot copies of it: ready in a minute) and
[dockur/windows](https://github.com/dockur/windows) (Evaluation ISO download, browser
console). dockur's code is not used: it installs Windows at every fresh container start
(15-30 min), which is too slow for labs that are torn down and redeployed.
