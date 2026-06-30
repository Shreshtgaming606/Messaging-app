FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app
COPY app.py /app/app.py
COPY static /app/static

RUN useradd --create-home --shell /usr/sbin/nologin omnicore \
    && mkdir -p /app/data \
    && chown -R omnicore:omnicore /app

USER omnicore
EXPOSE 8000

CMD ["python", "app.py"]
