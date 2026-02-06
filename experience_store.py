import os
import json
import threading
import time
import config

_write_lock = threading.RLock()

def append_experience(task_text, ops, dom_context, success: bool, cost: dict):
    item = {
        "task_text": task_text,
        "ops": ops or [],
        "dom_context": dom_context or {},
        "success": bool(success),
        "cost": cost or {},
        "ts": int(time.time())
    }
    os.makedirs(os.path.dirname(config.EXP_STORE_PATH), exist_ok=True)
    line = json.dumps(item, ensure_ascii=False)
    with _write_lock:
        with open(config.EXP_STORE_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")

def stream_experiences():
    path = config.EXP_STORE_PATH
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except Exception:
                continue


