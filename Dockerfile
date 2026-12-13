FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright ACCESSPROOF_MODEL_PROVIDER=gemini
WORKDIR /app
COPY requirements-cloud.txt .
RUN pip install --no-cache-dir -r requirements-cloud.txt \
    && apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && python -m playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 accessproof \
    && mkdir -p /app/artifacts/cloud-usage /app/artifacts/workspace/runs \
    && chown -R accessproof:accessproof /app/artifacts

COPY src/accessproof/__init__.py src/accessproof/browser.py src/accessproof/cloud.py src/accessproof/gemini.py \
    src/accessproof/investigation.py src/accessproof/planner.py src/accessproof/replay.py src/accessproof/report.py \
    src/accessproof/review.py src/accessproof/runner.py src/accessproof/schemas.py src/accessproof/verdict.py \
    src/accessproof/workflows.py src/accessproof/workspace.py src/accessproof/
COPY src/accessproof/ui/index.html src/accessproof/ui/workspace.css src/accessproof/ui/workspace.js src/accessproof/ui/
COPY fixtures/accessibility/[ABCD].html fixtures/accessibility/
COPY examples/evidence/[ABCD].json examples/evidence/
USER accessproof

EXPOSE 10000
CMD ["python", "-m", "accessproof.cloud"]
