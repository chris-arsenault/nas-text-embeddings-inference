FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl openssl util-linux diffutils \
    && rm -rf /var/lib/apt/lists/* \
    && curl -fsSL https://rolesanywhere.amazonaws.com/releases/1.8.4/X86_64/Linux/Amzn2023/aws_signing_helper -o /usr/local/bin/aws_signing_helper \
    && echo 'b7568acd6e1517a4e1adaee68d52bfd6284a0e5305677166cd83d43a07c815c9  /usr/local/bin/aws_signing_helper' | sha256sum -c - \
    && chmod 0755 /usr/local/bin/aws_signing_helper
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY service.py ./
COPY --chmod=0755 credentials start ./
ENV AWS_EC2_METADATA_DISABLED=true AWS_IGNORE_CONFIGURED_ENDPOINT_URLS=true PYTHONDONTWRITEBYTECODE=1
EXPOSE 5361
ENTRYPOINT ["/app/start"]
