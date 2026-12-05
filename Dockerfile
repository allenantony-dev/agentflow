# One image for both the API and the worker; docker-compose picks the command.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app
WORKDIR /app

# Dependencies get their own layer (from pyproject.toml only), so code edits don't reinstall them.
COPY pyproject.toml .
RUN pip install --no-cache-dir $(python -c "import tomllib; print(' '.join(tomllib.load(open('pyproject.toml', 'rb'))['project']['dependencies']))")

COPY . .
RUN useradd --create-home agentflow
USER agentflow
