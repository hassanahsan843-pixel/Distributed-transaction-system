# The same PostgreSQL as the server, with a small program that keeps copies in object storage
ARG POSTGRES_IMAGE
FROM ${POSTGRES_IMAGE}
# `gosu` changes the user at the start of a server, and this is none
RUN apk upgrade --no-cache && apk add --no-cache python3 py3-boto3 && rm -f /usr/local/bin/gosu && mkdir /work && chown postgres:postgres /work
COPY infrastructure/backup/backup.py /usr/local/lib/backup.py
USER postgres
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "/usr/local/lib/backup.py"]
CMD ["run"]
