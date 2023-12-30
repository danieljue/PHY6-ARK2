
Switch to WSL
run this to build from source code, it will also re-download all the dependencies though.  Takes time.
Make sure you have internet access.

docker compose build --no-cache


Then to run in detached mode, 

docker compose up -d


As one command:

docker compose build --no-cache && docker compose up -d


https://www.youtube.com/watch?v=zkMRWDQV4Tg
docker build -t appimagename .
docker run -d -p 8000:8000 appimagename


