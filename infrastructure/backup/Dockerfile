# The same PostgreSQL as the server, with a small program that keeps copies in object storage
ARG POSTGRES_IMAGE
FROM ${POSTGRES_IMAGE}
RUN apk add --no-cache python3 py3-boto3 && mkdir /work && chown postgres:postgres /work
COPY infrastructure/backup/backup.py /usr/local/lib/backup.py
USER postgres
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "/usr/local/lib/backup.py"]
CMD ["run"]
