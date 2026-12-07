# The preview's test image: Playwright with Chromium, pytest, and Python for the fence check. The VM has no
# internet, so everything the tests need is inside this image. Same versions as the old preview.sh.
FROM mcr.microsoft.com/playwright/python:v1.49.0-noble
RUN pip install --no-cache-dir pytest==8.3.4 pytest-playwright==0.6.2 playwright==1.49.0
