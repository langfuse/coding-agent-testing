FROM python:3.12-slim
RUN pip install --no-cache-dir aiohttp==3.12.15 httpx==0.28.1
COPY *.py task.json /srv/
WORKDIR /srv
EXPOSE 3000
CMD ["python", "/srv/server.py"]
