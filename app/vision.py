"""户型图 / 房源截图的多模态解读。

设计取舍（16GB 内存的 M2）：
- 视觉模型（qwen3-vl:8b，约 6.1GB）与文本模型（qwen3.5，约 6.6GB）同时常驻会挤爆内存，
  所以视觉调用结束后用较短的 keep_alive 让它尽快卸载，文本分析再加载主模型。
- 视觉模型只负责“看图说话”，不做投资判断；结论仍交给文本模型 + 评分引擎，
  避免一次多模态输出被当成权威结论。
"""
from __future__ import annotations

import base64
import binascii
import re
import time
from typing import Any

from .config import settings
from .llm import llm

DATA_URL_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,", re.I)

SYSTEM_PROMPT = """你是房地产户型图分析助手。你只根据用户提供的图片内容作答，
不猜测图片中看不到的信息，不做投资建议。

必须严格按下面的顺序输出（中文 Markdown），不要增删章节：

### 图上可见文字
逐条抄录图上出现的所有文字与标注：房间名、尺寸、面积、层高、朝向标识、“北”/N、
以及图下方的说明文字。抄不到的写“未发现”。

### 户型概况
几室几厅几卫、建筑面积/套内面积（用你在上一节抄到的数字，图上有就必须写出来）

### 朝向判断
先说明有没有找到指北针（通常在四个角落，带箭头并标有“北”或 N），并写出箭头指向图面的哪个方向
（如“箭头朝上，即图上方为北”）。
判断朝向必须依据窗的位置：窗在外墙的哪一侧，该房间就朝哪个方向；逐个房间说明其窗在哪一面。
没有外窗的房间（如暗卫）写“无外窗，不讨论朝向”，不要给出朝向。
图注里的“南北通透”“全明户型”等营销用语只能标注为“图注声明”，不得当作已核实结论。

### 动线与分区
入户动线、公私分区（客厅/餐厅/厨房/阳台为公区，卧室/卫生间为私区）、餐厨关系

### 结构性问题
暗卫/暗厅/暗房、异形空间、长走廊、面宽过窄、承重墙限制、阳台功能不足；
每条都要指出判断依据（如“卫生间四面均为内墙，无外窗”）

### 空间利用
可拆改潜力、可增加收纳的位置、家具尺度的合理性。
注意：暗卫是因为外墙没有窗，拆室内隔墙无法让它变成明卫（除非外墙可开窗），不得给出这类建议。

### 图上无法确认
只列图上确实没有信息的项（如外机位、管道井、窗高、实际层高）。
禁止推断它们“可能在哪里”。

写作纪律：
1. 先抄录再结论：凡是图上有数字或文字的，必须原样引用，不得改写、不得写成“无标注”。
2. 推断必须标注“推断”，且不得与“图上可见文字”冲突。
3. 只描述图上结构，不判断值不值得买 —— 买不买由后续分析环节给出。
4. 不写图片之外的市场、政策、价格信息。
5. 全文不超过 480 字。"""


class VisionError(RuntimeError):
    pass


def _trim(value: str) -> tuple[str, str]:
    """把 data URL 或裸 base64 统一成 (mime, base64)。"""
    match = DATA_URL_RE.match(value.strip())
    if match:
        return match.group(1).lower(), DATA_URL_RE.sub("", value.strip())
    return "image/png", value.strip()


def analyze_image(image: str, question: str = "", model: str | None = None) -> dict[str, Any]:
    if not image:
        raise VisionError("图片内容为空")

    mime, payload = _trim(image)
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise VisionError(f"图片数据不是有效的 base64：{exc}") from exc

    size_mb = len(raw) / 1024 / 1024
    if size_mb > settings.vision_max_image_mb:
        raise VisionError(
            f"图片 {size_mb:.1f}MB 超过上限 {settings.vision_max_image_mb:.0f}MB，请先压缩"
        )

    active_model = model or settings.vision_model
    prompt = "请按系统要求解读这张户型图。"
    if question.strip():
        prompt += f"\n用户额外关注：{question.strip()}"
    # qwen3-vl 在本机 Ollama 上带 thinking 渲染器，思考会吃掉 token 预算，
    # 预算不足时 content 直接为空，所以按模型类型给不同上限。
    budget = 1800 if "qwen3-vl" in active_model else 1100

    started = time.time()
    try:
        text = llm.chat(
            [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt, "images": [payload]},
            ],
            temperature=0.2,
            max_tokens=budget,
            model=active_model,
            keep_alive=settings.vision_keep_alive,
        )
    except Exception as exc:
        raise VisionError(f"视觉模型调用失败：{exc}") from exc

    return {
        "ok": True,
        "model": active_model,
        "mime": mime,
        "size_mb": round(size_mb, 2),
        "elapsed": round(time.time() - started, 1),
        "text": text,
    }


__all__ = ["analyze_image", "VisionError"]
