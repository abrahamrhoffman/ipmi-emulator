FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
RUN apt-get update && apt-get install -y --no-install-recommends chromium fonts-liberation python3-pip && pip install --break-system-packages playwright==1.55.0
USER 1000:1000
ENV HOME=/tmp
ENTRYPOINT ["python3","/tests/test_browser.py"]
