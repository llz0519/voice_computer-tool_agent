# computer_agent.py (V13 - 超时与AI摘要最终版)

import asyncio
import threading
import queue
import functools
import json
import os
import openai
import re

from typing import Optional, List, Dict, Any
from concurrent.futures import ThreadPoolExecutor
from playwright.async_api import async_playwright, Browser, Page
from browser_use import Agent
from browser_use.llm import ChatOpenAI

import config
from shared_queues import q1_queue, q2_queue
from computer_interface import send_status_to_voice_agent
from typing import Tuple

# 新增：经验记录
try:
    import config
    from experience_store import append_experience
except Exception:
    append_experience = None

class ComputerAgent:
    def __init__(self):
        self.stop_event = threading.Event()
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._start_event_loop, daemon=True)
        self.browser: Optional[Browser] = None
        self.page: Optional[Page] = None
        self.internal_task_queue = queue.Queue()
        self.is_busy = False
        self.browser_ready = threading.Event()
        # 为摘要Agent创建一个专用的客户端
        self.summarizer_client = openai.OpenAI(api_key=config.OPENAI_API_KEY, base_url=config.OPENAI_BASE_URL)

    def _is_observation_goal(self, goal: str) -> bool:
        """
        依据目标语义判断是否为"观察/提取字段"类任务，避免仅依赖"提取/extract"关键词。
        """
        if not goal:
            return False
        g = goal.lower()
        observation_keywords = [
            "提取", "extract", "观察", "查看", "看看", "需要填写", "有哪些字段",
            "list", "scan", "identify fields", "表单字段", "输入框"
        ]
        return any(k in g for k in observation_keywords)

    def _looks_like_observation(self, summary: str) -> bool:
        """
        从AI摘要内容判断是否更像是观察结果（包含字段/输入相关描述）。
        """
        if not summary:
            return False
        s = summary.lower()
        observation_signals = [
            "字段", "输入框", "表单", "需要填写", "labels", "inputs", "fields", "form"
        ]
        return any(k in s for k in observation_signals)

    async def _dom_observation_snapshot(self) -> Optional[str]:
        """DOM兜底：直接扫描常见输入元素与label文本，返回简单清单。"""
        try:
            js = """
            (()=>{
                const labels = Array.from(document.querySelectorAll('label')).map(l=> (l.textContent||'').trim()).filter(Boolean);
                const inputs = Array.from(document.querySelectorAll('input, select, textarea'));
                const fields = inputs.map(el=>{
                    const type = el.tagName.toLowerCase() + (el.type?`[${el.type}]`:'' );
                    let labelText = '';
                    if (el.id) {
                        const lab = document.querySelector(`label[for="${el.id}"]`);
                        if (lab) labelText = (lab.textContent||'').trim();
                    }
                    if (!labelText) {
                        const p = el.closest('label');
                        if (p) labelText = (p.textContent||'').trim();
                    }
                    return {type, label: labelText};
                });
                return JSON.stringify({labels, fields});
            })()
            """
            data = await self.page.evaluate(js)
            return data
        except Exception:
            return None

    def _summarize_result_with_agent(self, final_result: Any) -> str:
        """
        调用一个AI Agent来读取和总结 browser_use 的原始日志。
        """
        print("--- 开始使用AI代理进行摘要提取 ---")
        try:
            raw_log = str(final_result)
            prompt = config.SUMMARIZER_PROMPT.format(log_text=raw_log)
            
            response = self.summarizer_client.chat.completions.create(
                model=config.LARGE_LLM_MODEL, # 使用 gpt-4.1-mini 作为摘要模型
                messages=[{"role": "user", "content": prompt}],
                temperature=0.0,
                max_tokens=500,
            )
            summary = response.choices[0].message.content.strip()
            # 简单的清洗，去除可能存在的Markdown标记
            if summary.startswith("```json"):
                summary = summary[7:]
            if summary.startswith("```"):
                summary = summary[3:]
            if summary.endswith("```"):
                summary = summary[:-3]
            
            print(f"--- AI代理提取摘要成功: {summary} ---")
            return summary
        except Exception as e:
            print(f"[摘要错误] AI代理提取时发生异常: {e}")
            return "电脑助手已完成操作，但AI摘要提取失败。"

    def _start_event_loop(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self._run_tasks_loop())
        finally:
            self.loop.close()

    async def _initialize_browser_llm(self):
        if self.page:
            return
        print("💻 Computer Agent: 正在启动浏览器...")
        playwright = await async_playwright().start()
        self.browser = await playwright.chromium.launch(headless=False)
        context = await self.browser.new_context()
        self.page = await context.new_page()
        print("✅ Computer Agent: 浏览器和 LLM 已就绪。")
        self.browser_ready.set()

    async def _run_tasks_loop(self):
        await self._initialize_browser_llm()
        print("✅ Computer Agent: 任务执行循环已启动，等待指令...")

        while not self.stop_event.is_set():
            try:
                task = self.internal_task_queue.get(timeout=0.5)
                task_id = task.get("task_id")
                try:
                    self.is_busy = True
                    task_type = task.get("type")
                    print(f"🦾 Computer Agent: 收到新任务 (类型: {task_type}, ID: {task_id})")

                    if task_type == "goal":
                        goal = task.get("goal")
                        print(f"🦾 Computer Agent: 开始执行目标 -> '{goal}'")
                        llm_client = ChatOpenAI(model=config.COMPUTER_AGENT_MODEL, temperature=0.0, api_key=config.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY"), base_url=config.OPENAI_BASE_URL or os.getenv("OPENAI_BASE_URL"))
                        # 如果目标中包含 URL，先导航
                        import re
                        url_match = re.search(r"https?://[\w\.-:/#?=&%]+", goal)
                        if url_match:
                            target_url = url_match.group(0)
                            try:
                                print(f"🌐 Computer Agent: 发现URL，正在导航 -> {target_url}")
                                await self.page.goto(target_url, wait_until="domcontentloaded")
                                print("🌐 Computer Agent: 页面初步加载完成。")
                            except Exception as nav_e:
                                print(f"⚠️ Computer Agent: 导航到 {target_url} 失败: {nav_e}")
                        agent_instance = Agent(page=self.page, task=goal, llm=llm_client, extraction_model=llm_client)
                        
                        print("⏳ Computer Agent: 为主要任务设置90秒超时...")
                        final_result = await asyncio.wait_for(agent_instance.run(), timeout=90.0)

                        summary = self._summarize_result_with_agent(final_result)
                        # 若判断不出观察且目标像观察，则做DOM兜底扫描增强稳定性
                        if (self._is_observation_goal(goal) and not self._looks_like_observation(summary)):
                            snapshot = await self._dom_observation_snapshot()
                            if snapshot:
                                summary = f"{summary}\n[DOM快照] {snapshot}"
                        print(f"📄 Computer Agent: 目标 '{goal}' 完成，发送由AI生成的精准摘要: {summary}")

                        # 更稳健的观察判断：目标语义或摘要内容均可触发 OBSERVATION_RESULT
                        if self._is_observation_goal(goal) or self._looks_like_observation(summary):
                            send_status_to_voice_agent(task_id, "OBSERVATION_RESULT", summary)
                        else:
                            send_status_to_voice_agent(task_id, "EXECUTION_SUCCESS", f"操作 '{goal}' 已成功完成。")
                            # 记录经验：目标+操作序列（这里以摘要和目标为主，ops来源于 browser_use 不易直接拿到，先存空或摘要）
                            if append_experience is not None and getattr(config, 'ENABLE_EXPERIENCE_PLANNER', False):
                                try:
                                    append_experience(
                                        task_text=str(goal),
                                        ops=[],
                                        dom_context={"url": await self.page.evaluate("location.href"), "summary": summary},
                                        success=True,
                                        cost={"llm_calls": 1}
                                    )
                                except Exception as log_e:
                                    print(f"⚠️  记录经验失败: {log_e}")

                    elif task_type == "info":
                        info_list = task.get("info_list", [])
                        print(f"🦾 Computer Agent: 开始处理信息包，包含 {len(info_list)} 项。")
                        llm_client = ChatOpenAI(model=config.COMPUTER_AGENT_MODEL, temperature=0.0, api_key=config.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY"), base_url=config.OPENAI_BASE_URL or os.getenv("OPENAI_BASE_URL"))
                        field_names = []
                        for info_item in info_list:
                            field_name = info_item.get("field_name")
                            user_info = info_item.get("user_info")
                            version = info_item.get("version", 0)
                            # 过滤无效项，避免后续字符串/JS注入异常
                            if not isinstance(field_name, str) or not field_name.strip() or user_info is None:
                                print(f"⚠️  跳过无效信息项: field_name={field_name}, user_info={user_info}")
                                continue
                            # 版本检查：忽略过期写入
                            # 保底：若未携带版本则视为新版本（避免被0比较吞掉）
                            if version is None or version == 0:
                                version = 1
                            try:
                                key = f"_fv_{field_name}"
                                # 使用页面绑定属性缓存最新版本（作用域在单页）
                                latest_version = await self.page.evaluate("(k)=>window[k]||0", key)
                                if int(version) <= int(latest_version):
                                    print(f"⏭️  忽略过期版本: field={field_name}, v={version} <= latest={latest_version}")
                                    continue
                                await self.page.evaluate("(k,v)=>window[k]=v", key, int(version))
                            except Exception as ve:
                                print(f"⚠️  版本检查异常: {ve}")
                            field_names.append(field_name)
                            # 针对日期类字段，给出更精确的一次性赋值指令，避免逐字符导致格式错乱
                            date_keywords = ["日期", "出发", "到达", "生日", "date", "departure", "arrival"]
                            if any(k.lower() in (field_name or '').lower() for k in date_keywords):
                                # 进一步统一分隔符
                                safe_value = str(user_info).replace('/', '-').strip()
                                print(f"   -> 直接JS设置日期字段 '{field_name}' = {safe_value}")
                                try:
                                    # 更稳健的候选查找：优先label→id→name/placeholder→类型
                                    await self.page.evaluate(
                                        """
                                        (arg)=>{
                                            const labelText = String(arg.labelText||'');
                                            const value = String(arg.value||'');
                                            const targetLabelText = labelText.replace(/\s/g,'');
                                            let input = null;
                                            const labels = Array.from(document.querySelectorAll('label'));
                                            for (const lab of labels) {
                                                const txt = (lab.textContent||'').replace(/\s/g,'');
                                                if (txt.includes(targetLabelText)) {
                                                    const forId = lab.getAttribute('for');
                                                    if (forId) input = document.getElementById(forId);
                                                    if (!input) input = lab.querySelector('input');
                                                    break;
                                                }
                                            }
                                            // id/name/placeholder/aria-label 辅助匹配
                                            if (!input) {
                                                const all = Array.from(document.querySelectorAll('input[type=date],input'));
                                                input = all.find(el=>{
                                                    const nm = (el.getAttribute('name')||'').toLowerCase();
                                                    const ph = (el.getAttribute('placeholder')||'').replace(/\s/g,'');
                                                    const al = (el.getAttribute('aria-label')||'').replace(/\s/g,'');
                                                    return nm.includes('date') || ph.includes(targetLabelText) || al.includes(targetLabelText);
                                                }) || document.querySelector('input[type=date]');
                                            }
                                            if (input) {
                                                input.focus();
                                                try {document.execCommand('selectAll');} catch(e) {}
                                                input.value = value;
                                                input.dispatchEvent(new Event('input', {bubbles:true}));
                                                input.dispatchEvent(new Event('change', {bubbles:true}));
                                            }
                                        }
                                        """,
                                        {"labelText": field_name, "value": safe_value}
                                    )
                                    # 读取值确认
                                    confirmed_value = await self.page.evaluate("document.querySelector('input[type=date]') ? document.querySelector('input[type=date]').value : 'N/A'")
                                    print(f"   -> 日期字段写入确认: {confirmed_value}")
                                except Exception as js_e:
                                    print(f"⚠️  JS直接写入日期失败: {js_e}，回退使用智能Agent。")
                                    sub_task_goal = f"在标签为 '{field_name}' 的输入框或表单字段中填入 '{safe_value}' (一次性完整输入, 不逐字符)"
                                    print(f"   -> 执行子任务回退: {sub_task_goal}")
                                    agent_instance = Agent(page=self.page, task=sub_task_goal, llm=llm_client, extraction_model=llm_client)
                                    print(f"⏳ Computer Agent: 为子任务 '{field_name}' 设置45秒超时...")
                                    raw_result = await asyncio.wait_for(agent_instance.run(), timeout=45.0)
                                    print(f"📜 子任务原始结果日志片段(前300字符): {str(raw_result)[:300]}")
                            else:
                                sub_task_goal = f"在标签为 '{field_name}' 的输入框或表单字段中填入 '{user_info}'"
                                print(f"   -> 执行子任务: {sub_task_goal}")
                                agent_instance = Agent(page=self.page, task=sub_task_goal, llm=llm_client, extraction_model=llm_client)
                                print(f"⏳ Computer Agent: 为子任务 '{field_name}' 设置45秒超时...")
                                raw_result = await asyncio.wait_for(agent_instance.run(), timeout=45.0)
                                # 打印一部分原始日志，便于诊断异常输入步骤
                                print(f"📜 子任务原始结果日志片段(前300字符): {str(raw_result)[:300]}")

                        print(f"📄 Computer Agent: 信息包处理完成。")
                        safe_names = [str(n) if n is not None else "" for n in field_names]
                        joined = '、'.join(safe_names)
                        send_status_to_voice_agent(task_id, "EXECUTION_SUCCESS", f"已成功为您填写 '{joined}' 信息。")
                        # 记录经验：将 info_list 视为一次成功的小任务
                        if append_experience is not None and getattr(config, 'ENABLE_EXPERIENCE_PLANNER', False):
                            try:
                                append_experience(
                                    task_text=f"填写字段: {joined}",
                                    ops=[{"type":"fill","field":n} for n in safe_names],
                                    dom_context={"url": await self.page.evaluate("location.href")},
                                    success=True,
                                    cost={"llm_calls": 1}
                                )
                            except Exception as log_e:
                                print(f"⚠️  记录经验失败: {log_e}")

                except asyncio.TimeoutError:
                    error_message = f"任务 '{task.get('goal') or task.get('info_list')}' 执行超时，可能已陷入无限循环。"
                    print(f"❌ Computer Agent: {error_message}")
                    if task_id:
                        send_status_to_voice_agent(task_id, "EXECUTION_FAILURE", error_message)
                except Exception as e:
                    print(f"❌ Computer Agent: 任务执行失败 (ID: {task_id})，错误: {e}")
                    if task_id:
                        send_status_to_voice_agent(task_id, "EXECUTION_FAILURE", f"任务执行失败，错误: {e}")
                
                finally:
                    self.is_busy = False
                    self.internal_task_queue.task_done()
                    print("✅ Computer Agent: 已空闲, 可以接受新任务。")

            except queue.Empty:
                continue
    
    def _main_loop_thread(self):
        self.browser_ready.wait()
        while not self.stop_event.is_set():
            try:
                message = q1_queue.get(timeout=0.5)
                task_id = message.get("task_id")
                msg_type = message.get("type")
                payload = message.get("payload")
                if not payload:
                    continue
                if msg_type == "goal":
                    goal_description = payload.get("goal")
                    if goal_description:
                        self.internal_task_queue.put({"task_id": task_id, "goal": goal_description, "type": "goal"})
                elif msg_type == "info":
                    info_list = payload.get("info_list")
                    if info_list:
                        self.internal_task_queue.put({"task_id": task_id, "info_list": info_list, "type": "info"})
            except queue.Empty:
                continue

    def start(self):
        self.thread.start()
        main_loop_thread = threading.Thread(target=self._main_loop_thread, daemon=True)
        main_loop_thread.start()

    def stop(self):
        self.stop_event.set()
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=2)
        if self.browser:
            try:
                if not self.loop.is_closed():
                    self.loop.run_until_complete(self.browser.close())
                else:
                    asyncio.run(self.browser.close())
            except Exception as e:
                print(f"💻 Computer Agent: 关闭浏览器时出错: {e}")