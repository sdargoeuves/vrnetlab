#!/usr/bin/env python3
"""Build a "golden" Windows Server qcow2 for vrnetlab from an Evaluation ISO.

One unattended QEMU run does the whole install, no sudo and no interaction:
  1. write autounattend.xml + setup.ps1 to a small answer ISO
  2. boot the Windows ISO (BIOS, AHCI disk, e1000e NIC) on a qemu user-mode
     network that matches vrnetlab's host-forwarded mgmt (10.0.0.0/24, gw .2,
     guest .15 via DHCP), so the guest has internet through qemu's NAT
  3. Windows Setup installs, reboots, runs OOBE from the answer file and
     auto-logs on once as the lab user; that logon runs setup.ps1:
       RDP on (+ firewall, all profiles), ICMP echo allowed, OpenSSH Server
       (best effort, downloaded from Windows Update), online activation attempt,
       Windows Update off, auto-logon off, TRIM, then power off
     setup.ps1 reports progress as "VRNETLAB: ..." lines on COM1 (serial.log)
  4. when qemu exits and serial.log has GOLDEN-DONE, write a compressed qcow2

Usage:
  prepare-golden.py ISO OUT.qcow2 [--mode desktop|core] [--password PW] ...

Needs on the host: qemu-system-x86_64, qemu-img, genisoimage, /dev/kvm.
The result contains an evaluation copy of Windows: keep it local, don't share it.
"""
import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from xml.sax.saxutils import escape

DONE_MARKER = "GOLDEN-DONE"

AUTOUNATTEND = r"""<?xml version="1.0" encoding="utf-8"?>
<unattend xmlns="urn:schemas-microsoft-com:unattend" xmlns:wcm="http://schemas.microsoft.com/WMIConfig/2002/State">
  <settings pass="windowsPE">
    <component name="Microsoft-Windows-International-Core-WinPE" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <SetupUILanguage><UILanguage>en-US</UILanguage></SetupUILanguage>
      <InputLocale>en-US</InputLocale>
      <SystemLocale>en-US</SystemLocale>
      <UILanguage>en-US</UILanguage>
      <UserLocale>en-US</UserLocale>
    </component>
    <component name="Microsoft-Windows-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <!-- BIOS boot: one active MBR partition holds both boot files and Windows -->
      <DiskConfiguration>
        <Disk wcm:action="add">
          <DiskID>0</DiskID>
          <WillWipeDisk>true</WillWipeDisk>
          <CreatePartitions>
            <CreatePartition wcm:action="add">
              <Order>1</Order>
              <Type>Primary</Type>
              <Extend>true</Extend>
            </CreatePartition>
          </CreatePartitions>
          <ModifyPartitions>
            <ModifyPartition wcm:action="add">
              <Order>1</Order>
              <PartitionID>1</PartitionID>
              <Active>true</Active>
              <Format>NTFS</Format>
              <Label>Windows</Label>
              <Letter>C</Letter>
            </ModifyPartition>
          </ModifyPartitions>
        </Disk>
      </DiskConfiguration>
      <ImageInstall>
        <OSImage>
          <InstallFrom>
            <MetaData wcm:action="add">
              <Key>/IMAGE/NAME</Key>
              <Value>__IMAGE_NAME__</Value>
            </MetaData>
          </InstallFrom>
          <InstallTo>
            <DiskID>0</DiskID>
            <PartitionID>1</PartitionID>
          </InstallTo>
        </OSImage>
      </ImageInstall>
      <UserData>
        <AcceptEula>true</AcceptEula>
        <FullName>vrnetlab</FullName>
        <Organization>vrnetlab</Organization>
      </UserData>
    </component>
  </settings>
  <settings pass="specialize">
    <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <ComputerName>__HOSTNAME__</ComputerName>
      <TimeZone>UTC</TimeZone>
    </component>
    <component name="Microsoft-Windows-TerminalServices-LocalSessionManager" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <fDenyTSConnections>false</fDenyTSConnections>
    </component>
    <component name="Microsoft-Windows-ServerManager-SvrMgrNc" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <DoNotOpenServerManagerAtLogon>true</DoNotOpenServerManagerAtLogon>
    </component>
  </settings>
  <settings pass="oobeSystem">
    <component name="Microsoft-Windows-Shell-Setup" processorArchitecture="amd64" publicKeyToken="31bf3856ad364e35" language="neutral" versionScope="nonSxS">
      <OOBE>
        <HideEULAPage>true</HideEULAPage>
        <HideOEMRegistrationScreen>true</HideOEMRegistrationScreen>
        <HideOnlineAccountScreens>true</HideOnlineAccountScreens>
        <HideWirelessSetupInOOBE>true</HideWirelessSetupInOOBE>
        <HideLocalAccountScreen>true</HideLocalAccountScreen>
        <ProtectYourPC>3</ProtectYourPC>
        <SkipUserOOBE>true</SkipUserOOBE>
        <SkipMachineOOBE>true</SkipMachineOOBE>
      </OOBE>
      <UserAccounts>
        <AdministratorPassword>
          <Value>__PASSWORD__</Value>
          <PlainText>true</PlainText>
        </AdministratorPassword>
        <LocalAccounts>
          <LocalAccount wcm:action="add">
            <Name>__USER__</Name>
            <DisplayName>__USER__</DisplayName>
            <Group>Administrators</Group>
            <Password>
              <Value>__PASSWORD__</Value>
              <PlainText>true</PlainText>
            </Password>
          </LocalAccount>
        </LocalAccounts>
      </UserAccounts>
      <!-- one auto-logon to run setup.ps1; setup.ps1 also clears it -->
      <AutoLogon>
        <Enabled>true</Enabled>
        <Username>__USER__</Username>
        <Password>
          <Value>__PASSWORD__</Value>
          <PlainText>true</PlainText>
        </Password>
        <LogonCount>1</LogonCount>
      </AutoLogon>
      <FirstLogonCommands>
        <SynchronousCommand wcm:action="add">
          <Order>1</Order>
          <CommandLine>cmd.exe /c "for %d in (D E F G H I) do if exist %d:\setup.ps1 powershell.exe -NoProfile -ExecutionPolicy Bypass -File %d:\setup.ps1"</CommandLine>
          <RequiresUserInput>false</RequiresUserInput>
        </SynchronousCommand>
      </FirstLogonCommands>
    </component>
  </settings>
</unattend>
"""

SETUP_PS1 = r"""# vrnetlab golden image: one-time configuration, runs at the first (auto) logon
$ErrorActionPreference = 'Continue'
$ProgressPreference = 'SilentlyContinue'

function Say([string]$msg) {
    $line = "VRNETLAB: $msg"
    Add-Content -Path C:\vrnetlab-setup.log -Value $line
    try {
        $p = New-Object System.IO.Ports.SerialPort 'COM1', 115200, 'None', 8, 'One'
        $p.Open(); $p.WriteLine($line); $p.Close()
    } catch {}
}

Say 'setup.ps1 start'

# RDP: enabled in the answer file; open the firewall on every profile
# (qemu's user-mode network shows up as an unidentified, public network)
Set-ItemProperty 'HKLM:\System\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0
Enable-NetFirewallRule -DisplayGroup 'Remote Desktop'
Set-NetFirewallRule -DisplayGroup 'Remote Desktop' -Profile Any
New-NetFirewallRule -Name vrnetlab-icmpv4 -DisplayName 'ICMPv4 echo (vrnetlab)' `
    -Direction Inbound -Protocol ICMPv4 -IcmpType 8 -Action Allow -Profile Any | Out-Null
Say 'rdp + icmp firewall rules done'

# OpenSSH Server: a Feature on Demand on 2022, downloaded from Windows Update
# (preinstalled but disabled on 2025). Best effort.
try {
    $cap = Get-WindowsCapability -Online -Name 'OpenSSH.Server*' -ErrorAction Stop
    if ($cap.State -ne 'Installed') {
        Say 'installing OpenSSH Server (Windows Update download)'
        Add-WindowsCapability -Online -Name $cap.Name -ErrorAction Stop | Out-Null
    }
    Set-Service sshd -StartupType Automatic
    Start-Service sshd
    if (-not (Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -DisplayName 'OpenSSH Server (sshd)' `
            -Direction Inbound -Protocol TCP -LocalPort 22 -Action Allow -Profile Any | Out-Null
    }
    Set-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' -Profile Any -Enabled True
    Say 'openssh server OK'
} catch {
    Say "openssh server FAILED (continuing without it): $_"
}

# Evaluation: try online activation now; report the licence state
Say 'activation attempt (slmgr /ato)'
cscript.exe //nologo C:\Windows\System32\slmgr.vbs /ato 2>&1 | ForEach-Object { if ($_) { Say "ato: $_" } }
cscript.exe //nologo C:\Windows\System32\slmgr.vbs /dlv 2>&1 |
    Where-Object { $_ -match 'Name:|License Status|remaining|Remaining|Timebased' } |
    ForEach-Object { Say "dlv: $_" }

# No automatic Windows Update in a lab node
New-Item -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU' -Force | Out-Null
Set-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU' -Name NoAutoUpdate -Value 1 -Type DWord
Say 'windows update disabled'

# The console must stop at the logon screen, not auto-logon
$wl = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty $wl -Name AutoAdminLogon -Value '0'
Remove-ItemProperty $wl -Name DefaultPassword -ErrorAction SilentlyContinue
Remove-ItemProperty $wl -Name AutoLogonCount -ErrorAction SilentlyContinue

# Free space back to the qcow2 (disk is attached with discard=unmap)
Optimize-Volume -DriveLetter C -ReTrim -ErrorAction SilentlyContinue
Say 'trim done'

Say 'GOLDEN-DONE'
Stop-Computer -Force
"""


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def build_answer_iso(workdir, image_name, hostname, user, password):
    answer = os.path.join(workdir, "answer")
    os.makedirs(answer, mode=0o700)
    xml = (
        AUTOUNATTEND.replace("__IMAGE_NAME__", escape(image_name))
        .replace("__HOSTNAME__", escape(hostname))
        .replace("__USER__", escape(user))
        .replace("__PASSWORD__", escape(password))
    )
    with open(os.path.join(answer, "autounattend.xml"), "w", encoding="utf-8") as f:
        f.write(xml)
    with open(os.path.join(answer, "setup.ps1"), "w", encoding="utf-8", newline="\r\n") as f:
        f.write(SETUP_PS1)
    iso = os.path.join(workdir, "answer.iso")
    subprocess.run(
        ["genisoimage", "-quiet", "-J", "-joliet-long", "-r", "-V", "ANSWER", "-o", iso, answer],
        check=True,
    )
    return iso


def hmp(sock_path, cmd):
    """Send one command to the qemu human monitor (best effort)."""
    try:
        s = socket.socket(socket.AF_UNIX)
        s.connect(sock_path)
        s.settimeout(2)
        s.sendall(cmd.encode() + b"\n")
        time.sleep(1)
        s.close()
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iso", help="Windows Server Evaluation ISO")
    ap.add_argument("out", help="output qcow2, e.g. windows-server-2022.qcow2")
    ap.add_argument("--mode", choices=["desktop", "core"], default="desktop",
                    help="Desktop Experience (default) or Server Core")
    ap.add_argument("--version", default="2022", help="Windows Server version on the ISO (default 2022)")
    ap.add_argument("--image-name",
                    help="install.wim image NAME (default: 'Windows Server <version> SERVERDATACENTER[CORE]')")
    ap.add_argument("--user", default="clab")
    ap.add_argument("--password", default="clab@123")
    ap.add_argument("--hostname", default="vrnetlab-win", help="computer name, max 15 chars")
    ap.add_argument("--disk-size", default="64G")
    ap.add_argument("--ram", default="4096")
    ap.add_argument("--smp", default="2")
    ap.add_argument("--timeout", type=int, default=150, help="minutes for the whole install")
    ap.add_argument("--vnc", help="watch the install, e.g. 127.0.0.1:71 (VNC port 5971)")
    ap.add_argument("--keep-workdir", action="store_true")
    a = ap.parse_args()

    if len(a.hostname) > 15:
        raise SystemExit("--hostname: Windows computer names are limited to 15 characters")
    image_name = a.image_name or (
        f"Windows Server {a.version} SERVERDATACENTER" + ("CORE" if a.mode == "core" else "")
    )
    iso = os.path.abspath(a.iso)
    out = os.path.abspath(a.out)
    if not os.path.isfile(iso):
        raise SystemExit(f"ISO not found: {iso}")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        raise SystemExit("/dev/kvm is not usable by this user")

    workdir = tempfile.mkdtemp(prefix="win-prep-", dir=os.path.dirname(out))
    disk = os.path.join(workdir, "disk.qcow2")
    serial = os.path.join(workdir, "serial.log")
    mon = os.path.join(workdir, "monitor.sock")
    log(f"workdir {workdir}, installing '{image_name}'")

    answer_iso = build_answer_iso(workdir, image_name, a.hostname, a.user, a.password)
    subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", disk, a.disk_size], check=True)

    cmd = [
        "qemu-system-x86_64", "-enable-kvm", "-machine", "pc", "-cpu", "host",
        "-smp", a.smp, "-m", a.ram,
        "-drive", f"if=none,id=windisk,file={disk},format=qcow2,discard=unmap,detect-zeroes=unmap",
        "-device", "ich9-ahci,id=ahci",
        "-device", "ide-hd,drive=windisk,bus=ahci.0,bootindex=1",
        "-drive", f"if=none,id=inst,media=cdrom,readonly=on,file={iso}",
        "-device", "ide-cd,drive=inst,bus=ahci.1,bootindex=0",
        "-drive", f"if=none,id=ans,media=cdrom,readonly=on,file={answer_iso}",
        "-device", "ide-cd,drive=ans,bus=ahci.2",
        "-netdev", "user,id=p00,net=10.0.0.0/24,host=10.0.0.2,dns=10.0.0.3,dhcpstart=10.0.0.15",
        "-device", "e1000e,netdev=p00",
        "-serial", f"file:{serial}",
        "-monitor", f"unix:{mon},server,nowait",
        "-display", f"vnc={a.vnc}" if a.vnc else "none",
    ]
    ok = False
    proc = None
    try:
        proc = subprocess.Popen(cmd)
        log(f"qemu pid {proc.pid}; Windows Setup + OOBE + setup.ps1 usually take 20-40 min")
        if a.vnc:
            log(f"VNC: {a.vnc}")
        deadline = time.time() + a.timeout * 60
        seen = 0
        while proc.poll() is None:
            if time.time() > deadline:
                shot = os.path.join(workdir, "timeout.ppm")
                hmp(mon, f"screendump {shot}")
                raise SystemExit(f"install timed out after {a.timeout} min, screen: {shot}")
            time.sleep(15)
            if os.path.exists(serial):
                lines = open(serial, "rb").read().decode(errors="replace").splitlines()
                for line in lines[seen:]:
                    if "VRNETLAB:" in line:
                        log(line.strip())
                seen = len(lines)
        log(f"qemu exited (rc={proc.returncode})")
        console = open(serial, errors="replace").read() if os.path.exists(serial) else ""
        if DONE_MARKER not in console:
            raise SystemExit(f"no {DONE_MARKER} on the serial console, install incomplete (see {serial})")

        log(f"writing compressed {out}")
        subprocess.run(["qemu-img", "convert", "-c", "-O", "qcow2", disk, out], check=True)
        subprocess.run(["qemu-img", "info", out], check=True)
        ok = True
    finally:
        if proc and proc.poll() is None:
            proc.kill()
        if ok and not a.keep_workdir:
            shutil.rmtree(workdir)
        else:
            log(f"workdir kept: {workdir}")


if __name__ == "__main__":
    sys.exit(main())
