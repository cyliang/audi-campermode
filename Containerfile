FROM python:3.13.12-slim@sha256:f1927c75e81efd1e091dbd64b6c0ecaa5630b38635a3d1c04034ac636e1f94c8
WORKDIR /app
LABEL org.opencontainers.image.title="Audi Camper Mode" org.opencontainers.image.licenses="MIT"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/src CAMPER_DATA_DIR=/data
COPY requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir -r /app/requirements.lock
COPY src/audi_campermode/ /app/src/audi_campermode/
COPY LICENSE /app/LICENSE
COPY THIRD_PARTY_NOTICES.md /app/THIRD_PARTY_NOTICES.md
COPY LICENSES/ /app/LICENSES/
RUN chmod -R a+rX /app/src && mkdir /data && chown 10001:10001 /data && chmod 700 /data
USER 10001:10001
EXPOSE 8080
ENTRYPOINT ["python", "-m", "audi_campermode"]
# serve starts all UI/MCP/camper capabilities; startup itself sends no Audi requests.
CMD ["serve", "--host", "0.0.0.0"]
