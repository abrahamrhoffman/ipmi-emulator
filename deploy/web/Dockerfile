FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && apt-get install -y --no-install-recommends python3-fastapi python3-uvicorn python3-websockets python3-httpx python3-jinja2 curl ca-certificates ipmitool && rm -rf /var/lib/apt/lists/*
WORKDIR /assets
RUN curl --retry 3 -fsSLo xterm.js https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.js && \
    curl --retry 3 -fsSLo xterm.css https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.css && \
    echo '1f991ac3b4b283ebf96e60ae23a00a52765dd3a2e46fa6fdda9f1aab032f7495  xterm.js' | sha256sum -c - && echo 'ba8e6985669488981ccf40c0cefe3aba80722cb6c92de7ad628b0bd717faf2b6  xterm.css' | sha256sum -c -
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1
USER 1000:1000
CMD ["python3","-m","uvicorn","lab.api:app","--host","0.0.0.0","--port","8443","--ssl-keyfile","/auth/tls.key","--ssl-certfile","/auth/tls.crt","--no-proxy-headers","--no-access-log"]
