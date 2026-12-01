"""In-memory session event log, shown in the Log window."""
import datetime
import threading

from .constants import DEBUG


EVENT_LOG = []

EVENT_LOG_LOCK = threading.Lock()

def log_event(message):
    """Append a timestamped line to the in-memory event log."""
    line = f"{datetime.datetime.now().strftime('%H:%M:%S')}  {message}"
    with EVENT_LOG_LOCK:
        EVENT_LOG.append(line)
    if DEBUG:
        print(f"LOG: {line}")

def get_event_log_text():
    with EVENT_LOG_LOCK:
        return "\n".join(EVENT_LOG)

def clear_event_log():
    """Empty the in-memory event log (Log window Clear button)."""
    with EVENT_LOG_LOCK:
        EVENT_LOG.clear()
