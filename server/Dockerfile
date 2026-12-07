# syntax=docker/dockerfile:1
#
# fisb-server: dump978-fa (built from a pinned FlightAware release) plus the Python service.
# Everything is downloaded here, at build time. The running container makes no internet
# connections.

ARG PYTHON_IMAGE=python:3.13-slim-trixie

# ---------------------------------------------------------------- dump978-fa
FROM ${PYTHON_IMAGE} AS dump978
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
ARG DUMP978_VERSION=v11.1
ARG DUMP978_COMMIT=f40aa9a0d2d0a0067c0c628b44ba316f7049b8ce
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates git build-essential \
      libboost-program-options-dev libboost-regex-dev libboost-filesystem-dev libsoapysdr-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone --depth 1 --branch "${DUMP978_VERSION}" https://github.com/flightaware/dump978.git . \
 && test "$(git rev-parse HEAD)" = "${DUMP978_COMMIT}"
# Upstream builds with -Werror. Newer compilers add warnings, so build with the same flags minus -Werror.
RUN make dump978-fa VERSION="${DUMP978_VERSION}" \
      CFLAGS="-Wall -O2 -g -Ilibs" \
      CXXFLAGS="-std=c++11 -Wall -Wno-psabi -O2 -g -Ilibs -DBOOST_ASIO_NO_DEPRECATED" \
 && strip dump978-fa \
 && out="$(./dump978-fa --version 2>&1 || true)" && echo "${out}" && [[ "${out}" == *"${DUMP978_VERSION}"* ]]
# The Debian packages that provide the shared libraries dump978-fa links against.
RUN ldd dump978-fa | awk '$3 ~ /^\// {print $3}' | while read -r lib; do \
      dpkg -S "$(readlink -f "${lib}")" 2>/dev/null || dpkg -S "${lib}" 2>/dev/null \
        || { echo "no Debian package provides ${lib}" >&2; exit 1; }; \
    done | cut -d: -f1 | sort -u > /runtime-packages.txt \
 && cat /runtime-packages.txt

# ---------------------------------------------------------------- Python service
FROM ${PYTHON_IMAGE} AS python
RUN python -m venv /opt/fisb
COPY pyproject.toml README.md /src/
COPY fisb_server /src/fisb_server
RUN /opt/fisb/bin/pip install --no-cache-dir /src

# ---------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="fisb-server" \
      org.opencontainers.image.description="Offline FIS-B weather server for Home Assistant. Not for flight use."
COPY --from=dump978 /runtime-packages.txt /tmp/runtime-packages.txt
# soapysdr-module-rtlsdr: dump978-fa's RTL-SDR driver. soapysdr-tools: `fisb probe`.
# rtl-sdr: rtl_test and rtl_eeprom, for checking dongles and setting serials.
RUN apt-get update \
 && xargs -a /tmp/runtime-packages.txt apt-get install -y --no-install-recommends \
      tini soapysdr-module-rtlsdr soapysdr-tools rtl-sdr \
 && rm -rf /var/lib/apt/lists/* /tmp/runtime-packages.txt
COPY --from=dump978 /src/dump978-fa /usr/local/bin/dump978-fa
# dump978-fa is BSD-2-Clause; its bundled Reed-Solomon decoder (Phil Karn's fec) is LGPL.
COPY --from=dump978 /src/LICENSE /src/libs/fec/README /src/libs/fec/README.fec /usr/share/doc/dump978-fa/
COPY --from=python /opt/fisb /opt/fisb
ENV PATH=/opt/fisb/bin:${PATH} \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
VOLUME ["/data"]
HEALTHCHECK --interval=60s --timeout=10s --start-period=180s --retries=3 CMD ["fisb", "healthcheck"]
ENTRYPOINT ["tini", "--", "fisb"]
CMD ["run"]
