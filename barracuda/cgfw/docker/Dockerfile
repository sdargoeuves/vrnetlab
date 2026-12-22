FROM ghcr.io/srl-labs/vrnetlab-base:0.3.0

ARG IMAGE
COPY $IMAGE* /
COPY *.py /

# 22 ssh, 443/8443 https/REST, 807 NGAdmin, 5000 serial console
EXPOSE 22 443 807 8443 5000 10000-10099
