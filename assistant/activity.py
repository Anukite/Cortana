from collections import deque
from datetime import datetime

class ActivityLog:
    def __init__(self):
        self.entries = deque(maxlen=30)

    def add(self, category, message):
        self.entries.appendleft({
            "time": datetime.now().astimezone().strftime("%H:%M:%S"),
            "category": category,
            "message": message
        })

    def recent(self, limit=8):
        return list(self.entries)[:limit]
