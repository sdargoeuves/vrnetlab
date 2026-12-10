FROM ghcr.io/srl-labs/vrnetlab-base:0.3.0

# noVNC: the VM screen in a browser on port 8006 (websockify -> qemu VNC on 127.0.0.1:5900)
RUN apt-get update -qq \
    && apt-get install -y --no-install-recommends novnc websockify \
    && rm -rf /var/lib/apt/lists/* \
    && printf '<meta http-equiv="refresh" content="0; url=vnc.html?autoconnect=1&resize=scale&reconnect=1">\n' \
       > /usr/share/novnc/index.html

ARG IMAGE
COPY $IMAGE* /
COPY *.py /

# 22 ssh (OpenSSH, if installed in the golden image), 3389 RDP, 5000 serial console,
# 8006 web console (noVNC)
EXPOSE 22 3389 5000 8006 10000-10099
