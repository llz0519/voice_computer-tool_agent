import math
from typing import List, Dict, Any

import config
from experience_store import stream_experiences

_embedder = None

def _ensure_embedder():
    global _embedder
    if _embedder is not None:
        return _embedder
    backend = (config.EMBEDDING_BACKEND or "openai").lower()
    if backend == "openai":
        import openai
        _embedder = openai.OpenAI(api_key=config.OPENAI_API_KEY, base_url=config.OPENAI_BASE_URL)
    else:
        # 延迟加载 sentence-transformers
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer(config.LOCAL_EMBEDDING_MODEL)
    return _embedder

def vectorize(text: str) -> List[float]:
    if not text:
        return []
    backend = (config.EMBEDDING_BACKEND or "openai").lower()
    emb = _ensure_embedder()
    if backend == "openai":
        res = emb.embeddings.create(model=config.OPENAI_EMBEDDING_MODEL, input=text)
        return list(res.data[0].embedding)
    else:
        vec = emb.encode([text])[0]
        return vec.tolist() if hasattr(vec, 'tolist') else list(vec)

def cosine(u: List[float], v: List[float]) -> float:
    if not u or not v or len(u) != len(v):
        return -1.0
    dot = sum(a*b for a,b in zip(u,v))
    nu = math.sqrt(sum(a*a for a in u))
    nv = math.sqrt(sum(b*b for b in v))
    if nu == 0 or nv == 0:
        return -1.0
    return dot/(nu*nv)

def pick_best_plan(candidates: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    success = [e for e in candidates if e.get("success")]
    if success:
        success.sort(key=lambda e: (e.get("cost", {}).get("llm_calls", 99), -e.get("ts", 0)))
        return success[0].get("ops", [])
    return []

def align_ops_to_current_dom(plan: List[Dict[str, Any]], dom_hint: Dict[str, Any]) -> List[Dict[str, Any]]:
    # 简化：目前直接返回原计划；后续可基于 dom_hint 做 selector 对齐
    return [op for op in plan if isinstance(op, dict)]

def build_recommended_plan(user_goal: str, dom_hint: Dict[str, Any], k: int = 5) -> List[Dict[str, Any]]:
    if not user_goal:
        return []
    q = vectorize(user_goal)
    ranked = []
    for e in stream_experiences() or []:
        try:
            e_vec = e.get("embedding")
            if not e_vec:
                e_vec = vectorize(e.get("task_text", ""))
            sim = cosine(q, e_vec)
            ranked.append((sim, e))
        except Exception:
            continue
    ranked.sort(key=lambda x: x[0], reverse=True)
    topk = [e for _, e in ranked[:k]]
    plan = pick_best_plan(topk)
    return align_ops_to_current_dom(plan, dom_hint)

def render_system_hint(plan: List[Dict[str, Any]], goal_text: str, dom_hint: Dict[str, Any]) -> str:
    if not plan:
        return ""
    import json
    try:
        plan_json = json.dumps(plan, ensure_ascii=False)
    except Exception:
        plan_json = str(plan)
    return (
        "你是浏览器自动化专家。下面给你一个‘推荐规划’，它来自历史任务的成功轨迹，已尽量映射到当前页面。\n"
        f"- 推荐规划（仅供参考，可删改）：{plan_json}\n"
        f"- 用户原始目标：{goal_text}\n"
        f"- 当前页面观察摘要：{json.dumps(dom_hint or {}, ensure_ascii=False)}\n\n"
        "要求：\n"
        "1) 先用推荐规划作为起点，但必须以‘当前页面的真实DOM’为唯一依据进行验证与调整；\n"
        "2) 若推荐规划中选择器不存在或不匹配，优先用 label/占位符/附近文本进行稳健定位；\n"
        "3) 保持分步执行与可恢复性；每次仅调用一个工具；\n"
        "4) 若发现推荐规划不适用，请简短说明原因，并重新规划。"
    )


