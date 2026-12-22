#!/usr/bin/env python3

import datetime
import ipaddress
import logging
import os
import re
import signal
import sys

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

# console markers
LOGIN_PROMPT = "login:"
PASSWORD_PROMPT = "Password:"
# root's bash prompt is coloured; we replace it with a plain one right after login
SHELL_PROMPT = "VRNETLAB# "

EDITCONF = "/opt/phion/bin/editconf -S -f boxnet.conf"

# The prepared image only has root, with the password chosen in prepare-golden.py.
# containerlab passes its own defaults (e.g. clab/clab@123) as --username/--password;
# those are not used for the console login.
ROOT_USER = "root"
ROOT_PASSWORD = os.environ.get("BCFW_ROOT_PASSWORD", "Barra-cuda26")
CFG = "/opt/phion/config"


class CGFW_vm(vrnetlab.VM):
    """Barracuda CloudGen Firewall (VF model, KVM image).

    Uses a *prepared* qcow2 (see README / prepare-golden.py), not the raw vendor
    image. The vendor image boots into the VGA-only "Active Recovery Technology"
    menu and forces a root password change on first login, so the one-time
    preparation does:

      * ART Basic configuration: mgmt 10.0.0.15/24 gw 10.0.0.2 on eth0
      * root password changed from the factory default
      * serial console on COM1 (bootloader SERIAL=0, boxadm SERIAL=y)

    On every container start, launch.py logs in over the serial console and
    applies the node-specific settings with editconf (config service session,
    -S) followed by the same network activation sequence as Barracuda's own
    /opt/phion/bin/cloud-setmip:

      * hostname
      * passthrough mgmt (CLAB_MGMT_PASSTHROUGH=true): the containerlab mgmt
        IP/prefix and gateway on eth0
      * host-forwarded mgmt (default): the prepared 10.0.0.15/24 gw 10.0.0.2

    Licensing is left to the user (unlicensed demo mode out of the box). The
    license is tied to the eth0 MAC, so pin it with CLAB_MGMT_MAC.
    """

    def __init__(self, hostname, username, password, nics, conn_mode):
        disk_image = ""
        for e in sorted(os.listdir("/")):
            if re.search(r"\.qcow2$", e):
                disk_image = "/" + e
                break

        super(CGFW_vm, self).__init__(
            username,
            password,
            disk_image=disk_image,
            ram=4096,
            smp="2",
            driveif="virtio",
        )

        self.num_nics = nics
        self.hostname = hostname
        self.conn_mode = conn_mode
        self.nic_type = "virtio-net-pci"
        # NGAdmin (807), plus https in case the web UI / REST API gets enabled
        self.mgmt_tcp_ports = [443, 807, 8443]

    def gen_mgmt(self):
        """Keep the mgmt NIC on the first PCI bus so the guest names it eth0.

        The CloudGen Firewall uses eth0 as its management port (net.ifnames=0).
        The parent places the mgmt NIC on a separate bus, which can make Linux
        enumerate it after the data NICs.
        """
        res = super(CGFW_vm, self).gen_mgmt()
        if "bus=pci.1" not in res[-3]:
            res[-3] = res[-3] + ",bus=pci.1"
        return res

    def bootstrap_spin(self):
        """Called periodically; wait for the serial login prompt."""
        if self.spins > 900:
            # too many spins with no result -> give up, restart
            self.stop()
            self.start()
            return

        # self.tn.expect polls the socket; self.con_expect() blocks on a silent console
        (ridx, match, res) = self.tn.expect([LOGIN_PROMPT.encode()], 1)
        if match:
            if ridx == 0:
                self.logger.info("login prompt on serial console, applying config")
                self.bootstrap_config()
                self.running = True
                self.tn.close()
                startup_time = datetime.datetime.now() - self.start_time
                self.logger.info("Startup complete in: %s", startup_time)
                return

        if res != b"":
            self.logger.trace("OUTPUT: %s" % res.decode(errors="replace"))
            self.spins = 0
        elif self.spins and self.spins % 20 == 0:
            # agetty's "login: " has no trailing newline and can sit unread on the
            # telnet serial port; a CR makes it redraw the prompt.
            self.logger.debug("console idle, sending CR to redraw login prompt")
            self.tn.write(b"\r")

        self.spins += 1
        return

    def shell(self, cmd):
        self.wait_write(cmd, wait=SHELL_PROMPT)

    def bput(self, key, value, args=""):
        """Put one boxnet.conf value through the config service (with retries)."""
        self.shell(f"bput {key} {value} {args}".rstrip())

    def bootstrap_config(self):
        """Log in over the serial console and apply node-specific settings."""
        # the login prompt was already consumed by bootstrap_spin
        if (self.username, self.password) != (ROOT_USER, ROOT_PASSWORD):
            self.logger.info(
                "ignoring credentials %s/*** passed by containerlab, logging in as %s",
                self.username,
                ROOT_USER,
            )
        self.wait_write(ROOT_USER, wait=None)
        self.wait_write(ROOT_PASSWORD, wait=PASSWORD_PROMPT)
        # plain prompt; the default one is full of ANSI colour codes
        self.wait_write(f"export PS1='{SHELL_PROMPT}'", wait="#")
        self.shell("export TERM=dumb")
        # root's interactive shell aliases cp/mv/rm to -i, which would block on
        # an invisible "overwrite?" prompt when copying into config/active/
        self.shell("unalias -a")

        # The serial login comes up before the config service accepts sessions, and
        # editconf -S then fails silently. bput KEY VALUE [editconf args] retries the
        # put until the value is in configroot/boxnet.conf (max ~5 min).
        self.shell(
            "bput() { k=$1; v=$2; shift 2; for i in $(seq 1 60); do "
            f"{EDITCONF} \"$@\" -p $k -v $v >/tmp/bput.log 2>&1; "
            f"grep -q \"^$k = $v\\$\" {CFG}/configroot/boxnet.conf && "
            "{ echo PUT-OK $k=$v; return 0; }; sleep 5; done; "
            "echo PUT-FAIL $k=$v; cat /tmp/bput.log; return 1; }"
        )
        self.bput("HOSTNAME", self.hostname)

        if self.mgmt_passthrough and self.mgmt_dhcp:
            self.logger.warning(
                "CLAB_MGMT_DHCP is not supported, keeping the prepared static mgmt IP"
            )
        else:
            addr = ipaddress.ip_interface(self.mgmt_address_ipv4)
            # Barracuda stores the "mask" as the number of host bits (32 - prefix)
            hostbits = 32 - addr.network.prefixlen
            self.logger.info(
                "mgmt eth0 %s gw %s (passthrough=%s)",
                addr,
                self.mgmt_gw_ipv4,
                self.mgmt_passthrough,
            )
            self.bput("IP", addr.ip, "-s boxnet")
            self.bput("MASK", hostbits, "-s boxnet")
            self.bput("DEST", self.mgmt_gw_ipv4, "-s addroute_boxdev")

        # Data NICs: the NIC driver ("card" 10dynmod) manages 1 interface by default, so
        # eth1+ exist in Linux but can't be used in the config (shared networks, etc.).
        # Raise its count to the number of ethX the guest sees (vrnetlab only adds NICs
        # for connected links). They stay unconfigured; never shrink the count.
        # The REST API (unix socket, no credentials) generates the matching device
        # sections; retried because restd starts after the serial login.
        self.shell(
            "nics() { n=$(ls -d /sys/class/net/eth[0-9]* | wc -l); "
            f"c=$(sed -n '/^\\[cards_10dynmod\\]/,/^$/s/^NUM = //p' {CFG}/configroot/boxnet.conf); "
            '[ "$n" -le "${c:-1}" ] && { echo NICS-OK $c; return 0; }; '
            "for i in $(seq 1 60); do r=$(curl -s -o /tmp/nics.log -w '%{http_code}' "
            "--unix-socket /var/phion/run/restd/http.socket -X PUT -H 'Content-Type: application/json' "
            "http://localhost/rest/config/v1/box/network/interface-cards/10dynmod "
            '-d "{\\"properties\\":{\\"driverModuleName\\":\\"automaticallyDetectedVirtualNic\\",'
            '\\"numberOfInterfaces\\":$n,\\"activateDriver\\":true,\\"ethernetMtu\\":1500}}"); '
            '[ "$r" = 204 ] && { echo NICS-SET $n; return 0; }; sleep 5; done; '
            "echo NICS-FAIL $n; cat /tmp/nics.log; return 1; }"
        )
        self.shell("nics")

        # activation: same sequence as /opt/phion/bin/cloud-setmip
        self.shell(f"cp {CFG}/configroot/boxnet.conf /opt/phion/preserve/")
        self.shell(
            "/opt/phion/modules/box/boxnet/bin/activate /opt/phion/preserve/boxnet.conf"
            " >/tmp/vrnetlab-activate.log 2>&1; echo activate rc=$?"
        )
        self.shell("/opt/phion/bin/boxkey >/dev/null 2>&1")
        self.shell("/opt/phion/bin/acpfrule i >/dev/null 2>&1")
        self.shell("touch /opt/phion/run/server.ctrl")
        self.shell(f"cp {CFG}/configroot/boxnet.conf {CFG}/active/")
        self.shell("rm -f /opt/phion/preserve/boxnet.conf")
        self.shell("/etc/phion/bin/writeDynServerData >/dev/null 2>&1")
        self.shell("hostname; ip -br addr show eth0")
        self.wait_write("exit", wait=SHELL_PROMPT)


class CGFW(vrnetlab.VR):
    def __init__(self, hostname, username, password, nics, conn_mode):
        super(CGFW, self).__init__(username, password)
        self.vms = [CGFW_vm(hostname, username, password, nics, conn_mode)]


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="")
    parser.add_argument(
        "--trace", action="store_true", help="enable trace level logging"
    )
    parser.add_argument("--username", default="root", help="Username")
    parser.add_argument(
        "--password",
        default="Barra-cuda26",
        help="root password set during image preparation",
    )
    parser.add_argument("--hostname", default="barracuda", help="VM Hostname")
    parser.add_argument("--nics", type=int, default=8, help="Number of NICS")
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

    vr = CGFW(
        args.hostname,
        args.username,
        args.password,
        args.nics,
        args.connection_mode,
    )
    vr.start()
