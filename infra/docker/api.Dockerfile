FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

# The lock file is a constraint: the image gets the versions CI tested and audited.
COPY pyproject.toml requirements.lock ./
COPY src ./src
RUN pip install -c requirements.lock .

COPY alembic.ini ./
COPY migrations ./migrations

RUN useradd --system --uid 10001 --no-create-home atlas \
 && mkdir /models /ledger && chown atlas /models /ledger
ENV FASTEMBED_CACHE_PATH=/models HF_HOME=/models/hf
USER atlas

EXPOSE 8000
CMD ["uvicorn", "atlas.main:app", "--host", "0.0.0.0", "--port", "8000"]
