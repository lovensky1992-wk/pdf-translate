#!/usr/bin/env bash
# PDF Translate - 使用 BabelDOC + idealab API (Claude Opus) 翻译 PDF 并保留排版
# 用法: bash translate.sh <input-pdf-or-url> [output-dir] [extra-args...]
#
# 环境变量:
#   OPENAI_API_KEY / IDEALAB_API_KEY - API 密钥
#   TRANSLATE_MODEL - 翻译模型（默认 claude-opus-4-6）
#   TERM_MODEL - 术语提取模型（默认跟随翻译模型）
#   LANG_IN - 源语言（默认 en）
#   LANG_OUT - 目标语言（默认 zh）

set -euo pipefail

INPUT="${1:?Usage: translate.sh <input-pdf-or-url> [output-dir] [extra-args...]}"
OUTPUT_DIR="${2:-$HOME/Downloads}"
shift 2 2>/dev/null || shift 1 2>/dev/null || true
EXTRA_ARGS="$*"

# 检查 --no-post-process 参数
NO_POST_PROCESS=false
FILTERED_ARGS=""
for arg in $EXTRA_ARGS; do
    if [ "$arg" = "--no-post-process" ]; then
        NO_POST_PROCESS=true
    else
        FILTERED_ARGS="$FILTERED_ARGS $arg"
    fi
done
EXTRA_ARGS="$FILTERED_ARGS"

# 确保输出目录存在
mkdir -p "$OUTPUT_DIR"

# 激活虚拟环境
source ~/pdf2zh-env/bin/activate

# API 配置
API_KEY="${IDEALAB_API_KEY:-${OPENAI_API_KEY:-}}"
API_BASE="${OPENAI_BASE_URL:-https://idealab.alibaba-inc.com/api/openai/v1}"
MODEL="${TRANSLATE_MODEL:-claude-opus-4-6}"
TERM_MODEL="${TERM_MODEL:-$MODEL}"
LANG_IN="${LANG_IN:-en}"
LANG_OUT="${LANG_OUT:-zh}"

if [ -z "$API_KEY" ]; then
    echo "❌ 未找到 API Key。请设置 IDEALAB_API_KEY 或 OPENAI_API_KEY 环境变量。"
    exit 1
fi

# --- 健康检查：验证 API 可用性 ---
echo "🔍 验证 API 连通性..."
HEALTH_CHECK=$(curl -s -w "%{http_code}" -o /dev/null \
    -H "Authorization: Bearer $API_KEY" \
    -H "Content-Type: application/json" \
    -d '{"model":"'"$MODEL"'","messages":[{"role":"user","content":"Hi"}],"max_tokens":5}' \
    "${API_BASE}/chat/completions" 2>/dev/null || echo "000")

if [[ "$HEALTH_CHECK" == "000" ]]; then
    echo "⚠️  API 连接超时，但仍尝试翻译（可能是网络延迟）..."
elif [[ "$HEALTH_CHECK" -ge 400 ]]; then
    echo "❌ API 验证失败（HTTP $HEALTH_CHECK）。请检查 API Key 和模型名称。"
    exit 1
else
    echo "✅ API 连通正常"
fi

# arXiv abstract URL → PDF URL 自动转换
if [[ "$INPUT" =~ arxiv\.org/abs/ ]]; then
    INPUT="${INPUT/abs/pdf}"
    echo "📎 已转换为 PDF 链接: $INPUT"
fi

# 如果是 URL，先下载到临时目录
LOCAL_INPUT="$INPUT"
if [[ "$INPUT" =~ ^https?:// ]]; then
    echo "⬇️  下载 PDF..."
    TMPFILE=$(mktemp /tmp/pdf-translate-XXXXXX.pdf)
    curl -L -o "$TMPFILE" "$INPUT" 2>/dev/null
    if [ ! -s "$TMPFILE" ]; then
        echo "❌ 下载失败: $INPUT"
        rm -f "$TMPFILE"
        exit 1
    fi
    LOCAL_INPUT="$TMPFILE"
    echo "✅ 下载完成: $(du -h "$TMPFILE" | cut -f1)"
fi

echo ""
echo "📄 输入: $INPUT"
echo "📂 输出目录: $OUTPUT_DIR"
echo "🤖 翻译模型: $MODEL"
echo "📚 术语提取模型: $TERM_MODEL"
echo "🌐 翻译方向: $LANG_IN → $LANG_OUT"
echo "⏳ 开始翻译（学术论文通常需要 5-15 分钟）..."
echo ""

START_TIME=$(date +%s)

# 执行翻译 — BabelDOC 引擎
# 核心参数说明：
#   --openai: 使用 OpenAI 兼容 API
#   --use-alternating-pages-dual: 双语交替页（一页英文一页中文）
#   --watermark-output-mode no_watermark: 不加水印
#   --save-auto-extracted-glossary: 保存自动提取的术语表
#   --qps 2: 保守限速，避免 API 限流
# --- 带重试的翻译执行（最多 3 次） ---
MAX_RETRIES=3
RETRY=0
while [ $RETRY -lt $MAX_RETRIES ]; do
    RETRY=$((RETRY + 1))
    if babeldoc \
        --openai \
        --openai-model "$MODEL" \
        --openai-base-url "$API_BASE" \
        --openai-api-key "$API_KEY" \
        --openai-term-extraction-model "$TERM_MODEL" \
        --lang-in "$LANG_IN" \
        --lang-out "$LANG_OUT" \
        --output "$OUTPUT_DIR" \
        --files "$LOCAL_INPUT" \
        --use-alternating-pages-dual \
        --watermark-output-mode no_watermark \
        --save-auto-extracted-glossary \
        --glossary-files "$(dirname "$0")/../glossaries/ai-ml-terms.csv" \
        --qps 2 \
        $EXTRA_ARGS; then
        break
    else
        if [ $RETRY -lt $MAX_RETRIES ]; then
            WAIT=$((2**RETRY))
            echo "⚠️  翻译失败（第 $RETRY 次），${WAIT} 秒后重试..."
            sleep $WAIT
        else
            echo "❌ 翻译失败，已重试 $MAX_RETRIES 次。"
            exit 1
        fi
    fi
done

END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))
MINUTES=$((ELAPSED / 60))
SECONDS_REMAIN=$((ELAPSED % 60))

# 清理临时文件
if [[ "$INPUT" =~ ^https?:// ]]; then
    rm -f "$TMPFILE"
fi

echo ""
echo "✅ 翻译完成！耗时 ${MINUTES}分${SECONDS_REMAIN}秒"
echo ""

# --- 后处理：修复 TOC 和 References 格式 ---
if [ "$NO_POST_PROCESS" = false ]; then
    # 找到翻译产出的 mono PDF
    BASENAME=$(basename "$LOCAL_INPUT" .pdf)
    MONO_PDF=$(ls -t "$OUTPUT_DIR"/${BASENAME}*.mono.pdf 2>/dev/null | head -1)

    if [ -n "$MONO_PDF" ]; then
        echo "🔧 后处理：修复 TOC / References / 图片理解..."
        POST_PROCESS_SCRIPT="$(dirname "$0")/post_process.py"
        POST_OUTPUT="${MONO_PDF%.pdf}.postprocessed.pdf"

        if python3 "$POST_PROCESS_SCRIPT" \
            --original "$LOCAL_INPUT" \
            --translated "$MONO_PDF" \
            --output "$POST_OUTPUT" \
            --model "${TRANSLATE_MODEL:-claude-sonnet-4-6}"; then
            # 后处理成功，用后处理结果替换原 mono PDF
            mv "$POST_OUTPUT" "$MONO_PDF"
            echo "✅ 后处理完成"
        else
            echo "⚠️  后处理失败，保留原始翻译结果"
            rm -f "$POST_OUTPUT"
        fi

        # 生成中英对照版（一页英文一页中文交替）
        echo "📖 生成中英对照版..."
        DUAL_POST="${MONO_PDF%.mono.pdf}.dual.postprocessed.pdf"
        python3 -c "
import fitz, sys
orig = fitz.open('$LOCAL_INPUT')
trans = fitz.open('$MONO_PDF')
out = fitz.open()
pages = min(orig.page_count, trans.page_count)
for i in range(pages):
    out.insert_pdf(orig, from_page=i, to_page=i)
    out.insert_pdf(trans, from_page=i, to_page=i)
out.save('$DUAL_POST')
orig.close(); trans.close(); out.close()
print(f'  ✅ 中英对照版: {pages*2} 页')
"
        # 清理中间文件，只保留最终对照版
        BABELDOC_DUAL=$(ls -t "$OUTPUT_DIR"/${BASENAME}*.dual.pdf 2>/dev/null | grep -v postprocessed | head -1)
        if [ -n "$BABELDOC_DUAL" ] && [ -f "$DUAL_POST" ]; then
            rm -f "$BABELDOC_DUAL"
        fi
        # mono 保留（有人只要中文版）
        echo ""
    fi
else
    echo "ℹ️  跳过后处理（--no-post-process）"
    echo ""
fi

echo "📁 最终产出:"
DUAL_FINAL=$(ls -t "$OUTPUT_DIR"/${BASENAME}*dual.postprocessed.pdf 2>/dev/null | head -1)
MONO_FINAL=$(ls -t "$OUTPUT_DIR"/${BASENAME}*.mono.pdf 2>/dev/null | head -1)
[ -n "$DUAL_FINAL" ] && echo "  📚 中英对照: $DUAL_FINAL" && ls -lh "$DUAL_FINAL"
[ -n "$MONO_FINAL" ] && echo "  📝 纯中文:   $MONO_FINAL" && ls -lh "$MONO_FINAL"
echo ""
GLOSSARY_FILE=$(ls -t "$OUTPUT_DIR"/*glossary*.csv 2>/dev/null | head -1)
if [ -n "$GLOSSARY_FILE" ]; then
    echo "📚 术语表: $GLOSSARY_FILE (​$(wc -l < "$GLOSSARY_FILE" | tr -d ' ') 条)"
fi
