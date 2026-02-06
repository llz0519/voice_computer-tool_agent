# test_date_main.py (日期测试专用版本)

import time
from agent import VoiceAgent
from computer_agent import ComputerAgent
from local_server import start_static_server, stop_static_server

def main():
    """专门用于测试日期填写功能的主函数"""
    
    # 使用测试前端页面
    TARGET_URL = "http://127.0.0.1:1517/TestFrontend/index.html"
    httpd, _server_thread = start_static_server(port=1517, directory=".")
    
    voice_agent = VoiceAgent()
    computer_agent = ComputerAgent()

    try:
        voice_agent.start()
        computer_agent.start()
        
        print("\n🧪 日期测试系统正在启动...")
        print("=" * 60)
        print("📋 测试目标: 验证语音助手填写日期的准确性")
        print("🎯 期望结果: 日期应显示为 YYYY-MM-DD 格式")
        print("⚠️  常见错误: 202509/02/06 等异常格式")
        print("=" * 60)
        print("按 Ctrl+C 停止测试\n")
        
        computer_agent.browser_ready.wait(20)
        if not computer_agent.browser_ready.is_set():
            print("❌ 电脑Agent浏览器启动超时，程序退出。")
            return
            
        time.sleep(2)

        # 【测试专用】简化的初始指令，专门针对日期测试页面
        initial_user_prompt = f"打开测试网页 {TARGET_URL} ，看看需要填写什么信息。"
        
        print(f"🚀 自动启动测试：'{initial_user_prompt}'")
        print("\n📌 接下来请通过语音说：")
        print("   '出发日期2025年9月26日' 或 '出发日期九月二十六号'")
        print("   然后观察页面上的日期是否正确显示\n")
        
        voice_agent.conversation_history.append({"role": "user", "content": initial_user_prompt})
        voice_agent._trigger_large_llm()
        
        # 等待用户语音输入和测试
        while True:
            time.sleep(1)

    except KeyboardInterrupt:
        print("\n\n🛑 检测到 Ctrl+C，正在停止测试系统...")
    finally:
        voice_agent.stop()
        computer_agent.stop()
        stop_static_server(httpd)
        print("\n✅ 日期测试系统已完全退出。")

if __name__ == "__main__":
    main()
