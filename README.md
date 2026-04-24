# 📄 PDF Translate

PDF-to-PDF translation engine for [OpenClaw](https://github.com/openclaw/openclaw).

Translate PDF documents (papers, books, reports) while preserving the original layout and formatting. Powered by [BabelDOC](https://github.com/funstory-ai/BabelDOC).

## Features

- Layout-preserving PDF translation
- Bilingual side-by-side output
- arXiv URL direct input support
- Post-processing with LLM for terminology refinement
- Glossary / term list support

## Prerequisites

- Python 3.10+
- `pip install babeldoc`
- An OpenAI-compatible API key (set `OPENAI_API_KEY` or `IDEALAB_API_KEY`)

## Installation

```bash
openclaw skills install pdf-translate
```

## License

MIT
