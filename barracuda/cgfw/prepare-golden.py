#!/usr/bin/env python3
"""Prepare a "golden" Barracuda CloudGen Firewall qcow2 for vrnetlab.

One-time first-boot steps, automated so the image build is reproducible:
  1. boot the vendor qcow2 (as an overlay) on a qemu user-mode network that
     matches vrnetlab's non-passthrough mgmt: 10.0.0.0/24, host/gw 10.0.0.2,
     guest 10.0.0.15
  2. wait for the "Active Recovery Technology" (ART) menu (VGA only, detected
     by the blue background in a monitor screendump)
  3. ART -> Basic configuration: hostname / 10.0.0.15 / 255.255.255.0 / 10.0.0.2
  4. wait until sshd answers on 10.0.0.15:22
  5. do the forced first-login root password change over SSH (expect)
  6. verify login with the new password, power off
  7. flatten overlay -> compressed qcow2

Usage:
  prepare-golden.py BASE.qcow2 OUT.qcow2 [--password PW] [--hostname NAME] [--keep-workdir]

Needs: qemu-system-x86_64, qemu-img, expect, sshpass, pnmtopng (only for debug shots).
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

DEFAULT_PASSWORD = "ngf1r3wall"   # factory default, must be changed at first login
SSH_FWD_PORT = 22299              # host port forwarded to guest 10.0.0.15:22 during prep
SSHOPTS = ["-o", "StrictHostKeyChecking=no", "-o", "UserKnownHostsFile=/dev/null",
           "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=10"]


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


class Qemu:
    def __init__(self, workdir, disk):
        self.workdir = workdir
        self.disk = disk
        self.mon = os.path.join(workdir, "monitor.sock")
        self.pidfile = os.path.join(workdir, "qemu.pid")
        self.shotno = 0

    def start(self):
        cmd = [
            "qemu-system-x86_64", "-enable-kvm", "-machine", "pc", "-cpu", "host",
            "-smp", "2", "-m", "4096",
            "-drive", f"file={self.disk},if=virtio,format=qcow2",
            "-netdev", ("user,id=p00,net=10.0.0.0/24,host=10.0.0.2,dhcpstart=10.0.0.15,"
                        f"hostfwd=tcp:127.0.0.1:{SSH_FWD_PORT}-10.0.0.15:22"),
            "-device", "virtio-net-pci,netdev=p00",
            "-serial", "file:" + os.path.join(self.workdir, "serial.log"),
            "-monitor", f"unix:{self.mon},server,nowait",
            "-display", "none", "-daemonize", "-pidfile", self.pidfile,
        ]
        subprocess.run(cmd, check=True)
        log(f"qemu started, pid {open(self.pidfile).read().strip()}")

    def running(self):
        try:
            os.kill(int(open(self.pidfile).read().strip()), 0)
            return True
        except (OSError, ValueError):
            return False

    def hmp(self, *cmds):
        s = socket.socket(socket.AF_UNIX)
        s.connect(self.mon)
        s.settimeout(1)
        for c in cmds:
            s.sendall(c.encode() + b"\n")
            time.sleep(0.08)
        time.sleep(0.2)
        try:
            while s.recv(65536):
                pass
        except socket.timeout:
            pass
        s.close()

    def screen(self):
        """Return (width, height, rgb bytes) of the current VGA screen."""
        ppm = os.path.join(self.workdir, "screen.ppm")
        if os.path.exists(ppm):
            os.remove(ppm)
        self.hmp(f"screendump {ppm}")
        for _ in range(20):
            if os.path.exists(ppm) and os.path.getsize(ppm) > 100:
                break
            time.sleep(0.2)
        data = open(ppm, "rb").read()
        # P6\n<w> <h>\n<max>\n<rgb...>
        parts = data.split(b"\n", 3)
        w, h = map(int, parts[1].split())
        return w, h, parts[3]

    def shot(self, name):
        """Save a PNG screenshot for debugging."""
        self.shotno += 1
        ppm = os.path.join(self.workdir, "screen.ppm")
        self.screen()
        png = os.path.join(self.workdir, f"{self.shotno:02d}-{name}.png")
        with open(png, "wb") as f:
            subprocess.run(["pnmtopng", ppm], stdout=f, check=False)
        return png

    def keys(self, text):
        self.hmp(*[f"sendkey {keyname(c)}" for c in text])

    def key(self, *names):
        self.hmp(*[f"sendkey {n}" for n in names])


def keyname(ch):
    special = {" ": "spc", "-": "minus", ".": "dot", "/": "slash", "_": "shift-minus"}
    if ch in special:
        return special[ch]
    if ch.isalpha() and ch.isupper():
        return "shift-" + ch.lower()
    if ch.isalnum():
        return ch
    raise SystemExit(f"no key mapping for {ch!r} (keep hostname to [A-Za-z0-9.-_])")


def is_art_screen(q):
    """ART menu = blue background (VGA colour 0,0,0xAA) in the outer frame area."""
    w, h, rgb = q.screen()
    blue = 0
    samples = [(x, y) for x in (30, w // 2, w - 30) for y in (h // 2, h - 15)]
    for x, y in samples:
        r, g, b = rgb[(y * w + x) * 3:(y * w + x) * 3 + 3]
        if b > 120 and r < 60 and g < 60:
            blue += 1
    return blue >= len(samples) - 1


def ssh_banner():
    try:
        with socket.create_connection(("127.0.0.1", SSH_FWD_PORT), timeout=5) as s:
            s.settimeout(5)
            return s.recv(64).startswith(b"SSH-")
    except OSError:
        return False


def wait_for(cond, timeout, what, interval=5):
    log(f"waiting for {what} (max {timeout}s)")
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            log(f"{what}: ok")
            return True
        time.sleep(interval)
    return False


EXPECT_PWCHANGE = r"""
set timeout 60
lassign $argv port oldpw newpw
spawn ssh -p $port -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o PreferredAuthentications=keyboard-interactive,password root@127.0.0.1
expect {
  -nocase "password:" { send "$oldpw\r" }
  timeout { puts "\nEXPECT: no password prompt"; exit 2 }
}
expect {
  -nocase "current*password:" { send "$oldpw\r"; exp_continue }
  -nocase "new password:" { send "$newpw\r"; exp_continue }
  -nocase "retype new password:" { send "$newpw\r"; exp_continue }
  -nocase "successfully" { exp_continue }
  "root shell" { send "exit\r"; exp_continue }
  -nocase "BAD PASSWORD" { puts "\nEXPECT: password rejected by policy"; exit 3 }
  -nocase "denied" { puts "\nEXPECT: login denied"; exit 4 }
  eof { exit 0 }
  timeout { puts "\nEXPECT: timeout"; exit 5 }
}
"""


def ssh(password, command, check=True):
    return subprocess.run(["sshpass", "-p", password, "ssh", "-p", str(SSH_FWD_PORT), *SSHOPTS,
                           "root@127.0.0.1", command], capture_output=True, text=True, check=check)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("out")
    ap.add_argument("--password", default="Barra-cuda26")
    ap.add_argument("--hostname", default="barracuda")
    ap.add_argument("--keep-workdir", action="store_true")
    ap.add_argument("--leave-running", action="store_true",
                    help="stop after the password change and leave the VM running (debug)")
    a = ap.parse_args()

    base = os.path.abspath(a.base)
    out = os.path.abspath(a.out)
    workdir = tempfile.mkdtemp(prefix="bcfw-prep-", dir=os.path.dirname(out))
    overlay = os.path.join(workdir, "overlay.qcow2")
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b", base, overlay],
                   check=True)
    q = Qemu(workdir, overlay)
    ok = False
    try:
        q.start()

        if not wait_for(lambda: is_art_screen(q), 600, "ART menu on VGA console", 10):
            raise SystemExit(f"ART menu never showed up, see {q.shot('no-art')}")
        time.sleep(3)
        q.shot("art-menu")

        log("ART -> Basic configuration")
        q.key("ret")                      # Basic configuration (first entry, preselected)
        time.sleep(2)
        q.keys(a.hostname); q.key("tab")
        q.keys("10.0.0.15"); q.key("tab")
        q.keys("255.255.255.0"); q.key("tab")
        q.keys("10.0.0.2")
        time.sleep(1)
        q.shot("basic-config-form")
        q.key("tab"); q.key("ret")        # [ OK ]

        if not wait_for(ssh_banner, 300, "sshd on 10.0.0.15:22"):
            raise SystemExit(f"sshd never came up, see {q.shot('no-ssh')}")
        time.sleep(5)
        q.shot("after-activation")
        q.key("ret")                      # "Press Enter to continue"
        time.sleep(2)
        q.key("ret")                      # "Saved!" popup
        time.sleep(2)
        q.shot("art-saved")

        log("forced root password change over SSH")
        exp = os.path.join(workdir, "pwchange.exp")
        with open(exp, "w") as f:
            f.write(EXPECT_PWCHANGE)
        rc = subprocess.run(["expect", exp, str(SSH_FWD_PORT),
                             DEFAULT_PASSWORD, a.password]).returncode
        if rc != 0:
            raise SystemExit(f"password change failed (expect rc={rc})")

        r = ssh(a.password, "hostname; ip -br addr show eth0; /opt/phion/bin/boxinfo | grep -E '^(model|virt_type)='")
        log("login with new password OK:\n" + r.stdout.strip())

        # serial console on COM1 (ttyS0, 19200 8N1), the Barracuda way:
        #  - bootloader.conf SERIAL=0 -> GRUB + kernel "console=tty0 console=ttyS0,19200n8"
        #  - boxadm.conf SERIAL=y     -> ttyS0 in /etc/securetty + serial-getty@ttyS0 unmasked
        # editconf needs -S (config service session) outside cloud provisioning.
        log("enabling serial console (bootloader SERIAL=0, boxadm SERIAL=y)")
        r = ssh(a.password, " && ".join([
            "/opt/phion/bin/editconf -S -f boxother/bootloader.conf -p SERIAL -v 0",
            "cp /opt/phion/config/configroot/boxother/bootloader.conf /opt/phion/config/active/bootloader.conf",
            "/opt/phion/modules/box/boxother/bootloader/bin/activate >/dev/null 2>&1",
            "/opt/phion/bin/editconf -S -f boxadm.conf -p SERIAL -v y",
            "cp /opt/phion/config/configroot/boxadm.conf /opt/phion/config/active/boxadm.conf",
            "/opt/phion/modules/box/boxadm/bin/activate >/dev/null 2>&1",
            "grep -q 'console=ttyS0' /boot/loader/entries/*$(uname -r).conf",
            "systemctl is-enabled serial-getty@ttyS0",
        ]), check=False)
        if r.returncode != 0:
            raise SystemExit(f"serial console setup failed:\n{r.stdout}\n{r.stderr}")

        log("reboot to check the serial login prompt")
        serial = os.path.join(workdir, "serial.log")
        before = open(serial, "rb").read().count(b"login:")
        ssh(a.password, "systemctl reboot", check=False)
        if not wait_for(lambda: open(serial, "rb").read().count(b"login:") > before, 400,
                        "login: prompt on serial console"):
            raise SystemExit(f"no serial login prompt after reboot, see {serial}")
        if not wait_for(ssh_banner, 120, "sshd after reboot"):
            raise SystemExit("sshd not back after reboot")

        if a.leave_running:
            log(f"--leave-running: VM left up, ssh -p {SSH_FWD_PORT} root@127.0.0.1, "
                f"stop with: kill $(cat {q.pidfile})")
            q.pidfile_keep = True
            return

        log("powering off")
        ssh(a.password, "systemctl poweroff", check=False)
        if not wait_for(lambda: not q.running(), 300, "qemu to exit", 5):
            raise SystemExit("VM did not power off")

        log(f"writing {out}")
        subprocess.run(["qemu-img", "convert", "-c", "-O", "qcow2", overlay, out], check=True)
        subprocess.run(["qemu-img", "info", out], check=True)
        ok = True
    finally:
        if q.running() and not getattr(q, "pidfile_keep", False):
            subprocess.run(["kill", open(q.pidfile).read().strip()], check=False)
        if ok and not a.keep_workdir:
            shutil.rmtree(workdir)
        else:
            log(f"workdir kept: {workdir}")


if __name__ == "__main__":
    sys.exit(main())
