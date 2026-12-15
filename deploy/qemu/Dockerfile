FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS build
RUN apt-get update && apt-get install -y --no-install-recommends build-essential python3-venv python3-tomli python3-packaging meson ninja-build libglib2.0-dev libpixman-1-dev libfdt-dev zlib1g-dev libslirp-dev pkg-config xz-utils ca-certificates curl
WORKDIR /build
ARG TARGET
COPY qemu-11.1.4.tar.xz .
RUN echo '2ec793f6eb71425797906837e05f7539df2ba580810d5bcfcbb06f2dc9b07458  qemu-11.1.4.tar.xz' | sha256sum -c - && tar xf qemu-11.1.4.tar.xz --strip-components=1 && \
    printf 'include default.mak\nCONFIG_PCI_IPMI_KCS=y\n' > configs/devices/aarch64-softmmu/ipmilab.mak && \
    ./configure --target-list="${TARGET}-softmmu" --with-devices-aarch64=ipmilab --disable-werror --disable-docs --disable-debug-info --enable-slirp --prefix=/usr/local && \
    ninja -C build -j10 "qemu-system-${TARGET}" qemu-img && mkdir -p /out && \
    cp "build/qemu-system-${TARGET}" build/qemu-img /out && strip /out/*
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && apt-get install -y --no-install-recommends libglib2.0-0t64 libpixman-1-0 libfdt1 libslirp0 ovmf qemu-efi-aarch64 qemu-system-data ipxe python3 python3-virt-firmware ipmitool ca-certificates && rm -rf /var/lib/apt/lists/*
COPY --from=build /out/ /usr/local/bin/
RUN /usr/local/bin/qemu-system-* --version
USER 1000:1000
ENTRYPOINT ["python3","-u","/app/lab/worker.py"]
