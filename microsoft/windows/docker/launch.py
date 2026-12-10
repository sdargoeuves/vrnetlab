#!/usr/bin/env python3

import datetime
import logging
import os
import signal
import socket
import subprocess
import sys
import time

import vrnetlab


def handle_SIGCHLD(signal, frame):
    os.waitpid(-1, os.WNOHANG)


def handle_SIGTERM(signal, frame):
    sys.exit(0)


signal.signal(signal.SIGINT, handle_SIGTERM)
signal.signal(signal.SIGTERM, handle_SIGTERM)
signal.signal(signal.SIGCHLD, handle_SIGCHLD)

TRACE_LEVEL_NUM = 9
logging.addLevelName(TRACE_LEVEL_NUM, "TRACE")


def trace(self, message, *args, **kws):
    # Yes, logger takes its '*args' as 'args'.
    if self.isEnabledFor(TRACE_LEVEL_NUM):
        self._log(TRACE_LEVEL_NUM, message, args, **kws)


logging.Logger.trace = trace

# Files bind-mounted here are offered to Windows as a CD-ROM (drive D:)
EXTRAS_DIR = "/extras"
EXTRAS_ISO = "/extras.iso"

# RDP X.224 Connection Request with an RDP negotiation request (TLS | CredSSP).
# Any TPKT answer (03 00 ...) means the RDP listener inside Windows is up.
RDP_X224_CR = bytes.fromhex("030000130ee000000000000100080003000000")
RDP_PORT = 3389

# Web console: qemu VNC display on the container's loopback, served by noVNC/websockify.
# Set WEB_CONSOLE=false to disable it (RDP is unaffected either way).
WEB_PORT = 8006
VNC_DISPLAY = 0  # -> 127.0.0.1:5900


def rdp_ready(host="127.0.0.1", port=RDP_PORT, timeout=3):
    """True if an RDP server answers through the qemu hostfwd on port 3389.

    qemu's user-mode hostfwd accepts the TCP connection even when nothing
    listens in the guest (it then closes it), so a TCP connect alone is not
    enough: send a connection request and wait for the TPKT reply.
    """
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(RDP_X224_CR)
            return s.recv(64)[:2] == b"\x03\x00"
    except OSError:
        return False


class Windows_vm(vrnetlab.VM):
    """Windows Server (Evaluation) built by prepare-golden.py.

    * mgmt: host-forwarded only. Windows takes 10.0.0.15 by DHCP from qemu's
      user-mode network; RDP (3389) and SSH (22) are forwarded from the
      container's mgmt IP. Outbound traffic is NATed behind that IP.
    * credentials are baked into the image (default clab / clab@123); the
      --username/--password passed by containerlab are not applied.
    * nothing is configured inside Windows at runtime; "ready" means the RDP
      listener answers.
    """

    def __init__(self, hostname, username, password, nics, conn_mode):
        disk_image = None
        for entry in sorted(os.listdir("/")):
            if entry.endswith(".qcow2") and "overlay" not in entry:
                disk_image = "/" + entry
                break
        if disk_image is None:
            raise FileNotFoundError("no Windows qcow2 found in /")

        super().__init__(
            username,
            password,
            disk_image=disk_image,
            ram=8192,
            smp="2",
            driveif="none",
        )
        self.hostname = hostname
        self.num_nics = nics
        self.conn_mode = conn_mode
        # e1000e and AHCI have inbox Windows drivers (virtio would need virtio-win)
        self.nic_type = "e1000e"
        self.mgmt_tcp_ports = [RDP_PORT]
        self._use_ahci_disk()
        self._attach_extras()
        self._web_console()

    def _use_ahci_disk(self):
        """Attach the overlay to an ICH9 AHCI controller, as during the install."""
        for i, arg in enumerate(self.qemu_args):
            if arg == "-drive" and self.qemu_args[i + 1].startswith("if=none,file="):
                filename = self.qemu_args[i + 1].split("file=", 1)[1]
                self.qemu_args[i + 1] = (
                    f"if=none,id=windisk,file={filename},format=qcow2,discard=unmap"
                )
                self.qemu_args.extend(
                    [
                        "-device",
                        "ich9-ahci,id=ahci",
                        "-device",
                        "ide-hd,drive=windisk,bus=ahci.0,bootindex=0",
                    ]
                )
                return
        raise RuntimeError("Windows disk not found in the qemu arguments")

    def _attach_extras(self):
        """Offer the files bind-mounted at /extras to Windows as a CD-ROM."""
        if not os.path.isdir(EXTRAS_DIR) or not os.listdir(EXTRAS_DIR):
            return
        subprocess.run(
            [
                "genisoimage",
                "-quiet",
                "-J",
                "-joliet-long",
                "-r",
                "-iso-level",
                "3",
                "-udf",
                "-V",
                "EXTRAS",
                "-o",
                EXTRAS_ISO,
                EXTRAS_DIR,
            ],
            check=True,
        )
        self.qemu_args.extend(
            [
                "-drive",
                f"if=none,id=extras,media=cdrom,readonly=on,file={EXTRAS_ISO}",
                "-device",
                "ide-cd,drive=extras,bus=ahci.1",
            ]
        )
        self.logger.info(
            "%s attached as CD-ROM 'EXTRAS': %s",
            EXTRAS_DIR,
            ", ".join(sorted(os.listdir(EXTRAS_DIR))),
        )

    def _web_console(self):
        """Browser access to the VM screen (like dockur/windows), next to RDP.

        qemu exports its VGA display over VNC on the container's loopback only;
        websockify serves the noVNC web client on WEB_PORT and proxies to it.
        A USB tablet keeps the browser and Windows mouse pointers in sync.
        """
        if os.environ.get("WEB_CONSOLE", "true").lower() in ("false", "0", "no"):
            self.logger.info("web console disabled (WEB_CONSOLE=false)")
            return
        self.qemu_args.extend(
            ["-vnc", f"127.0.0.1:{VNC_DISPLAY}", "-usb", "-device", "usb-tablet"]
        )
        subprocess.Popen(
            [
                "websockify",
                "--web",
                "/usr/share/novnc",
                str(WEB_PORT),
                f"127.0.0.1:{5900 + VNC_DISPLAY}",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.logger.info("web console (noVNC) on port %d", WEB_PORT)

    def bootstrap_spin(self):
        """Called in a loop until self.running; wait for the RDP listener."""
        if self.spins == 0:
            self.logger.info("waiting for Windows to boot and RDP to answer")
        if self.spins > 720:
            # ~1 hour without RDP -> restart the VM
            self.logger.warning("RDP never came up, restarting the VM")
            self.stop()
            self.start()
            return

        time.sleep(5)
        if rdp_ready():
            self.running = True
            self.logger.info(
                "RDP is up. Startup complete in: %s",
                datetime.datetime.now() - self.start_time,
            )
            return

        self.spins += 1
        if self.spins % 12 == 0:
            self.logger.debug("still waiting for RDP (%d min)", self.spins // 12)


class Windows(vrnetlab.VR):
    def __init__(self, hostname, username, password, nics, conn_mode):
        super().__init__(username, password)
        self.vms = [Windows_vm(hostname, username, password, nics, conn_mode)]


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Windows Server for vrnetlab")
    parser.add_argument(
        "--trace", action="store_true", help="enable trace level logging"
    )
    parser.add_argument("--username", default="clab", help="ignored, baked into the image")
    parser.add_argument("--password", default="clab@123", help="ignored, baked into the image")
    parser.add_argument("--hostname", default="windows", help="ignored, not applied to Windows")
    parser.add_argument("--nics", type=int, default=4, help="Number of NICS")
    parser.add_argument(
        "--connection-mode",
        default="tc",
        help="Connection mode to use in the datapath",
    )
    args = parser.parse_args()

    LOG_FORMAT = "%(asctime)s: %(module)-10s %(levelname)-8s %(message)s"
    logging.basicConfig(format=LOG_FORMAT)
    logger = logging.getLogger()

    logger.setLevel(logging.DEBUG)
    if args.trace:
        logger.setLevel(1)

    if os.environ.get("CLAB_MGMT_PASSTHROUGH", "").lower() == "true":
        logger.warning(
            "CLAB_MGMT_PASSTHROUGH=true is not supported (Windows only does DHCP on "
            "its mgmt NIC); using host-forwarded mgmt"
        )
        os.environ["CLAB_MGMT_PASSTHROUGH"] = "false"

    logger.info(
        "Windows credentials come from the golden image; containerlab's "
        "--username/--password (%s/***) are not applied",
        args.username,
    )

    vr = Windows(
        args.hostname,
        args.username,
        args.password,
        args.nics,
        args.connection_mode,
    )
    vr.start()
