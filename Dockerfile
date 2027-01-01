# Norsk Mealie-konverter — Rydd, oversett og konverter oppskrifter til Mealie.
# SPDX-License-Identifier: AGPL-3.0-or-later
FROM python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8090

WORKDIR /app
COPY oppskrift.py /app/oppskrift.py
COPY web/app.py /app/app.py
RUN chmod 644 /app/oppskrift.py /app/app.py

USER 65534:65534
EXPOSE 8090

# alpine-imaget har verken curl eller wget; bruk python3/urllib.
HEALTHCHECK --interval=30s --timeout=5s --retries=3 --start-period=10s \
    CMD python3 -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8090')+'/helse', timeout=3)"

CMD ["python3", "app.py"]
