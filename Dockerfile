FROM python:3.11-slim AS app
WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-cache-dir -e . && useradd --create-home app && mkdir -p data && chown -R app /app
COPY config ./config
COPY scripts ./scripts
USER app
EXPOSE 8000
# One process on purpose: the background worker runs inside it.
CMD ["uvicorn", "invoices.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*"]

# The public demo: python -m demo.live. Not for clients.
FROM app AS demo
COPY sandbox ./sandbox
COPY tests/set ./tests/set
COPY demo ./demo
ENV PORT=10000
EXPOSE 10000
CMD ["python", "-m", "demo.live"]
