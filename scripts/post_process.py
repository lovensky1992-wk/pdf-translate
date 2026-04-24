#!/usr/bin/env python3
"""PDF 翻译后处理：修复 BabelDOC 翻译后 TOC 和 References 的格式问题。

用法:
    python3 post_process.py --original input.pdf --translated input-mono.pdf --output output.pdf
    python3 post_process.py --original input.pdf --translated input-mono.pdf --dry-run
"""

import argparse
import base64
import copy
import io
import json
import os
import re
import sys

import fitz  # PyMuPDF
import requests

# ── 常量 ────────────────────────────────────────────────────────────────────────

DEFAULT_API_BASE = "https://idealab.alibaba-inc.com/api/openai/v1"
DEFAULT_MODEL = "claude-sonnet-4-6"

LEADER_DOT = " . "  # TOC 中标题与页码之间的连接符
# BabelDOC 正文用 Source Han Serif CN，TOC 必须统一
TOC_FONT_PATH = os.path.expanduser("~/.cache/babeldoc/fonts/SourceHanSerifCN-Regular.ttf")
TOC_BOLD_FONT_PATH = os.path.expanduser("~/.cache/babeldoc/fonts/SourceHanSansCN-Bold.ttf")
TOC_FALLBACK_FONT = "helv"  # 回退字体

# ── LLM 翻译 ────────────────────────────────────────────────────────────────────


def llm_translate(texts: list[str], api_base: str, api_key: str, model: str,
                  system_prompt: str = "") -> list[str]:
    """批量调用 LLM 翻译文本。返回与 texts 等长的翻译结果列表。"""
    if not texts:
        return []

    numbered = "\n".join(f"{i+1}. {t}" for i, t in enumerate(texts))
    user_prompt = (
        "Translate the following English text items to Chinese. "
        "Keep the numbering. Return ONLY the translated lines, one per number. "
        "Do not add explanations.\n\n" + numbered
    )
    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})

    url = f"{api_base.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "max_tokens": 4096, "temperature": 0.3}

    resp = requests.post(url, headers=headers, json=payload, timeout=120)
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"].strip()

    # 解析编号行
    results = []
    for line in content.split("\n"):
        line = line.strip()
        m = re.match(r"^\d+\.\s*(.+)$", line)
        if m:
            results.append(m.group(1).strip())
    # 长度不匹配时用原文补齐
    while len(results) < len(texts):
        results.append(texts[len(results)])
    return results[:len(texts)]



def _resize_image_if_needed(image_bytes: bytes, max_pixels: int = 4_000_000) -> bytes:
    """如果图片像素数超过阈值，缩小到阈值以内。返回 JPEG bytes。"""
    try:
        from PIL import Image
    except ImportError:
        # 没装 Pillow，用 fitz 做缩放
        pix = fitz.Pixmap(image_bytes)
        w, h = pix.width, pix.height
        if w * h <= max_pixels:
            return image_bytes
        scale = (max_pixels / (w * h)) ** 0.5
        new_w, new_h = int(w * scale), int(h * scale)
        # fitz Pixmap 不支持缩放，返回原图并在调用方处理
        return image_bytes

    img = Image.open(io.BytesIO(image_bytes))
    w, h = img.size
    if w * h <= max_pixels:
        return image_bytes
    scale = (max_pixels / (w * h)) ** 0.5
    new_w, new_h = int(w * scale), int(h * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def vision_describe_image(image_bytes: bytes, api_base: str, api_key: str,
                          model: str, context: str = "") -> str:
    """用 Vision 模型理解图片内容，返回中文描述。大图自动缩小。"""
    # 大图缩小到 4MP 以内，避免 API 500 错误
    image_bytes = _resize_image_if_needed(image_bytes)
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    # 检测 MIME 类型
    if image_bytes[:8] == b'\x89PNG\r\n\x1a\n':
        mime = "image/png"
    elif image_bytes[:2] == b'\xff\xd8':
        mime = "image/jpeg"
    else:
        mime = "image/png"  # 默认

    messages = [
        {"role": "system", "content": (
            "你是学术论文图表翻译助手。用中文简要描述图表，必须控制在 120 字以内。"
            "格式：一句话概括图表主题 + 翻译图内最关键的英文标注（最多 5 个）。"
            "不要添加分析、评论或 Markdown 格式。纯文本输出。"
        )},
        {"role": "user", "content": [
            {"type": "text", "text": f"用120字以内简要描述这张图表并翻译关键标注。{context}"},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
        ]}
    ]

    url = f"{api_base.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    payload = {"model": model, "messages": messages, "max_tokens": 300, "temperature": 0.2}

    resp = requests.post(url, headers=headers, json=payload, timeout=120)
    resp.raise_for_status()
    return resp.json()["choices"][0]["message"]["content"].strip()


def extract_page_images(page: fitz.Page, min_size: int = 100) -> list[dict]:
    """提取页面上的光栅图信息。

    返回 [{xref, bbox, width, height, image_bytes}, ...]
    只返回尺寸 >= min_size 像素的图（过滤小图标/装饰图）。
    """
    doc = page.parent
    results = []
    for img_info in page.get_images(full=True):
        xref = img_info[0]
        try:
            base_image = doc.extract_image(xref)
            if not base_image or not base_image.get("image"):
                continue
            w, h = base_image["width"], base_image["height"]
            if w < min_size or h < min_size:
                continue
            # 获取图片在页面上的位置
            rects = page.get_image_rects(xref)
            if not rects:
                continue
            bbox = rects[0]  # 取第一个实例
            results.append({
                "xref": xref,
                "bbox": bbox,
                "width": w,
                "height": h,
                "image_bytes": base_image["image"],
                "ext": base_image.get("ext", "png"),
            })
        except Exception:
            continue
    return results


def add_image_annotation(page: fitz.Page, bbox: fitz.Rect, description: str,
                         font_size: float = 7.5):
    """在图片右上角添加 Popup Annotation（弹出批注）。

    点击图标弹出中文说明，不占用页面空间，不遮挡正文。
    支持 Preview / Acrobat / Foxit 等主流 PDF 阅读器。
    """
    # 图标位置：图片右上角，小块 20x20pt
    icon_size = 18
    icon_rect = fitz.Rect(
        bbox.x1 - icon_size - 4,
        bbox.y0 + 4,
        bbox.x1 - 4,
        bbox.y0 + 4 + icon_size,
    )

    # 截断描述保证弹窗显示完整（PDF Expert 等阅读器弹窗大小有限）
    if len(description) > 150:
        description = description[:147] + "..."
    # 移除可能导致阅读器显示异常的特殊字符
    description = description.replace("\u0000", "").replace("\ufffd", "")
    annot_content = f"[Chart] {description}"

    # 添加 Text Annotation（带弹出窗口）
    annot = page.add_text_annot(
        icon_rect.tl,  # 图标位置（左上角坐标）
        annot_content,
        icon="Note",  # 图标样式：Note/Comment/Help/Key/...
    )
    # 设置注释外观
    annot.set_colors(stroke=(0.2, 0.4, 0.8))  # 蓝色图标
    annot.set_opacity(0.85)
    annot.update()

    # 设置 popup 窗口大小（点击后弹出的文本框）
    popup_rect = fitz.Rect(
        bbox.x1 + 10,           # 图片右侧
        bbox.y0,
        min(bbox.x1 + 280, page.rect.width - 10),  # 宽 270pt
        min(bbox.y0 + 300, page.rect.height - 10),  # 高 300pt
    )
    annot.set_popup(popup_rect)  # 弹出窗口位置和大小
    annot.update()


def process_images(original: fitz.Document, translated: fitz.Document,
                   api_base: str, api_key: str, model: str,
                   skip_pages: list[int] = None, dry_run: bool = False) -> int:
    """处理光栅图内文字：用 Vision 模型理解图片并添加中文说明。

    Args:
        skip_pages: 要跳过的页码列表（0-indexed），如 TOC 和 Refs 页
        dry_run: 仅检测不处理

    Returns:
        处理的图片数量
    """
    skip_set = set(skip_pages or [])
    total_images = 0
    processed = 0

    for page_idx in range(translated.page_count):
        if page_idx in skip_set:
            continue

        page = translated[page_idx]
        images = extract_page_images(page, min_size=150)  # 过滤小图

        # 过滤多个 512x512 图标（同一页多个小图通常是装饰图标）
        if len(images) > 3:
            # 只保留最大的图片（按像素数）
            images = sorted(images, key=lambda x: x["width"] * x["height"], reverse=True)
            # 过滤掉尺寸完全相同的重复图（同一 xref 或同尺寸）
            seen_sizes = set()
            unique_images = []
            for img in images:
                size_key = (img["width"], img["height"])
                if size_key not in seen_sizes or img["width"] * img["height"] > 512*512:
                    unique_images.append(img)
                    seen_sizes.add(size_key)
            images = unique_images[:5]  # 每页最多 5 张大图

        if not images:
            continue

        total_images += len(images)

        if dry_run:
            for img in images:
                print(f"  📷 第 {page_idx+1} 页: {img['width']}x{img['height']} 图片 @ ({img['bbox'].x0:.0f},{img['bbox'].y0:.0f})")
            continue

        for img in images:
            try:
                # 获取图片上下文（周围的文字）
                context = ""
                blocks = page.get_text("dict")["blocks"]
                for block in blocks:
                    if block.get("type") == 0:  # 文本块
                        block_rect = fitz.Rect(block["bbox"])
                        # 找图片正上方或正下方的文字（可能是图标题）
                        if (abs(block_rect.y1 - img["bbox"].y0) < 30 or
                            abs(block_rect.y0 - img["bbox"].y1) < 30):
                            for line in block.get("lines", []):
                                for span in line.get("spans", []):
                                    context += span.get("text", "") + " "

                context = context.strip()[:200]  # 截取前 200 字符
                ctx_hint = f"图片上下文：{context}" if context else ""

                desc = vision_describe_image(
                    img["image_bytes"], api_base, api_key, model, ctx_hint
                )
                add_image_annotation(page, img["bbox"], desc)
                processed += 1
                print(f"  ✅ 第 {page_idx+1} 页: {img['width']}x{img['height']} → 已添加中文说明")
            except Exception as e:
                print(f"  ⚠️  第 {page_idx+1} 页图片处理失败: {e}")

    if dry_run:
        print(f"  📊 共检测到 {total_images} 张光栅图（跳过 {len(skip_set)} 页）")
    else:
        print(f"  📊 共处理 {processed}/{total_images} 张图片")

    return processed


# ── TOC 检测与重建 ──────────────────────────────────────────────────────────────


def detect_toc_pages(doc: fitz.Document) -> list[int]:
    """检测 TOC 所在页码（0-indexed）。"""
    toc_pages = []
    for i in range(min(10, doc.page_count)):  # TOC 通常在前 10 页
        text = doc[i].get_text()
        lines = text.strip().split("\n")
        # 特征：页面含 "Contents" / "目录" 标题，或大量以数字结尾的行
        has_header = any(
            l.strip().lower() in ("contents", "table of contents", "目录")
            for l in lines[:5]
        )
        # 计算「以数字结尾」的行数（TOC 特征）
        digit_ending = sum(1 for l in lines if re.search(r"\d+\s*$", l.strip()))
        dot_lines = sum(1 for l in lines if ". . ." in l or "..." in l)
        # 检测「.数字」模式（BabelDOC 翻译后 TOC 常见：标题.页码 被挤在一起）
        dotnum_pattern = sum(1 for l in lines if re.search(r"\.\d{1,3}", l))

        is_toc = False
        if has_header:
            is_toc = True
        elif digit_ending > 5 and (dot_lines > 3 or digit_ending > 10):
            is_toc = True
        # 如果前一页是 TOC，当前页有 .数字 模式且行数少（续页被压缩）
        elif toc_pages and i == toc_pages[-1] + 1 and dotnum_pattern > 3:
            is_toc = True

        if is_toc:
            toc_pages.append(i)
    return toc_pages


def build_toc_page(page: fitz.Page, toc_entries: list[tuple], font_size_base: float = 10):
    """在给定页面上重建 TOC 内容。

    toc_entries: [(level, title_zh, page_num), ...]
    """
    rect = page.rect
    margin_left = 72  # 1 inch
    margin_right = 72
    margin_top = 72
    content_width = rect.width - margin_left - margin_right

    # 清空页面内容
    page.clean_contents()
    # 删除页面上所有文本（通过 redaction）
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") == 0:  # text block
            r = fitz.Rect(block["bbox"])
            page.add_redact_annot(r)
    page.apply_redactions()

    tw = fitz.TextWriter(page.rect)
    y = margin_top

    # 统一使用 Source Han Serif CN（与 BabelDOC 正文一致）
    if os.path.exists(TOC_FONT_PATH):
        font = fitz.Font(fontfile=TOC_FONT_PATH)
    else:
        font = fitz.Font("china-ss")  # 兆底
    if os.path.exists(TOC_BOLD_FONT_PATH):
        bold_font = fitz.Font(fontfile=TOC_BOLD_FONT_PATH)
    else:
        bold_font = font
    fallback_font = fitz.Font("helv")
    header_size = 16
    tw.append((margin_left, y + header_size), "目录", font=bold_font, fontsize=header_size)
    y += header_size + 20

    line_height = font_size_base + 6
    indent_unit = 20  # 每级缩进

    # 自动生成序号（原始书签通常不含序号）
    counters = [0, 0, 0, 0, 0]  # 最多 5 级

    for level, title, pagenum in toc_entries:
        if y + line_height > rect.height - 50:
            break

        # 更新序号计数器
        idx = level - 1
        if idx < len(counters):
            counters[idx] += 1
            # 重置下级计数器
            for j in range(idx + 1, len(counters)):
                counters[j] = 0

        # 生成序号字符串
        if level == 1:
            section_num = f"{counters[0]}  "
        elif level == 2:
            section_num = f"{counters[0]}.{counters[1]}  "
        elif level == 3:
            section_num = f"{counters[0]}.{counters[1]}.{counters[2]}  "
        else:
            section_num = ""  # 更深层级不加序号

        indent = (level - 1) * indent_unit
        x_start = margin_left + indent
        x_end = rect.width - margin_right

        fs = font_size_base - (level - 1) * 0.5  # 子级略小
        fs = max(fs, 8)

        # 渲染标题文本（序号 + 标题）
        title_text = section_num + title
        page_text = str(pagenum)

        # 计算标题和页码宽度
        try:
            title_width = font.text_length(title_text, fontsize=fs)
        except Exception:
            title_width = fallback_font.text_length(title_text, fontsize=fs)

        page_width = fallback_font.text_length(page_text, fontsize=fs)

        # leader dots
        dot_char = "."
        dot_width = fallback_font.text_length(dot_char + " ", fontsize=fs)
        available = x_end - x_start - title_width - page_width - 10
        num_dots = max(0, int(available / dot_width))
        dots = (dot_char + " ") * num_dots

        # 写标题
        try:
            tw.append((x_start, y), title_text, font=font, fontsize=fs)
        except Exception:
            tw.append((x_start, y), title_text, font=fallback_font, fontsize=fs)

        # 写 dots
        dots_x = x_start + title_width + 4
        if num_dots > 0:
            tw.append((dots_x, y), dots, font=fallback_font, fontsize=fs)

        # 写页码（右对齐）
        page_x = x_end - page_width
        tw.append((page_x, y), page_text, font=fallback_font, fontsize=fs)

        y += line_height

    tw.write_text(page)
    return y  # 返回写到的 y 位置，用于判断是否需要续页


def process_toc(original: fitz.Document, translated: fitz.Document,
                api_base: str, api_key: str, model: str,
                dry_run: bool = False) -> list[int]:
    """处理 TOC：从原始 PDF 提取书签，翻译标题，在翻译 PDF 中重建。

    返回被替换的页码列表（0-indexed）。
    """
    toc = original.get_toc()
    toc_pages_orig = detect_toc_pages(original)
    toc_pages_trans = detect_toc_pages(translated)

    if not toc_pages_trans:
        print("  ⚠️  未在翻译 PDF 中检测到 TOC 页")
        return []

    print(f"  📑 原始 PDF 书签条目: {len(toc)}")
    print(f"  📑 原始 TOC 页: {[p+1 for p in toc_pages_orig]}")
    print(f"  📑 翻译 TOC 页: {[p+1 for p in toc_pages_trans]}")

    if dry_run:
        return toc_pages_trans

    if not toc:
        print("  ⚠️  原始 PDF 无书签结构，跳过 TOC 重建")
        return []

    # 提取标题并翻译
    titles = [entry[1] for entry in toc]
    print(f"  🔤 翻译 {len(titles)} 个标题...")
    translated_titles = llm_translate(
        titles, api_base, api_key, model,
        system_prompt="You are translating academic paper section titles from English to Chinese. "
                      "Keep proper nouns, model names, and acronyms as-is. Be concise."
    )

    # 构建翻译后的 TOC 条目
    toc_entries = []
    for i, entry in enumerate(toc):
        level = entry[0]
        page_num = entry[2]
        title_zh = translated_titles[i]
        toc_entries.append((level, title_zh, page_num))

    # 在翻译 PDF 的 TOC 页重建
    # 如果 TOC 有多页，先处理第一页，剩余的清空
    entries_per_page = []
    page_rect = translated[toc_pages_trans[0]].rect
    usable_height = page_rect.height - 72 - 50  # margins
    line_height = 16
    header_height = 36  # "目录" header
    lines_per_page = int((usable_height - header_height) / line_height)

    # 分页
    current_page_entries = []
    for entry in toc_entries:
        current_page_entries.append(entry)
        if len(current_page_entries) >= lines_per_page:
            entries_per_page.append(current_page_entries)
            current_page_entries = []
    if current_page_entries:
        entries_per_page.append(current_page_entries)

    for pi, page_idx in enumerate(toc_pages_trans):
        if pi < len(entries_per_page):
            build_toc_page(translated[page_idx], entries_per_page[pi])
            print(f"  ✅ 重建 TOC 第 {page_idx+1} 页 ({len(entries_per_page[pi])} 条目)")
        else:
            # 多余的 TOC 页清空
            page = translated[page_idx]
            page.clean_contents()
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") == 0:
                    page.add_redact_annot(fitz.Rect(block["bbox"]))
            page.apply_redactions()
            print(f"  🧹 清空多余 TOC 第 {page_idx+1} 页")

    return toc_pages_trans


# ── References 检测与重建 ────────────────────────────────────────────────────────


def detect_refs_pages(doc: fitz.Document) -> tuple[int, int]:
    """检测 References 区域的起止页码（0-indexed, inclusive）。

    返回 (start_page, end_page)，未检测到返回 (-1, -1)。
    """
    start = -1
    for i in range(doc.page_count):
        text = doc[i].get_text()
        lines = text.strip().split("\n")
        for line in lines[:10]:  # 标题通常在页面顶部
            s = line.strip()
            if s.lower() in ("references", "bibliography", "参考文献"):
                start = i
                break
        if start >= 0:
            break

    if start < 0:
        return (-1, -1)

    # References 通常到文档末尾，或到 Appendix
    end = doc.page_count - 1
    for i in range(start + 1, doc.page_count):
        text = doc[i].get_text()
        lines = text.strip().split("\n")
        for line in lines[:5]:
            s = line.strip()
            if re.match(r"^(Appendix|附录)\b", s, re.IGNORECASE):
                end = i - 1
                break
        if end < doc.page_count - 1:
            break

    return (start, end)


def copy_pages_from_original(original: fitz.Document, translated: fitz.Document,
                             orig_pages: list[int], trans_pages: list[int]):
    """从原始 PDF 拷贝页面内容覆盖翻译 PDF 的对应页面。

    策略：用原始页面替换翻译页面（References 本来就不该翻译）。
    如果原始和翻译的页数不同，按最小值处理。
    """
    for i, (op, tp) in enumerate(zip(orig_pages, trans_pages)):
        # 清空翻译页
        trans_page = translated[tp]
        trans_page.clean_contents()
        for block in trans_page.get_text("dict")["blocks"]:
            if block.get("type") == 0:
                trans_page.add_redact_annot(fitz.Rect(block["bbox"]))
        trans_page.apply_redactions()

        # 将原始页面内容作为 XObject 插入
        trans_page.show_pdf_page(trans_page.rect, original, op)
        print(f"  ✅ 用原始第 {op+1} 页替换翻译第 {tp+1} 页")


def _extract_ref_titles(text: str) -> list[str]:
    """从 References 页文本中提取论文标题（引号内或斜体部分）。"""
    titles = []
    # 匹配引号内的标题："Title" 或 \u201cTitle\u201d
    for m in re.finditer(r'["\u201c]([^"\u201d]{10,200})["\u201d]', text):
        t = m.group(1).strip()
        # 过滤明显不是标题的（太短、纯 URL 等）
        if len(t) > 10 and not t.startswith('http'):
            titles.append(t)
    return titles


def process_refs(original: fitz.Document, translated: fitz.Document,
                 api_base: str, api_key: str, model: str,
                 dry_run: bool = False) -> list[int]:
    """处理 References：用原始英文页替换（保留格式）+ 每页加 Popup 批注翻译论文标题。

    返回被处理的页码列表。
    """
    start_orig, end_orig = detect_refs_pages(original)
    start_trans, end_trans = detect_refs_pages(translated)

    print(f"  📚 原始 References 页: {start_orig+1}-{end_orig+1}" if start_orig >= 0 else "  ⚠️  未检测到原始 References")
    print(f"  📚 翻译 References 页: {start_trans+1}-{end_trans+1}" if start_trans >= 0 else "  ⚠️  未检测到翻译 References")

    if start_orig < 0 or start_trans < 0:
        return []

    orig_pages = list(range(start_orig, end_orig + 1))
    trans_pages = list(range(start_trans, end_trans + 1))

    if dry_run:
        return trans_pages

    # 1. 用原始 References 页替换翻译版本（保留格式）
    print(f"  📋 用原始 References 替换翻译版本（{len(orig_pages)} 页 → {len(trans_pages)} 页）...")
    copy_pages_from_original(original, translated, orig_pages, trans_pages)

    # 2. 对每页提取论文标题并翻译，以 Popup 批注添加
    print(f"  🔤 翻译 References 论文标题...")
    for tp in trans_pages:
        try:
            page = translated[tp]
            text = page.get_text()
            titles = _extract_ref_titles(text)
            if not titles:
                continue
            # 每页最多取 10 个标题翻译
            titles_batch = titles[:10]
            translated_titles = llm_translate(
                titles_batch, api_base, api_key, model,
                system_prompt="Translate academic paper titles from English to Chinese. "
                              "Keep model names and acronyms as-is. Be concise."
            )
            # 生成批注内容
            annot_lines = []
            for orig_t, zh_t in zip(titles_batch, translated_titles):
                annot_lines.append(f"{zh_t}")
            annot_text = "\n".join(annot_lines)
            if len(annot_text) > 150:
                annot_text = annot_text[:147] + "..."

            # 在页面右上角加 Popup 批注
            annot = page.add_text_annot(
                fitz.Point(page.rect.width - 30, 30),
                f"📚 参考文献标题翻译\n\n{annot_text}",
                icon="Note",
            )
            annot.set_colors(stroke=(0.6, 0.3, 0.1))  # 棕色图标
            annot.set_opacity(0.85)
            annot.update()
            popup_rect = fitz.Rect(
                page.rect.width - 280, 40,
                page.rect.width - 10, 300
            )
            annot.set_popup(popup_rect)
            annot.update()
            print(f"  ✅ 第 {tp+1} 页: {len(titles_batch)} 个标题已翻译")
        except Exception as e:
            print(f"  ⚠️  第 {tp+1} 页参考文献处理失败: {e}")

    return trans_pages


# ── 主流程 ──────────────────────────────────────────────────────────────────────


def main():
    parser = argparse.ArgumentParser(
        description="PDF 翻译后处理：修复 TOC 和 References 格式"
    )
    parser.add_argument("--original", required=True, help="原始英文 PDF 路径")
    parser.add_argument("--translated", required=True, help="BabelDOC 翻译后 mono PDF 路径")
    parser.add_argument("--output", help="输出 PDF 路径（默认覆盖翻译 PDF）")
    parser.add_argument("--model", default=os.environ.get("POST_PROCESS_MODEL", DEFAULT_MODEL),
                        help=f"LLM 模型名（默认 {DEFAULT_MODEL}）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只检测 TOC/References 区域，不实际处理")
    parser.add_argument("--skip-toc", action="store_true", help="跳过 TOC 处理")
    args = parser.parse_args()

    api_base = os.environ.get("OPENAI_BASE_URL", DEFAULT_API_BASE)
    api_key = os.environ.get("OPENAI_API_KEY", os.environ.get("IDEALAB_API_KEY", ""))

    if not args.dry_run and not api_key:
        print("❌ 未找到 API Key。请设置 OPENAI_API_KEY 或 IDEALAB_API_KEY。")
        sys.exit(1)

    output_path = args.output or args.translated

    print(f"📄 原始 PDF: {args.original}")
    print(f"📄 翻译 PDF: {args.translated}")
    print(f"📄 输出路径: {output_path}")
    print(f"🤖 模型: {args.model}")
    if args.dry_run:
        print("🔍 Dry-run 模式：仅检测，不处理")
    print()

    original = fitz.open(args.original)
    translated = fitz.open(args.translated)

    modified_pages = []
    errors = []

    # 1. TOC 处理
    if not args.skip_toc:
        print("── TOC 处理 ──")
        try:
            toc_pages = process_toc(original, translated, api_base, api_key, args.model,
                                    dry_run=args.dry_run)
            modified_pages.extend(toc_pages)
        except Exception as e:
            print(f"  ❌ TOC 处理失败: {e}")
            errors.append(f"TOC: {e}")
        print()

    # 2. 保存
    if not args.dry_run and modified_pages:
        translated.save(output_path)
        print(f"✅ 已保存到: {output_path}")
        print(f"   修改页: {sorted(set(p+1 for p in modified_pages))}")
    elif args.dry_run:
        print("── Dry-run 汇总 ──")
        if modified_pages:
            print(f"  将修改页: {sorted(set(p+1 for p in modified_pages))}")
        else:
            print("  未检测到需要处理的页面")
    else:
        print("ℹ️  无页面被修改，保持原翻译结果")

    if errors:
        print(f"\n⚠️  部分处理失败（已退化为原始翻译）: {'; '.join(errors)}")

    original.close()
    translated.close()
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
