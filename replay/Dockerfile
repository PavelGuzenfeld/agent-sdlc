FROM python:3.12-slim
RUN pip install --no-cache-dir pytest pytest-cov pyyaml numpy ast-grep-cli==0.45.3 nltk
RUN apt-get update && apt-get install -y --no-install-recommends git rsync && python -m nltk.downloader -d /usr/share/nltk_data wordnet && chmod -R a+rX,go-w /usr/share/nltk_data && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -y --no-install-recommends jq && rm -rf /var/lib/apt/lists/*
