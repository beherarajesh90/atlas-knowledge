# The parser service: reads untrusted files. Same application code as the API image plus the text
# recognition libraries (the `ocr` extra), which the API and worker images do not carry. The
# recognition models ship inside the rapidocr wheel, so nothing is downloaded at run time: this
# container has no route to the internet.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY pyproject.toml requirements.lock ./
COPY src ./src
RUN pip install -c requirements.lock ".[ocr]"

RUN useradd --system --uid 10001 --no-create-home atlas
USER atlas

EXPOSE 8090
CMD ["python", "-m", "atlas.parser_service.server"]
