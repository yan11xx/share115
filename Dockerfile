FROM python:3.12-slim

WORKDIR /app

COPY share_organizer/ /app/share_organizer/
COPY config/ /app/config/

# p115client is required for 115 link swap (/d and /s) and live share enumeration.
# Do not swallow install failures here, otherwise the image silently loses playback swap.
# PIP_INDEX_URL can be overridden at build time for slow networks, e.g. a local mirror.
ARG PIP_INDEX_URL=https://pypi.org/simple
RUN pip install --no-cache-dir --timeout 120 --retries 5 --index-url "$PIP_INDEX_URL" p115client

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1
# Logs and scheduled tasks use Beijing time (UTC+8) by default.
ENV TZ=Asia/Shanghai

VOLUME ["/app/data"]

EXPOSE 9120 9121

ENTRYPOINT ["python", "-m", "share_organizer.cli"]
CMD ["--config", "/app/config/config.yaml", "--serve"]
