FROM python:3.13-slim
WORKDIR /work
COPY pyproject.toml README.md ./
COPY parallax ./parallax
RUN pip install --no-cache-dir . \
    && useradd --uid 10001 --no-create-home parallax \
    && install -d -o parallax -g parallax /state
USER parallax
