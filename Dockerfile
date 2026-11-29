FROM python:3.12-slim

WORKDIR /app

COPY share_organizer/ /app/share_organizer/
COPY config/ /app/config/

# p115client is optional; install it for live share enumeration
RUN pip install --no-cache-dir p115client || true

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

VOLUME ["/app/data"]

EXPOSE 9120 9121

ENTRYPOINT ["python", "-m", "share_organizer.cli"]
CMD ["--config", "/app/config/config.yaml", "--serve"]
