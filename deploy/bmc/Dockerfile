# Build with the repository root as context.
FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential autoconf automake libtool pkg-config patch ca-certificates curl \
    libssl-dev libpopt-dev libncurses-dev libreadline-dev
WORKDIR /build
RUN curl --fail --silent --show-error --location --retry 3 \
    https://codeload.github.com/cminyard/openipmi/tar.gz/refs/tags/v2.0.39 -o source.tar.gz \
 && echo 'cdcdf9b9df17c823d4678cb614bf1f53a3c90bf44a790c2d5021213a7509fd34  source.tar.gz' | sha256sum -c - \
 && tar xzf source.tar.gz --strip-components=1 \
 && ./bootstrap && ./configure --disable-shared --with-openssl \
      --without-perl --without-python --without-swig --without-tcl --without-glib --without-netsnmp \
 && grep -q '^#define HAVE_OPENSSL' config.h \
 && make -C utils -j4 && make -C unix -j4 libOpenIPMIposix.la \
 && make -C lanserv/sdrcomp -j4 sdrcomp
COPY native/openipmi/lanplus.patch ./
RUN patch --fuzz=0 -p1 <lanplus.patch && make -C lanserv -j4 ipmi_sim \
 && install -D lanserv/ipmi_sim /out/bin/ipmi_sim \
 && install -D lanserv/sdrcomp/sdrcomp /out/bin/sdrcomp \
 && mkdir -p /out/share/licenses/openipmi && cp COPYING* /out/share/licenses/openipmi/
COPY native/openipmi/control.c ./
RUN cc -Wall -Wextra -Werror -O2 -fPIC -shared -Iinclude -Ilanserv -I. \
    -o /out/bin/control.so control.c

FROM debian:bookworm-slim@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 libssl3 libpopt0 ipmitool \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir /state && chown 1000:1000 /state
COPY --from=build /out/ /usr/local/
COPY deploy/bmc/entrypoint.py /usr/local/bin/bmc-config
USER 1000:1000
ENTRYPOINT ["/usr/bin/python3","-B","/usr/local/bin/bmc-config"]
