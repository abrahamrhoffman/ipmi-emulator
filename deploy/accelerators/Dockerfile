FROM python:3.12.12-slim-bookworm@sha256:593bd06efe90efa80dc4eee3948be7c0fde4134606dd40d8dd8dbcade98e669c
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 JAX_PLATFORMS=cpu OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
WORKDIR /app
RUN python -m pip install --no-cache-dir --only-binary=:all: \
    jax==0.12.1 jaxlib==0.12.1 ml_dtypes==0.7.0 numpy==2.5.5 opt_einsum==3.4.0 scipy==1.18.1
COPY kernels.py worker.py protocol.py ./
USER 1000:1000
ENTRYPOINT ["python", "worker.py"]
