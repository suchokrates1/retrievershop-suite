# gunicorn.conf.py
import os
import fcntl
import tempfile

bind = "0.0.0.0:8000"
workers = 6  # Optimal for N100 (4 cores) with I/O-heavy operations
worker_class = 'sync'  # Standard synchronous worker
timeout = 120  # Worker timeout in seconds
keepalive = 5  # Keep-alive connections
graceful_timeout = 30  # Graceful worker restart timeout


def post_worker_init(worker):
    """Hook called after worker is initialized - start scheduler only in first worker."""

    if os.environ.get("DISABLE_SCHEDULERS") == "1":
        worker.log.warning(
            f"Worker {worker.pid}: DISABLE_SCHEDULERS=1 - pomijam start schedulerow tla"
        )
        return

    # Use lock file to ensure only ONE worker starts the scheduler
    lock_file = os.path.join(tempfile.gettempdir(), "magazyn_scheduler.lock")
    
    fd = os.open(lock_file, os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        # Blokada zyje tak dlugo jak worker, wiec fd zostaje otwarty.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        worker.log.info(f"Worker {worker.pid} skipped scheduler (already running in another worker)")
        return

    from magazyn.factory import _app_instance
    from magazyn.services.app_runtime import start_gunicorn_worker_runtime

    if _app_instance:
        start_gunicorn_worker_runtime(_app_instance, worker.log, worker.pid)
