import sys
import json
import platform
import urllib.request
import psutil

def check_ollama():
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=1) as resp:
            data = json.loads(resp.read().decode())
            models = [m["name"] for m in data.get("models", [])]
            return {"running": True, "models": models}
    except Exception:
        return {"running": False, "models": []}

def get_stats():
    ram = psutil.virtual_memory()
    disk = psutil.disk_usage("D:\\")
    return {
        "os": f"{platform.system()} {platform.release()}",
        "cpu_percent": psutil.cpu_percent(interval=0.2),
        "ram_used_gb": round(ram.used / (1024**3), 1),
        "ram_total_gb": round(ram.total / (1024**3), 1),
        "ram_percent": ram.percent,
        "disk_free_gb": round(disk.free / (1024**3), 1),
        "ollama": check_ollama()
    }

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "stats"
    if cmd == "stats":
        print(json.dumps(get_stats(), ensure_ascii=False))