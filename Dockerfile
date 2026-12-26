FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml .
COPY gateforge ./gateforge
COPY examples ./examples
RUN pip install --no-cache-dir '.[redis]' && useradd --create-home appuser
USER appuser
EXPOSE 8000
CMD ["uvicorn", "gateforge.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers", "--no-access-log"]
