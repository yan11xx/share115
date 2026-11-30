FROM python:3.12-slim

WORKDIR /app

COPY share_organizer/ /app/share_organizer/
COPY config/ /app/config/

# p115client is required for 115 link swap (/d and /s) and live share enumeration.
# Do not swallow install failures here, otherwise the image silently loses playback swap.
RUN pip install --no-cache-dir --timeout 120 --retries 5 p115client

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

VOLUME ["/app/data"]

EXPOSE 9120 9121

ENTRYPOINT ["python", "-m", "share_organizer.cli"]
CMD ["--config", "/app/config/config.yaml", "--serve"]
