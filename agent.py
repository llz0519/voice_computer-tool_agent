# agent.py (V3 - 工具权限控制最终版)

import threading
import queue
import time
import io
import wave
import openai
import json
import uuid
from typing import Optional
import re
from datetime import datetime

import config
from audio_handler import AudioHandler
from llm_handler import LLMHandler
from tts_handler import TTSHandler
from computer_interface import send_goal_to_computer_agent, send_info_to_computer_agent
from typing import List, Dict

# 新增：经验驱动规划
try:
    from experience_planner import build_recommended_plan, render_system_hint
except Exception:
    build_recommended_plan = None
    def render_system_hint(plan, goal_text, dom_hint):
        if not plan:
            return ""
        return f"[经验规划] 推荐步骤: {plan}; 目标: {goal_text}"

class VoiceAgent:
    def __init__(self):
        self.large_llm_client = openai.OpenAI(api_key=config.OPENAI_API_KEY, base_url=config.OPENAI_BASE_URL)
        self.small_llm_client = openai.OpenAI(api_key="ollama", base_url=config.OLLAMA_BASE_URL)
        
        self.interrupt_event = threading.Event()
        self.stop_event = threading.Event()
        self.user_speech_queue = queue.Queue()
        
        self.conversation_history = [{"role": "system", "content": config.SYSTEM_PROMPT}]
        self.current_task_id: Optional[str] = None
        self.thinking_lock = threading.RLock()
        
        # 新增：跟踪ComputerAgent执行状态
        self.waiting_for_computer = False
        self.last_sent_fields = []  # 记录最后发送的字段，用于追踪进度
        
        self.tools = [
            {"type": "function", "function": {"name": "send_goal_to_computer_agent", "description": "向电脑Agent发送一个全新的、高级别的任务目标。", "parameters": {"type": "object", "properties": { "goal_description": { "type": "string", "description": "对用户目标的清晰描述。"}}, "required": ["goal_description"]}}},
            {"type": "function", "function": {"name": "send_info_to_computer_agent", "description": "当用户提供一个或多个具体信息点时，用此工具将它们打包回复给电脑Agent。", "parameters": {"type": "object", "properties": { "info_list": { "type": "array", "description": "一个包含用户信息对象的列表，每个对象都应包含'field_name'和'user_info'。", "items": { "type": "object", "properties": { "field_name": { "type": "string", "description": "字段名，例如'姓名'。"}, "user_info": { "type": "string", "description": "用户提供的、经过严格清洗和格式化的具体信息（例如，将'二十岁'转为'20'）。"}}, "required": ["field_name", "user_info"]}}}, "required": ["info_list"]}}}
        ]
        
        self.audio_handler = AudioHandler(on_speech_start=self.on_speech_start, on_speech_end=self.on_speech_end)
        self.llm_handler = LLMHandler(self.large_llm_client)
        self.tts_handler = TTSHandler(self.large_llm_client)

        # 失败回执节流，防止短时间内连续工具风暴
        self._last_failure_at = 0.0
        self.failure_throttle_s = 1.5
        # 连续失败自动重观察
        self.recent_failure_count = 0
        self.reobserve_threshold = 2
        self.reobserve_throttle_s = 10.0
        self._last_reobserve_at = 0.0
        # 软等待：待派发信息队列（在等待电脑回执时缓存其他字段）
        self.pending_info_queue = []
        self.pending_max_len = 20
        # 字段版本控制：避免迟到回执覆盖新值
        self.field_versions = {}

        self.main_thread = threading.Thread(target=self._main_loop, daemon=True)
        self.computer_message_watcher_thread = threading.Thread(target=self._computer_message_watcher, daemon=True)
    
    def _execute_tool_call(self, tool_call):
        # 兼容 dict 结构的工具调用
        try:
            tool_name = tool_call["function"]["name"]
            tool_args = json.loads(tool_call["function"]["arguments"]) if tool_call["function"].get("arguments") else {}
        except Exception as e:
            return f"工具调用解析失败: {e}"
        
        if self.current_task_id is None:
            self.current_task_id = str(uuid.uuid4())

        if tool_name == "send_goal_to_computer_agent":
            goal = tool_args.get("goal_description")
            print(f"🛠️ 电话Agent: 派发新目标 -> '{goal}' (ID: {self.current_task_id})")
            return send_goal_to_computer_agent(self.current_task_id, goal)
        
        elif tool_name == "send_info_to_computer_agent":
            info_list = tool_args.get("info_list", [])
            # 在派发前进行字段值规范化（目前重点：日期）
            normalized_info_list = []
            incoming_field_names = []
            for item in info_list:
                field_name = item.get("field_name", "")
                user_info = item.get("user_info", "")
                # 规则化槽位识别：根据值判别可能的字段类别并纠偏
                corrected_field = field_name
                normalized_value = self._normalize_field_value(field_name, user_info)
                # 使用配置驱动的槽位规则进行纠偏
                corrected_field = self._apply_slot_rules(field_name, normalized_value)
                if normalized_value != user_info:
                    print(f"🔧 规范化字段: {field_name} | 原值: {user_info} -> 标准值: {normalized_value}")
                if corrected_field != field_name:
                    print(f"🧭 字段纠偏: {field_name} -> {corrected_field}")
                normalized_info_list.append({"field_name": corrected_field, "user_info": normalized_value})
                incoming_field_names.append(corrected_field)
            
            # 软等待策略：若正在等待电脑且不是同字段覆盖，则入队等待
            if self.waiting_for_computer:
                overlap = bool(set(incoming_field_names) & set(self.last_sent_fields))
                if not overlap:
                    if len(self.pending_info_queue) >= self.pending_max_len:
                        print("⚠️ 待派发队列已满，丢弃最早的一项以保证新指令不丢失。")
                        self.pending_info_queue.pop(0)
                    self.pending_info_queue.append(normalized_info_list)
                    print(f"🧺 软等待: 正在等待电脑回执，新的信息包已入队 -> {incoming_field_names}，队列长度: {len(self.pending_info_queue)}")
                    return "信息已进入待派发队列，将在当前步骤完成后自动执行。"
                else:
                    print(f"🧭 覆盖同字段: 等待期间收到相同字段，立即派发覆盖 -> {incoming_field_names}")
            
            # 记录发送的字段，设置等待状态
            self.last_sent_fields = [item["field_name"] for item in normalized_info_list]
            self.waiting_for_computer = True
            versioned_list = self._attach_versions(normalized_info_list)
            print(f"🛠️ 电话Agent: 派发信息包 -> {versioned_list} (ID: {self.current_task_id})")
            print(f"⏳ 等待电脑Agent完成字段填写: {self.last_sent_fields}")
            return send_info_to_computer_agent(self.current_task_id, versioned_list)
            
        return f"未知工具: {tool_name}"

    def _attach_versions(self, info_list):
        """为每个字段附加自增版本号，避免旧回执覆盖新值。"""
        out = []
        for item in info_list:
            name = item.get("field_name", "")
            current = self.field_versions.get(name, 0) + 1
            self.field_versions[name] = current
            new_item = dict(item)
            new_item["version"] = current
            out.append(new_item)
        return out

    def _apply_slot_rules(self, field_name: str, value: str) -> str:
        """根据 config.SLOT_RULES 对(字段名,值)进行纠偏，返回最终字段名。"""
        try:
            rules = getattr(config, "SLOT_RULES", [])
        except Exception:
            rules = []
        name_lower = (field_name or "").lower()
        result_name = field_name
        for rule in rules:
            rtype = rule.get("type")
            slot_name = rule.get("slot_name") or field_name
            keywords = [str(k).lower() for k in rule.get("field_keywords", [])]
            # 如果本就属于该类字段，直接保持
            if any(k in name_lower for k in keywords):
                continue
            if rtype == "date":
                looks_like_date = self._parse_date_to_standard(value) is not None
                if looks_like_date:
                    result_name = slot_name
                    break
            elif rtype == "regex":
                pattern = rule.get("value_pattern")
                if pattern:
                    try:
                        if re.fullmatch(pattern, str(value).strip()):
                            result_name = slot_name
                            break
                    except re.error:
                        continue
        return result_name

    # ======================== 直派辅助：软等待复用 ========================
    def _send_info_with_soft_wait(self, info_list):
        #         如果你希望“只保留同字段的最新一条”
        # 可以在入队前做去重/合并：发现队列里已存在同字段项，则替换为最新值（不新增）。这样能减少中间“反复写”的动作，更干净。
        if self.current_task_id is None:
            self.current_task_id = str(uuid.uuid4())
        normalized = []
        incoming_fields = []
        for item in info_list:
            fname = item.get("field_name", "")
            val = item.get("user_info", "")
            val_norm = self._normalize_field_value(fname, val)
            corrected = self._apply_slot_rules(fname, val_norm)
            normalized.append({"field_name": corrected, "user_info": val_norm})
            incoming_fields.append(corrected)

        if self.waiting_for_computer:
            overlap = bool(set(incoming_fields) & set(self.last_sent_fields))
            if not overlap:
                if len(self.pending_info_queue) >= self.pending_max_len:
                    print("⚠️ 待派发队列已满，丢弃最早的一项以保证新指令不丢失。")
                    self.pending_info_queue.pop(0)
                self.pending_info_queue.append(normalized)
                print(f"🧺 软等待(直派): 入队 -> {incoming_fields}，队列长度: {len(self.pending_info_queue)}")
                return
            else:
                print(f"🧭 覆盖同字段(直派): 立即派发 -> {incoming_fields}")

        self.last_sent_fields = incoming_fields
        self.waiting_for_computer = True
        versioned = self._attach_versions(normalized)
        print(f"🛠️ 电话Agent(直派): 派发信息包 -> {versioned} (ID: {self.current_task_id})")
        send_info_to_computer_agent(self.current_task_id, versioned)

    def _fast_extract_info(self, text: str):
        """基于简单规则的快速槽位提取（当前支持：年龄/日期）。返回 info_list 或 None。"""
        t = (text or "").strip()
        if not t:
            return None
        # 年龄：匹配“年龄…(数字/中文数字/两位以内)”
        m = re.search(r"年龄[是为]?(\d{1,2})", t)
        if m:
            return [{"field_name": "年龄", "user_info": m.group(1)}]
        # 常见“我xx岁/今年xx岁”
        m2 = re.search(r"(\d{1,2})\s*岁", t)
        if m2:
            return [{"field_name": "年龄", "user_info": m2.group(1)}]
        # 日期：模糊匹配后交给日期解析器判断
        if any(k in t for k in ["年", "月", "-", "/", "."]):
            norm = self._parse_date_to_standard(t)
            if norm:
                return [{"field_name": "出发日期", "user_info": norm}]
        return None

    def on_speech_start(self):
        if self.tts_handler.is_speaking():
            print("🎤 用户开始说话，清空AI语音队列并打断...")
            self.interrupt_event.set()
            self.tts_handler.stop_current_playback()
            self.tts_handler.clear_queue()
        
    def on_speech_end(self, audio_data):
        self.user_speech_queue.put(audio_data)
    
    def _is_valid_interrupt(self, text: str) -> bool:
        try:
            print(f"🕵️  安检员(小模型): 正在分析打断文本的有效性...")
            prompt = config.INTERRUPT_PROMPT.format(text=text)
            response = self.small_llm_client.chat.completions.create(
                model=config.SMALL_LLM_MODEL,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=10,
                timeout=3
            )
            decision = response.choices[0].message.content.strip().lower()
            if "interrupt" in decision:
                print(f"✅ 安检员(小模型): 判断为有效打断。内容: '{text}'")
                return True
            else:
                print(f"❌ 安检员(小模型): 判断为无效打断(噪音/口头禅)，已忽略。内容: '{text}'")
                return False
        except Exception as e:
            print(f"⚠️ 安检员(小模型): 判断时出错 ({e})，为安全起见，默认视为有效打断。")
            return True
    
    def _is_correction_request(self, text: str) -> bool:
        """检测用户输入是否是修改/纠正请求"""
        correction_keywords = [
            "错了", "填错", "不对", "不是", "修改", "更正", "改成", "改为", 
            "重新", "错误", "纠正", "不对的", "写错", "输错", "弄错",
            "应该是", "其实是", "实际上是", "更改", "订正"
        ]
        text_lower = text.lower()
        for keyword in correction_keywords:
            if keyword in text_lower:
                print(f"🚨 检测到修改请求关键词: '{keyword}' in '{text}'")
                return True
        return False

    def _main_loop(self):
        while not self.stop_event.is_set():
            try:
                audio_data = self.user_speech_queue.get(block=True, timeout=1)
                
                # 先转录音频，不需要锁
                user_text = ""
                try:
                    user_text = self._transcribe(audio_data)
                    print(f"🤫 [主循环-转录完成]: \"{user_text}\"")
                except Exception as e:
                    print(f"❌ [主循环]: 音频转录失败: {e}，已忽略本次输入。")
                    continue 

                if not user_text or not user_text.strip():
                    continue 
                
                was_interrupted = self.interrupt_event.is_set()
                if was_interrupted:
                    if not self._is_valid_interrupt(user_text):
                        self.interrupt_event.clear()
                        continue
                
                # 检测是否是修改请求
                is_correction = self._is_correction_request(user_text)
                
                # 锁内仅更新会话与TTS清理，锁外调用LLM以提升并发与实时性
                with self.thinking_lock:
                    # 快速槽位提取：若明确提供了结构化字段（如年龄），直接按软等待策略派发，减少对LLM的依赖
                    fast_info = self._fast_extract_info(user_text)
                    if fast_info:
                        print(f"⚡ 解析到结构化字段，走直派路径 -> {fast_info}")
                        self._send_info_with_soft_wait(fast_info)
                        # 直派后仅做简短播报，不再触发本轮LLM工具（避免双重派发）
                        self.conversation_history.append({"role": "assistant", "content": "好的，已为您处理该信息，请稍候确认。"})
                        continue
                    if is_correction:
                        # 修改请求需要立即处理
                        print(f"🚨 [主循环-紧急修改]: 用户说: '{user_text}'")
                        # 清空当前的TTS队列
                        self.tts_handler.stop_current_playback()
                        self.tts_handler.clear_queue()
                        # 添加特殊标记让LLM知道这是修改请求
                        marked_text = f"[紧急修改请求] {user_text}"
                        self.conversation_history.append({"role": "user", "content": marked_text})
                    else:
                        print(f"💬 [主循环-确认指令]: 用户说: '{user_text}'")
                        self.conversation_history.append({"role": "user", "content": user_text})

                self._trigger_large_llm(allow_tool_calls=True)

            except queue.Empty:
                continue

    def _computer_message_watcher(self):
        from shared_queues import q2_queue
        while not self.stop_event.is_set():
            try:
                message = q2_queue.get(timeout=0.5)
                payload = message.get('payload', '')
                print(f"📬 电话Agent: 收到电脑回执: {payload}")
                
                # 检查是否是执行成功消息
                if "EXECUTION_SUCCESS" in payload:
                    self.waiting_for_computer = False
                    print(f"✅ 电脑Agent已完成字段填写: {self.last_sent_fields}")
                    self.last_sent_fields = []
                    self.recent_failure_count = 0
                    # 自动继续派发队列中的下一组信息
                    if self.pending_info_queue:
                        try:
                            next_info = self.pending_info_queue.pop(0)
                            versioned_info = self._attach_versions(next_info)
                            self.last_sent_fields = [item.get("field_name", "") for item in versioned_info]
                            self.waiting_for_computer = True
                            print(f"➡️ 自动继续: 派发队列中的下一组信息 -> {self.last_sent_fields}")
                            send_info_to_computer_agent(self.current_task_id or str(uuid.uuid4()), versioned_info)
                            # 将自动派发行为记录到会话，提升可观测性
                            with self.thinking_lock:
                                self.conversation_history.append({
                                    "role": "assistant",
                                    "content": f"[系统自动继续] 已派发下一组字段：{', '.join(self.last_sent_fields)}"
                                })
                        except Exception as cont_e:
                            print(f"⚠️ 自动继续派发失败: {cont_e}")
                elif "EXECUTION_FAILURE" in payload:
                    # 失败也要解除等待状态，允许继续派发纠正任务
                    self.waiting_for_computer = False
                    print(f"⚠️  电脑Agent执行失败，解除等待状态，保留待修正字段: {self.last_sent_fields}")
                    # 记录失败时间用于节流（并保存旧值供本次allow判断）
                    self._prev_failure_at = getattr(self, "_last_failure_at", 0.0)
                    self._last_failure_at = time.time()
                    # 累计失败次数并考虑自动触发重观察
                    self.recent_failure_count += 1
                    if self.recent_failure_count >= self.reobserve_threshold and (time.time() - self._last_reobserve_at) >= self.reobserve_throttle_s:
                        try:
                            # 确保有任务ID
                            if self.current_task_id is None:
                                self.current_task_id = str(uuid.uuid4())
                            reobserve_goal = "请在当前已打开的页面上进行一次'仅观察'任务：提取所有需要用户填写的表单输入字段及对应标签文本，返回字段清单。不要进行填写或点击操作。"
                            print("🔁 触发自动重观察: ", reobserve_goal)
                            send_goal_to_computer_agent(self.current_task_id, reobserve_goal)
                            # 设置等待提示
                            self.waiting_for_computer = True
                            self.last_sent_fields = ["页面字段清单"]
                            self._last_reobserve_at = time.time()
                            self.recent_failure_count = 0
                            # 触发重观察时，清空待派发队列，避免队列不断积压旧意图
                            self.pending_info_queue.clear()
                        except Exception as auto_e:
                            print(f"⚠️ 自动重观察触发异常: {auto_e}")
                elif "OBSERVATION_RESULT" in payload:
                    # 观察完成后清理等待提示，避免误导为“等待字段填写”
                    self.waiting_for_computer = False
                    self.last_sent_fields = []
                    self.recent_failure_count = 0
                    # 观察完成后，如有排队信息，自动继续
                    if self.pending_info_queue:
                        try:
                            next_info = self.pending_info_queue.pop(0)
                            versioned_info = self._attach_versions(next_info)
                            self.last_sent_fields = [item.get("field_name", "") for item in versioned_info]
                            self.waiting_for_computer = True
                            print(f"➡️ 自动继续: 观察后派发队列中的下一组信息 -> {self.last_sent_fields}")
                            send_info_to_computer_agent(self.current_task_id or str(uuid.uuid4()), versioned_info)
                            with self.thinking_lock:
                                self.conversation_history.append({
                                    "role": "assistant",
                                    "content": f"[系统自动继续] 观察后派发下一组字段：{', '.join(self.last_sent_fields)}"
                                })
                        except Exception as cont_e:
                            print(f"⚠️ 自动继续派发失败: {cont_e}")

                with self.thinking_lock:
                    print("📬 电话Agent: 已获得思考锁，正在处理电脑回执...")
                    self.interrupt_event.set() 
                    self.tts_handler.stop_current_playback()
                    self.tts_handler.clear_queue()
                    
                    self.conversation_history.append({"role": "user", "content": f"[FROM_COMPUTER_AGENT] {payload}"})
                # 失败时允许工具调用，便于立即派发纠正/重试任务；
                # 首次失败允许立即工具（以进入本函数前的失败时间为基准），
                # 后续短时间失败才会被节流。
                now = time.time()
                is_failure = "EXECUTION_FAILURE" in payload
                allow_tools = is_failure and (now - getattr(self, "_prev_failure_at", 0.0)) >= self.failure_throttle_s
                self._trigger_large_llm(allow_tool_calls=allow_tools)

            except queue.Empty:
                continue

    def _transcribe(self, audio_data):
        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wf:
            wf.setnchannels(config.AUDIO_CHANNELS)
            wf.setsampwidth(2)
            wf.setframerate(config.AUDIO_SAMPLING_RATE)
            wf.writeframes(audio_data)
        wav_buffer.seek(0)
        wav_buffer.name = "audio.wav"
        transcription = self.large_llm_client.audio.transcriptions.create(model=config.STT_MODEL, file=wav_buffer)
        return transcription.text

    def _trigger_large_llm(self, allow_tool_calls: bool = True): # <--- 【改造】增加权限参数
        try:
            self.tts_handler.clear_queue()
            self.interrupt_event.clear()
            
            # 如果正在等待ComputerAgent，添加与软等待一致的提示信息
            if self.waiting_for_computer and self.last_sent_fields:
                waiting_msg = (
                    f"[系统提示：正在等待电脑Agent完成以下字段：{', '.join(self.last_sent_fields)}。"
                    f"若用户提供的是同一字段的新值，请立即覆盖并派发；其他字段请先记录到队列，待本次完成后自动派发。]"
                )
                temp_history = self.conversation_history + [{"role": "system", "content": waiting_msg}]
            else:
                temp_history = self.conversation_history
            
            # 在对LLM发起请求前，尝试注入“经验驱动推荐规划”作为 system 提示
            if getattr(config, 'ENABLE_EXPERIENCE_PLANNER', False) and build_recommended_plan is not None:
                try:
                    # 从最近一条用户消息中推断当前高层目标文本
                    goal_text = ""
                    for msg in reversed(self.conversation_history):
                        if msg.get("role") == "user":
                            goal_text = msg.get("content", "")
                            break
                    # 这里没有直接DOM摘要，退化为None/空
                    recommended_plan = build_recommended_plan(goal_text, dom_hint={}) if goal_text else []
                    system_hint = render_system_hint(recommended_plan, goal_text, {})
                    if system_hint:
                        temp_history = [{"role": "system", "content": system_hint}] + temp_history
                except Exception as e:
                    print(f"⚠️  注入经验规划提示失败: {e}")

            # 【改造】根据权限参数决定是否给LLM工具
            active_tools = self.tools if allow_tool_calls else None
            response_stream = self.llm_handler.get_llm_response_stream(history=temp_history, tools=active_tools)

            full_response_text = ""
            tool_calls = []
            
            for chunk_type, content in response_stream:
                if self.interrupt_event.is_set():
                    print("🧠 LLM处理器: 检测到打断事件，终止生成。")
                    break
                if chunk_type == "text":
                    self.tts_handler.play_audio_stream(content, self.interrupt_event)
                    full_response_text += content
                elif chunk_type == "tool_call":
                    tool_calls.append(content)
            
            if tool_calls and not self.interrupt_event.is_set():
                tool_call = tool_calls[0]
                result = self._execute_tool_call(tool_call)
                assistant_message = {"role": "assistant", "content": full_response_text or None}
                if tool_calls:
                   assistant_message["tool_calls"] = tool_calls  # 直接存放字典

                self.conversation_history.append(assistant_message)
                self.conversation_history.append({
                    "role": "tool",
                    "tool_call_id": tool_call.get("id"),
                    "name": tool_call.get("function", {}).get("name"),
                    "content": result
                })
                
                # 【核心改造】在处理完工具结果后，只允许LLM说话，不允许再连续调用工具
                self._trigger_large_llm(allow_tool_calls=False)
                return

            if not self.interrupt_event.is_set():
                self.tts_handler.wait_for_completion()

            if not self.interrupt_event.is_set() and full_response_text.strip():
                self.conversation_history.append({"role": "assistant", "content": full_response_text.strip()})
        finally:
            self.interrupt_event.clear()

    # ======================== 新增: 字段值规范化工具 ========================
    def _normalize_field_value(self, field_name: str, value: str) -> str:
        """对特定字段的用户输入进行规范化，目前支持:
    1. 日期: 识别如 2025年8月26日 / 2025/8/26 / 2025-08-26 / 8月26日 / 08/26 等，并标准化为 YYYY-MM-DD (HTML date 输入标准)。
        如果缺少年份，默认使用当前年份；如果解析失败，返回原值。
        2. （可扩展）可在此添加其他字段清洗逻辑。
        """
        if not value:
            return value

        # 仅在字段名包含常见日期关键词时尝试（中文/英文）
        date_keywords = ["日期", "出发", "到达", "生日", "date", "departure", "arrival"]
        if any(k.lower() in field_name.lower() for k in date_keywords):
            norm = self._parse_date_to_standard(value)
            return norm or value
        return value

    def _parse_date_to_standard(self, text: str) -> Optional[str]:
        """将各种形式的中文/数字日期解析为 YYYY-MM-DD。失败返回 None。"""
        raw = text.strip()
        # 去掉可能的空格、顿号
        raw = raw.replace("年 ", "年").replace("月 ", "月").replace("日", "日")

        # 常见格式正则提取 (包含中文)
        patterns = [
            r"^(?P<y>20\d{2})[年/-](?P<m>\d{1,2})[月/-](?P<d>\d{1,2})日?$",   # 2025年8月26日 / 2025-8-26 / 2025/8/26
            r"^(?P<m>\d{1,2})[月/-](?P<d>\d{1,2})日?$",                        # 8月26日 / 8-26 / 8/26 （缺少年份）
            r"^(?P<y>20\d{2})(?P<m>\d{2})(?P<d>\d{2})$",                      # 20250826
            r"^(?P<y>20\d{2})[.](?P<m>\d{1,2})[.](?P<d>\d{1,2})$",            # 2025.8.26
        ]

        for pat in patterns:
            m = re.match(pat, raw)
            if m:
                groups = m.groupdict()
                y = groups.get("y")
                mth = groups.get("m")
                d = groups.get("d")
                if not y:
                    y = str(datetime.now().year)
                try:
                    date_obj = datetime(year=int(y), month=int(mth), day=int(d))
                    return date_obj.strftime("%Y-%m-%d")
                except Exception:
                    return None

        # 尝试用 datetime.strptime 猜测若包含分隔符
        candidate_formats = [
            "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%m-%d", "%m/%d", "%m.%d"
        ]
        for fmt in candidate_formats:
            try:
                dt = datetime.strptime(raw, fmt)
                year = dt.year if "%Y" in fmt else datetime.now().year
                return f"{year:04d}-{dt.month:02d}-{dt.day:02d}"
            except ValueError:
                continue
        # 追加: 中文数字日期（例: 二零二五年八月二十六日 / 八月二十六日）
        cn_num_map = {"零":0,"〇":0,"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9}
        def cn_to_int(s):
            # 处理 1-99，结构如"二十六" "十六" "二十" "二" "二十五"
            if not s:
                return None
            total = 0
            if "十" in s:
                parts = s.split("十")
                if parts[0] == '':
                    total += 1*10
                else:
                    total += cn_num_map.get(parts[0], 0)*10
                if len(parts) > 1 and parts[1] != '':
                    total += cn_num_map.get(parts[1], 0)
            else:
                # 单个数字
                total = 0
                for ch in s:
                    if ch in cn_num_map:
                        total = total*10 + cn_num_map[ch]
                    else:
                        return None
            return total if 0 < total <= 99 else None

        # 优先匹配完整四位中文年份，避免被较短的“二零/二〇”抢先匹配
        m_cn_full = re.match(r"^(?:(\d{4}|[零〇一二三四五六七八九]{4})年)?([一二三四五六七八九十两零〇]{1,3})月([一二三四五六七八九十两零〇]{1,3})日?$", raw)
        if m_cn_full:
            year_part, m_part, d_part = m_cn_full.groups()
            year = None
            if year_part:
                # 处理纯中文年份: 二零二五
                if re.fullmatch(r"[零〇一二三四五六七八九]{4}", year_part):
                    digits = ''.join(str(cn_num_map.get(c, '')) for c in year_part)
                    year = int(digits)
                elif year_part.isdigit():
                    year = int(year_part)
                else:
                    # 二零 这种不完整直接忽略
                    year = datetime.now().year
            else:
                year = datetime.now().year
            month_i = cn_to_int(m_part)
            day_i = cn_to_int(d_part)
            if month_i and day_i:
                try:
                    dt = datetime(year=year, month=month_i, day=day_i)
                    return dt.strftime("%Y-%m-%d")
                except Exception:
                    pass
        return None

    def start(self):
        print("🚀 Voice Agent: 正在启动...")
        self.audio_handler.start()
        self.main_thread.start()
        self.computer_message_watcher_thread.start()

    def stop(self):
        print("🛑 Voice Agent: 正在停止...")
        self.stop_event.set()
        self.audio_handler.stop()
        self.tts_handler.cleanup()
        if self.main_thread.is_alive():
            self.main_thread.join()
        if self.computer_message_watcher_thread.is_alive():
            self.computer_message_watcher_thread.join()
        print("🛑 Voice Agent: 已完全停止。")