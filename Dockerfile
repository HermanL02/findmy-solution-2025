FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FINDMY_DATA_DIR=/data

WORKDIR /app

COPY track_location/requirements.txt ./
RUN pip install -r requirements.txt

# Code only. The iCloud sign-in and the database URI are supplied at run
# time (the /data volume and the environment); nothing secret is in the image.
COPY track_location/app.py track_location/login.py track_location/icloud_session.py ./

RUN useradd --create-home --uid 1000 tracker \
    && mkdir /data && chown tracker:tracker /data
USER tracker
VOLUME /data

EXPOSE 5000

HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/', timeout=5)" || exit 1

CMD ["python", "app.py"]
