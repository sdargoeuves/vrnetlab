# Barracuda CloudGen Firewall (CGFW)

vrnetlab platform for the Barracuda CloudGen Firewall KVM image (tested with
10.0.1-0153, model VF1000).

## Building the image

The vendor image can't be used as is: it boots into a VGA-only "Active Recovery
Technology" (ART) menu and forces a root password change at first login. A
one-time, unattended preparation step turns it into a vrnetlab-ready qcow2.

1. Extract the disk from the vendor installer (`install.GWAY-*.kvm.sh` is a
   shell script with a gzipped tar appended after the `__end_of_script__` line):

   ```bash
   SH=install.GWAY-10.0.1-0153-VFxxx.kvm.sh
   START=$(( $(sed -n '/^__end_of_script__$/ {=;q}' "$SH") + 1 ))
   mkdir extracted
   tail -n +$START "$SH" | zcat | tar -x --no-same-owner -C extracted
   qemu-img convert -c -O qcow2 extracted/GWAY-*.img vendor.qcow2
   ```

2. Prepare it (about 4 minutes; needs `qemu-system-x86_64` with KVM, `qemu-img`,
   `expect`, `sshpass`):

   ```bash
   ./prepare-golden.py vendor.qcow2 barracuda_ngfw-10.0.1-0153.qcow2
   ```

   This boots the image on a qemu user network matching vrnetlab (10.0.0.0/24)
   and:
   - fills in ART "Basic configuration": eth0 10.0.0.15/24, gateway 10.0.0.2
     (the screen is detected from QEMU `screendump`s, keys are sent with `sendkey`)
   - changes the root password from the factory default `ngf1r3wall` to
     `Barra-cuda26` (`--password` to choose another one)
   - enables the serial console the Barracuda way: `bootloader.conf SERIAL=0`
     (GRUB + kernel `console=ttyS0,19200n8`) and `boxadm.conf SERIAL=y`
     (serial getty + securetty)
   - reboots to check the serial login prompt, powers off, writes a compressed qcow2

3. Build:

   ```bash
   cp barracuda_ngfw-10.0.1-0153.qcow2 .   # file name must match barracuda_ngfw-*.qcow2
   make
   # -> vrnetlab/barracuda_cgfw:10.0.1-0153
   ```

## What happens at boot

On each start, `launch.py` waits for `login:` on the serial console, logs in as
root and applies the node settings through the config service
(`editconf -S -f boxnet.conf`), then activates the network with the same
sequence as Barracuda's `/opt/phion/bin/cloud-setmip`:

- hostname
- management IP:
  - **host-forwarded** (default): keeps 10.0.0.15/24 gw 10.0.0.2; vrnetlab
    forwards tcp/22, udp/161, tcp/443, tcp/807 (NGAdmin) and tcp/8443
  - **passthrough** (`CLAB_MGMT_PASSTHROUGH=true`): eth0 gets the containerlab
    management IP and gateway
  - `CLAB_MGMT_DHCP` is not supported (logs a warning, keeps the static IP)

Startup takes about 65 seconds.

Notes:

- The config service starts after the serial login prompt does. Each `editconf -S`
  put is retried until the value appears in `configroot/boxnet.conf`
  (`PUT-OK` / `PUT-FAIL` lines in `docker logs`).
- Credentials: **root / Barra-cuda26** (or `BCFW_ROOT_PASSWORD` if the image was
  prepared with another password). The `--username/--password` passed by
  containerlab are ignored for the console login; the box has no other user.
- The default route is installed in the `default` routing table, not `main`
  (`ip route show table all`).
- Data interfaces (eth1+): vrnetlab only adds NICs for connected links. `launch.py`
  raises the NIC driver's interface count (`10dynmod`, 1 by default) to the number of
  `ethX` in the guest, so they can be used in the box config (`NICS-SET n` in
  `docker logs`). They are not configured (no IPs).

## Licensing

The image is unlicensed (evaluation demo mode). Apply the license after
deployment. The box host ID is the eth0 MAC (`boxinfo` → `hostid=MAC-...`), so
pin the management MAC per node to keep a license valid across redeploys:

```yaml
env:
  CLAB_MGMT_MAC: "0c:00:00:00:00:01"
```

## Test topology

```yaml
name: bcfw
topology:
  nodes:
    fw-fwd:
      kind: generic_vm
      image: vrnetlab/barracuda_cgfw:10.0.1-0153
    fw-pt:
      kind: generic_vm
      image: vrnetlab/barracuda_cgfw:10.0.1-0153
      env:
        CLAB_MGMT_PASSTHROUGH: "true"
  links:
    - endpoints: ["fw-fwd:eth1", "fw-pt:eth1"]
```
