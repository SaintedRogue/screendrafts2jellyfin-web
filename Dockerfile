FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Copy your local package (build context MUST contain pyproject.toml and src/)
COPY pyproject.toml README.md /app/
COPY src /app/src

# Web UI layer
COPY webui /app/webui

# Install dependencies and your package from local source
RUN pip install --no-cache-dir --upgrade pip &&     pip install --no-cache-dir flask gunicorn &&     pip install --no-cache-dir .

# Optional defaults; can be overridden by .env
ENV DEFAULT_LIBRARY="movies" DEFAULT_THRESHOLD="0.66" DEFAULT_USER="" PORT="8080"
EXPOSE 8080

# Start gunicorn
CMD ["gunicorn", "-b", "0.0.0.0:8080", "webui.app:app"]
