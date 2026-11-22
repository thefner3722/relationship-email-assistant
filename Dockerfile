# Release candidate image for the Relationship Email Assistant (Milestone 4).
# Default command: the web app on the public Enron demo data, so a reviewer needs no Gmail account. Run steps are in the README.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first, in their own layer: a code change then rebuilds in seconds, without reinstalling packages.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# The demo database is built from the processed Enron data that is in the repository. No API key and no private mail are involved.
# Keys and Gmail tokens are never copied into the image (.dockerignore); they are passed in when the container starts.
RUN python sync/make_demo_db.py /app/demo.db
ENV ASSISTANT_DB=/app/demo.db ASSISTANT_EVAL_DB=/app/sync/enron_eval.db

EXPOSE 5058
WORKDIR /app/sync
# 0.0.0.0 so the published port is reachable from the host; on your own computer the app listens on 127.0.0.1 only.
CMD ["python", "webapp.py", "--me", "vince.kaminski@enron.com,j.kaminski@enron.com,vkaminski@aol.com", "--port", "5058", "--host", "0.0.0.0"]
