FROM python:3.12-slim
RUN pip install --no-cache-dir aiohttp==3.12.15
COPY proxy.py /proxy.py
EXPOSE 8080
CMD ["python", "/proxy.py"]
