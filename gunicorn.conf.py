"""Production server config, sized for a 1 GB VPS.

    gunicorn -c gunicorn.conf.py app.main:app

Each env var overrides its default, so a bigger box only needs WEB_CONCURRENCY.
"""

import os

bind = os.getenv("BIND", "0.0.0.0:8000")
worker_class = "uvicorn.workers.UvicornWorker"
# Async workers each serve many requests at once; 2 is plenty for this load and
# saves ~90 MB per worker dropped versus 4.
workers = int(os.getenv("WEB_CONCURRENCY", "2"))

# Import the app once in the master so workers share its pages copy-on-write.
preload_app = True

timeout = 60
graceful_timeout = 30
keepalive = 5

# Recycle workers periodically so slow memory growth can't accumulate.
max_requests = 1000
max_requests_jitter = 200


def post_fork(server, worker):
    # With preload_app the engine is built in the master; never let forked
    # workers share its pooled sockets.
    from app.core.db import engine

    engine.dispose(close=False)
