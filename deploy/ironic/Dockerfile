FROM debian:13-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS base
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 python3-venv curl ca-certificates openssh-client qemu-utils genisoimage \
    && rm -rf /var/lib/apt/lists/*
ENV PYTHONUNBUFFERED=1 LAB_ROOT=/var/lib/ipmi-lab

FROM base AS builder
RUN apt-get update && apt-get install -y --no-install-recommends \
    qemu-system-arm qemu-efi-aarch64 ipxe-qemu \
    && rm -rf /var/lib/apt/lists/*
COPY constraints.txt build-ipa.sh build-arm.py /opt/lab/
ENTRYPOINT ["python3","/opt/lab/build-arm.py"]

FROM base AS wheels
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc libffi-dev libssl-dev python3-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
COPY constraints.txt /opt/lab/
RUN python3 -m venv /opt/ironic && /opt/ironic/bin/pip install --no-cache-dir \
    -c /opt/lab/constraints.txt ironic==39.1.0 python-ironicclient==6.3.0

FROM base AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends \
    ipmitool ipxe dnsmasq-base iproute2 procps libxml2 libxslt1.1 python3-yaml \
    && rm -rf /var/lib/apt/lists/*
COPY --from=wheels /opt/ironic /opt/ironic
ENV PATH="/opt/ironic/bin:${PATH}"
COPY lab-ironic.py /usr/local/bin/lab-ironic
COPY start.sh guest-tools.py guest-tools.sha256 /opt/lab/
RUN chmod +x /usr/local/bin/lab-ironic /opt/lab/start.sh
ENTRYPOINT ["/opt/lab/start.sh"]
