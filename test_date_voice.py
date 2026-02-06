#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
日期填写测试脚本
用于验证语音助手填写日期的准确性
"""

import os
import time
import webbrowser
from pathlib import Path

def main():
    print("🗓️ 语音助手日期填写测试")
    print("=" * 50)
    
    # 获取测试页面路径
    current_dir = Path(__file__).parent
    test_page = current_dir / "test_simple_date.html"
    
    if not test_page.exists():
        print("❌ 错误: 找不到测试页面 test_simple_date.html")
        return
    
    # 转换为文件URL
    file_url = f"file:///{test_page.resolve().as_posix()}"
    print(f"📄 测试页面: {file_url}")
    print()
    
    print("📋 测试步骤:")
    print("1. 即将自动打开测试页面")
    print("2. 请启动语音助手 (python main.py)")
    print("3. 语音说: '打开网页 {} 并提取需要填写的字段'".format(file_url))
    print("4. 然后说: '出发日期2025年9月26日' (或其他日期)")
    print("5. 观察页面上的日期是否正确填写为 YYYY-MM-DD 格式")
    print()
    
    # 等待用户确认
    input("⏳ 按回车键打开测试页面...")
    
    try:
        # 打开测试页面
        webbrowser.open(file_url)
        print("✅ 测试页面已打开")
        print()
        
        print("🎯 测试要点:")
        print("- 页面只有一个'出发日期'字段")
        print("- 语音助手应该直接识别并填写这个字段")
        print("- 最终日期应显示为 YYYY-MM-DD 格式 (如: 2025-09-26)")
        print("- 页面会显示实时日志，记录填写过程")
        print()
        
        print("⚠️ 常见测试场景:")
        print("✓ 正确: '出发日期2025年9月26日' -> 2025-09-26")
        print("✓ 正确: '出发日期九月二十六号' -> 2025-09-26") 
        print("✗ 错误: 显示为 202509/02/06 或其他异常格式")
        print()
        
        print("🔍 调试信息:")
        print("- 查看浏览器控制台的规范化日志")
        print("- 观察是否出现 '异常检测' 或 '自动修正' 消息")
        print("- 如果依然出错，查看后端控制台的 '🔧 规范化字段' 日志")
        print()
        
        print("✨ 测试完成后，关闭语音助手并检查结果。")
        
    except Exception as e:
        print(f"❌ 打开页面失败: {e}")

if __name__ == "__main__":
    main()
