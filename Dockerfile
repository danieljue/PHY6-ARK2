# multi stage to build tube archivist
# build python wheel, download and extract ffmpeg, copy into final image


# First stage to build python wheel
FROM python:3.11.8-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential gcc libldap2-dev libsasl2-dev libssl-dev git \
    libpq-dev gdal-bin libgdal-dev


# install requirements
COPY ./tubearchivist/requirements.txt /requirements.txt
RUN pip install --user -r requirements.txt

# build ffmpeg
FROM python:3.11.8-slim-bookworm as ffmpeg-builder

ARG TARGETPLATFORM

COPY docker_assets/ffmpeg_download.py ffmpeg_download.py
RUN python ffmpeg_download.py $TARGETPLATFORM

# cache the word2vec model in its own stage: nothing here depends on the
# requirements, so a pip change no longer forces a 1.6 GB re-download
FROM python:3.11.8-slim-bookworm as embeddings
RUN pip install --no-cache-dir gensim==4.3.2 scipy==1.10.1 && \
    python -c "import gensim.downloader as api; api.load('word2vec-google-news-300')"

# build final image
FROM python:3.11.8-slim-bookworm as tubearchivist

ARG INSTALL_DEBUG

ENV PYTHONUNBUFFERED 1

# copy build requirements
COPY --from=builder /root/.local /root/.local
ENV PATH=/root/.local/bin:$PATH

# copy ffmpeg
COPY --from=ffmpeg-builder ./ffmpeg/ffmpeg /usr/bin/ffmpeg
COPY --from=ffmpeg-builder ./ffprobe/ffprobe /usr/bin/ffprobe

# install distro packages needed
RUN apt-get clean && apt-get -y update && apt-get -y install --no-install-recommends \
    nginx \
    atomicparsley \
    curl libpq-dev gdal-bin libgdal-dev \
    xz-utils && rm -rf /var/lib/apt/lists/*
    
# gdal-bin needed for django leaflet 
# https://stackoverflow.com/questions/52396635/how-to-add-gdal-in-docker
# Might also need binutils libgdal-dev 
# need GDAL_LIBRARY_PATH?

# word embeddings for the related-terms strategy, copied from the cache stage
COPY --from=embeddings /root/gensim-data /root/gensim-data


# install patched ffmpeg build, default to linux64
RUN if [ "$TARGETPLATFORM" = "linux/arm64" ] ; then \
    curl -s https://api.github.com/repos/yt-dlp/FFmpeg-Builds/releases/latest \
        | grep browser_download_url \
        | grep ".*master.*linuxarm64.*tar.xz" \
        | cut -d '"' -f 4 \
        | xargs curl -L --output ffmpeg.tar.xz ; \
    else \
    curl -s https://api.github.com/repos/yt-dlp/FFmpeg-Builds/releases/latest \
        | grep browser_download_url \
        | grep ".*master.*linux64.*tar.xz" \
        | cut -d '"' -f 4 \
        | xargs curl -L --output ffmpeg.tar.xz ; \
    fi && \
    tar -xf ffmpeg.tar.xz --strip-components=2 --no-anchored -C /usr/bin/ "ffmpeg" && \
    tar -xf ffmpeg.tar.xz --strip-components=2 --no-anchored -C /usr/bin/ "ffprobe" && \
    rm ffmpeg.tar.xz

# install debug tools for testing environment
RUN if [ "$INSTALL_DEBUG" ] ; then \
        apt-get -y update && apt-get -y install --no-install-recommends \
        vim htop bmon net-tools iputils-ping procps \
        && pip install --user ipython pytest pytest-django \
    ; fi

# make folders
RUN mkdir /cache /youtube /app

# copy config files
COPY docker_assets/nginx.conf /etc/nginx/sites-available/default
RUN sed -i 's/^user www\-data\;$/user root\;/' /etc/nginx/nginx.conf

# copy application into container
COPY ./tubearchivist /app
COPY ./docker_assets/run.sh /app
COPY ./docker_assets/uwsgi.ini /app

# volumes
VOLUME /cache
VOLUME /youtube

# start
WORKDIR /app
EXPOSE 8000

RUN chmod +x ./run.sh

CMD ["./run.sh"]
