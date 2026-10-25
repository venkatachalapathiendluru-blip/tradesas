FROM python:3.10.14-slim

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies first (layer-cached)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY . .

# Collect static files (whitenoise serves them in production)
RUN python manage.py collectstatic --noinput 2>/dev/null || true

# Non-root user for security
# staticfiles must exist (owned by appuser) so the compose `static` volume is created
# writable for collectstatic; the build-time collectstatic above exits without SECRET_KEY.
RUN useradd -m -u 1000 appuser && mkdir -p /app/staticfiles && chown -R appuser:appuser /app
USER appuser

EXPOSE 8002

# Default: Daphne ASGI (required for WebSocket support)
CMD ["daphne", "-b", "0.0.0.0", "-p", "8002", "trading_assistant.asgi:application"]
