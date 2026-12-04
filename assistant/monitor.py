import os
import platform
import psutil

def get_system_stats():
    memory = psutil.virtual_memory()
    disk = psutil.disk_usage(os.path.abspath(os.sep))
    return {
        "cpu_percent": psutil.cpu_percent(interval=0.15),
        "ram_percent": memory.percent,
        "ram_used_gb": round((memory.total - memory.available) / (1024 ** 3), 1),
        "ram_total_gb": round(memory.total / (1024 ** 3), 1),
        "disk_percent": disk.percent,
        "platform": platform.system(),
        "computer": platform.node() or "Local computer"
    }
