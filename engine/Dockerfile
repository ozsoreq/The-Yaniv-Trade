FROM python:3.13-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 DATA_DIR=/data
COPY pyproject.toml ./
COPY yaniv ./yaniv
RUN pip install --no-cache-dir ".[r2]"
EXPOSE 8000
CMD ["yaniv", "serve", "--host", "0.0.0.0", "--port", "8000"]
