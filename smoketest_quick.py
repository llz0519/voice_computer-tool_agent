"""
最小冒烟测试脚本（无需语音）。

功能：
- 启动本地静态服务器与 ComputerAgent；
- 发送一个 goal 打开示例页面；
- 依次发送若干 info 字段（包含日期）；
- 打印来自 ComputerAgent 的标准化回执；
- 结束后优雅退出。

用法：
  python smoketest_quick.py
"""

import time
import uuid
from computer_agent import ComputerAgent
from local_server import start_static_server, stop_static_server
from shared_queues import q1_queue, q2_queue


def main():
    httpd, _t = start_static_server(port=1520, directory=".")
    target_url = "http://127.0.0.1:1520/Frontend/index.html"

    ca = ComputerAgent()
    ca.start()

    task_id = str(uuid.uuid4())

    # 1) 发送观察/打开页面
    q1_queue.put({
        "task_id": task_id,
        "type": "goal",
        "payload": {"goal": f"打开网页 {target_url} 并提取需要填写的字段"}
    })

    # 等浏览器就绪
    ca.browser_ready.wait(15)
    time.sleep(2)

    # 2) 发送信息包（可按需增删）
    infos = [
        {"field_name": "出发日期", "user_info": "2025年9月26日"},
        {"field_name": "目的地", "user_info": "上海浦东国际机场"},
        {"field_name": "姓名", "user_info": "张三"},
    ]
    q1_queue.put({
        "task_id": task_id,
        "type": "info",
        "payload": {"info_list": infos}
    })

    # 3) 打印回执，直到成功或超时
    deadline = time.time() + 40
    try:
        while time.time() < deadline:
            try:
                msg = q2_queue.get(timeout=1.0)
                print("[SMOKETEST][Q2]", msg.get("payload"))
                payload = msg.get("payload", "")
                if any(k in payload for k in ["EXECUTION_SUCCESS", "EXECUTION_FAILURE"]):
                    break
            except Exception:
                pass
    finally:
        ca.stop()
        stop_static_server(httpd)


if __name__ == "__main__":
    main()


