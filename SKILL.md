---
name: pdf-translate
description: >
  PDF-to-PDF translation engine. Use whenever a user wants a PDF or paper (论文) translated — Claude CANNOT produce translated PDF files without this skill's BabelDOC engine.
  Trigger: user has a PDF (.pdf path, arXiv URL, or paper/论文 reference) AND wants it in another language. Translation intent includes explicit ("翻译", "translate", "翻成中文") and implicit signals ("看不懂", "读不下去", "出个中文版", "双语对照版", reusing 术语表/glossary for translating new papers).
  Not for: PDF merge/split/OCR/extract/decrypt, web page translation, Word/docx translation, or paper summarization.
---

# PDF Translate

将英文 PDF 文档翻译为中文，保留原始排版（公式、图表、目录、注释），输出双语对照 PDF。

## 引擎

**BabelDOC** v0.5.24 — 编译器三层架构（Frontend→Midend→Backend），比 pdf2zh v1 的核心优势：
- 术语自动提取：翻译前 LLM 预扫全文，提取术语表注入翻译 prompt，保证全文术语一致
- 批量 JSON 翻译：多段落打包一次 LLM 调用，减少 API 调用次数
- 跨页段落合并：检测跨页/跨栏断句，合并后翻译，避免碎片化
- 翻译质量校验：Levenshtein 距离 + token 长度比 + 相同文本三重检测
- 翻译缓存：SQLite WAL 模式，重复翻译直接命中
- CJK 排版适配：行高/中英空格/避首避尾标点

安装在 `~/pdf2zh-env/`（Python 3.12 venv，uv 管理）。

## 核心工作流

### 1. 确认输入

接受两种输入：
- **本地文件**：确认文件存在且为有效 PDF
- **URL**（arXiv/网络链接）：脚本自动下载

arXiv abstract 页（`arxiv.org/abs/xxxx`）会自动转为 PDF 链接（`arxiv.org/pdf/xxxx`）。

### 2. 执行翻译

```bash
bash <skill-dir>/scripts/translate.sh "<input-path-or-url>" "<output-dir>" [extra-args]
```

参数：
- 第一个参数：PDF 文件路径或 URL
- 第二个参数：输出目录，默认 `~/Downloads/`
- 后续参数：透传给 babeldoc CLI（如 `--pages 1-5`、`--qps 4`）

脚本自动完成：
1. 激活 venv + 配置 idealab API
2. 术语自动提取（翻译前预扫全文）
3. 批量翻译（带质量校验和重试）
4. 生成 mono（纯中文）+ dual（双语交替页）PDF
5. 保存术语表 CSV
6. 报告耗时和输出路径

### 3. 交付结果

翻译完成后告知用户：
- dual PDF 路径（双语对照，一页英文一页中文交替）
- mono PDF 路径（纯中文）
- 术语表 CSV 路径（可复用于同领域论文）

## 参数默认值

| 参数 | 默认值 | 说明 |
|------|--------|------|
| 源语言 | en | 英文 |
| 目标语言 | zh | 中文 |
| 翻译模型 | claude-opus-4-6 | 质量最优 |
| 术语提取模型 | 同翻译模型 | 可独立指定便宜模型 |
| 翻译后端 | idealab API | OpenAI 兼容 |
| 输出目录 | ~/Downloads/ | macOS 下载目录 |
| QPS | 2 | 保守限速 |
| 双语模式 | 交替页 | 一页英文一页中文 |
| 水印 | 无 | 关闭 BabelDOC 水印 |
| 术语库 | AI/ML 种子库（2578条） | 机器之心术语库 + LLM 时代新术语 |

### TOML 配置文件

复制 `config.toml.example` 为 `config.toml` 后，可以通过 `--config` 参数指定配置文件，避免每次传环境变量。配置优先级：CLI 参数 > 环境变量 > TOML 文件。

### 环境变量覆盖

| 变量 | 用途 |
|------|------|
| `TRANSLATE_MODEL` | 覆盖翻译模型 |
| `TERM_MODEL` | 独立指定术语提取模型（省钱：用便宜模型提术语） |
| `LANG_IN` / `LANG_OUT` | 覆盖翻译语言对 |

### 常用 extra-args

| 参数 | 用途 |
|------|------|
| `--pages 1-5` | 只翻译指定页码 |
| `--qps 4` | 提高并发（加速但可能触发限流） |
| `--no-dual` | 不生成双语对照版 |
| `--no-mono` | 不生成纯中文版 |
| `--glossary-files terms.csv` | 使用自定义术语表 |
| `--no-auto-extract-glossary` | 跳过术语自动提取（加速） |
| `--ignore-cache` | 忽略翻译缓存 |
| `--custom-system-prompt "..."` | 自定义翻译 prompt |
| `--max-pages-per-part 20` | 大文档分片翻译 |

## 术语库

内置 AI/ML 种子术语库（`glossaries/ai-ml-terms.csv`，2578 条），来源：
- **机器之心 AI 术语库**（2442 条）— 最权威的中文 AI 术语对照库
- **ML 速查表**（194 条）— 统计/ML 基础术语
- **LLM/Agent 时代新术语**（90 条）— 手动补充的 2024-2025 高频术语

种子术语库的作用：
1. 翻译时自动注入 prompt，保证术语翻译一致性
2. BabelDOC 自动术语提取时作为参考，提高提取质量
3. 每次翻译后保存的新术语表可合并回来，越用越准

用户可通过 `--glossary-files` 追加自定义术语表（CSV 格式：`source,target,tgt_lng`）。
禁用种子库：在 extra-args 中不传 `--glossary-files` 并手动修改脚本。

## 常见场景

### 翻译本地论文
用户："翻译一下 ~/Downloads/paper.pdf"
→ `bash translate.sh ~/Downloads/paper.pdf ~/Downloads/`

### 翻译 arXiv 论文
用户："帮我翻译 https://arxiv.org/abs/2604.08224"
→ 自动转 PDF URL，下载后翻译

### 用便宜模型提术语 + 好模型翻译
→ `TERM_MODEL=gemini-2.5-flash bash translate.sh paper.pdf`

### 复用术语表翻译同领域论文
→ `bash translate.sh paper2.pdf ~/Downloads/ --glossary-files ~/Downloads/paper-glossary.csv`

### 只翻译部分页码
→ `bash translate.sh paper.pdf ~/Downloads/ --pages 1-10`

## 健壮性设计

- **API 健康检查**：翻译前自动验证 API Key 有效性，失败快速报错而不是等翻译到一半才崩
- **自动重试**：翻译进程异常退出时自动重试（最多 3 次，指数退避）
- **翻译缓存**：BabelDOC 内置 SQLite WAL 缓存，重复翻译直接命中
- **质量校验**：Levenshtein 距离 + token 长度比 + 相同文本三重检测，异常自动 fallback
- **占位符幻觉清除**：LLM 幻觉出的不存在占位符自动移除

## 注意事项

- **翻译耗时**：20 页论文用 Opus 约 5-15 分钟。提前告知用户
- **首次运行**：会下载 DocLayout-YOLO 模型（~50MB），后续不再下载
- **API 费用**：Opus 模型按 token 计费，一篇论文约 $1-3
- **术语表复用**：同领域多篇论文可复用术语表（`--glossary-files`），既省时又保一致性
- **大文档**：超 50 页建议用 `--max-pages-per-part 20` 分片翻译
- **翻译缓存**：默认开启，修改参数重译时大部分段落直接命中缓存
- **长时间翻译**：>30 页时，用 `exec background=true` 后台运行，完成后用 `process poll` 检查

## 边界条件

| 情况 | 处理 |
|------|------|
| 扫描版 PDF（无文字层） | 告知用户此 PDF 是图片扫描，建议先用 OCR 工具提取文字 |
| 加密/密码保护 PDF | 翻译前用 `qpdf --decrypt` 解密，或告知用户需先解密 |
| API Key 无效/过期 | 健康检查会自动抦截，提示更新 Key |
| 翻译中断（网络/超时） | 自动重试 3 次；仍失败 → 利用缓存从断点继续 |

## 翻译后质量检查

翻译完成后，打开翻译后的 PDF 抽检：
1. 随机检查 2-3 页的翻译质量（是否通顺/术语是否准确）
2. 检查图表/公式是否保留完整
3. 检查是否有占位符残留或乱码
