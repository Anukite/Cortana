from datetime import datetime

def get_time():
    """Return the computer's local date and time."""
    return datetime.now().astimezone().isoformat(timespec="seconds")
