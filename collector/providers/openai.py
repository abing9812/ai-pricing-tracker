"""OpenAI 解析器。

來源：https://developers.openai.com/api/docs/pricing.md

為什麼是這個網址（2026-07 實測）：
  - 規格書原本給的 https://openai.com/api/pricing/ 無 UA 會 403；帶瀏覽器 UA 會
    重導到 /business/pricing/，那是企業方案頁，根本沒有 token 單價表。
  - 舊的 platform.openai.com/docs/pricing 已 301 到 developers.openai.com。
  - 文件站有 Markdown 版（.md），純 GET、不需偽裝 UA，比解析 HTML 穩得多。

頁面格式（2026-07-28 改版後）：
  - 舊版價格是 JS 元件的字面陣列（tier="standard" … rows={[...]}），已消失。
  - 現在是標準 Markdown 管線表格，靠「### Standard pricing data」標題定位。
  - 欄位改成短／長情境各自計價（Short/Long context input/cached/writes/output 共 9 欄）。
    本表追蹤的輸入／輸出價取 Short context 欄——沿用改版前「標準區間價」的口徑；
    長情境價記進 raw 備查，不當主要價格（規格 §5 不追蹤分級計價）。
  - 2026-10-20 起同一標題底下拆成兩張表：新模型的短／長情境表，加上舊模型的
    Input / Output 單一欄位表。兩張都要解析，欄位各自依表頭找。

繪圖模型（2026-07-31 加入追蹤）：
  - 在「Images」段落（2026-11-10 前叫「Image generation models」），Markdown 標題
    全叫「Grouped Pricing Table data」（全頁重複多次），無法用標題定位，只能靠
    純文字標記夾出範圍：區名行 → 「Standard」 → 第一張表。
  - 每個模型拆成 Image / Text 兩列（Modality 欄）。文字提示進、圖片出是主要用法，
    所以輸入價取 Text 列、輸出價取 Image 列，皆為每百萬 token；圖片輸入
    （編輯／參考圖）與快取價留在 raw 備查。
  - 同段落的 Batch 表照舊不追蹤（規格 §5）；Video（sora，按秒計價）放不進
    本 schema，不追蹤（見 README 已知缺口）。

資安模型（2026-10-21 加入追蹤）：
  - 2026-11-10 起併進「Specialized models」大表，靠 Category 欄只取 Cyber 開頭的列；
    同表的 Life Sciences／Legal／Healthcare／Codex／Embedding 等不追蹤。
  - 每個模型拆成 (short context) / (long context) 兩列，口徑同主表：
    主要價格取短情境列，長情境價記進 raw。

已知缺口：定價頁沒有 context window，模型頁又是逐一分頁 + tailwind class，
太脆弱不值得每天抓 50 次，因此 context_window 標為 unavailable（見 README）。
"""

from __future__ import annotations

import re
from typing import Any

from . import base

PROVIDER_ID = "openai"
DISPLAY_NAME = "OpenAI"
PRICING_URL = "https://developers.openai.com/api/docs/pricing"
PRICING_MD_URL = "https://developers.openai.com/api/docs/pricing.md"
NEWS_URL = "https://developers.openai.com/api/docs/changelog"

POLICY_PAGES = [
    ("Usage policies", "https://openai.com/policies/usage-policies/"),
]

# 同一頁還有 Batch / Flex / Fast mode（前身 Priority）的表，同一個模型在各表都
# 出現、價格不同。只認 Standard —— 規格 §5 明定不追蹤批次與分級折扣，
# 而且若把各表一起解析，batch 的半價會直接覆蓋掉標準價。
TIER = "standard"
SECTION_HEADING = "Standard pricing data"

# 表頭欄名 → 候選名單（小寫比對）。放進候選而不是寫死索引，是因為 2026-07-28
# 這次改版欄位就從 4 欄變 9 欄；下次若改回單一 Input/Output 也還接得住。
# 只做整格精確比對，不做子字串比對——"input" 去 substring 會同時撞到
# "cached input" 跟 "long context input"，抓錯欄位比抓不到更糟。
_INPUT_COLS = ("short context input", "input")
_OUTPUT_COLS = ("short context output", "output")
_LONG_INPUT_COLS = ("long context input",)
_LONG_OUTPUT_COLS = ("long context output",)

# 模型名稱裡的 "(<272K context length)" 是計價註記不是名字的一部分：
# 超過 272K 的請求以長情境欄計價，這裡記的是標準（短情境）區間價。
_CONTEXT_NOTE = re.compile(r"\s*\((<|>)?\s*\d+K context length\)\s*", re.I)


def _standard_tables(md: str) -> list[list[list[str]]]:
    """取出「Standard pricing data」標題底下的所有表格。

    2026-10-20 起這段拆成兩張表：新模型用短／長情境 10 欄表，舊模型另起一張
    Input / Output / Cached input 的 4 欄表。只取第一張的話，第二張的 25 個模型
    會整批被當成「未再出現」。每張表的欄位各自依表頭找，不假設兩張同格式。
    """
    heading = re.search(rf"^###\s+{re.escape(SECTION_HEADING)}\s*$", md, re.M)
    if heading is None:
        raise base.FetchError(
            f"定價頁找不到「{SECTION_HEADING}」標題，頁面結構可能改了"
        )

    section = md[heading.end():]
    next_heading = re.search(r"^###\s", section, re.M)
    if next_heading:
        section = section[: next_heading.start()]

    tables = [t for t in base.markdown_tables(section) if len(t) >= 2]
    if not tables:
        raise base.FetchError(
            f"「{SECTION_HEADING}」底下找不到價格表格，頁面結構可能改了"
        )
    return tables


def _named_section(md: str, name: str) -> str:
    """用純文字區名行夾出一個段落：區名行起、下一個「… models」區名行止。

    頁面上的 Markdown 標題會重複（「Standard pricing data」出現不只一次、
    「Grouped Pricing Table data」九次），定位段落只能靠這些區名行。
    """
    start = re.search(rf"^{re.escape(name)}\s*$", md, re.M)
    if start is None:
        raise base.FetchError(f"定價頁找不到「{name}」段落，頁面結構可能改了")

    section = md[start.end():]
    nxt = re.search(r"^\w[\w /-]* models\s*$", section, re.M)
    if nxt:
        section = section[: nxt.start()]
    return section


def _section_standard_table(md: str, name: str) -> list[list[str]]:
    """取出某個區名段落裡 Standard 分級的表格。

    這些段落的 Markdown 標題不可用（全頁好幾個「Grouped Pricing Table data」），
    改用純文字標記：「Standard」到下一個分級標記之間的第一張表。
    """
    section = _named_section(md, name)

    std = re.search(r"^Standard\s*$", section, re.M)
    if std is None:
        raise base.FetchError(f"「{name}」底下找不到 Standard 分級標記")
    section = section[std.end():]

    other_tier = re.search(r"^(Batch|Flex|Fast|Ultrafast)\s*$", section, re.M)
    if other_tier:
        section = section[: other_tier.start()]

    tables = base.markdown_tables(section)
    if not tables or len(tables[0]) < 2:
        raise base.FetchError(f"「{name}」Standard 分級底下找不到價格表格")
    return tables[0]


SPECIALIZED_SECTION = "Specialized models"
IMAGE_SECTION = "Images"

_MODEL_COLS = ("model",)
# 專用模型表靠 Category 欄分類；繪圖模型表靠（模型, modality）配對出一個模型的兩列。
_CATEGORY_COLS = ("category",)
_MODALITY_COLS = ("modality",)

_CYBER_CATEGORY = re.compile(r"^cyber\b", re.I)
_CONTEXT_TIER = re.compile(r"\s*\((short|long) context\)\s*$", re.I)


def _find_col(header: list[str], candidates: tuple[str, ...], what: str) -> int | None:
    """依欄名找欄位索引；required 的欄位由呼叫端決定找不到要不要拋錯。"""
    lowered = [h.strip().lower() for h in header]
    for name in candidates:
        if name in lowered:
            return lowered.index(name)
    return None


def _parse_table(table: list[list[str]], source_url: str) -> list[dict[str, Any]]:
    header, *rows = table

    col_in = _find_col(header, _INPUT_COLS, "輸入價")
    col_out = _find_col(header, _OUTPUT_COLS, "輸出價")
    if col_in is None or col_out is None:
        raise base.FetchError(
            f"價格表找不到輸入／輸出價欄位（表頭：{header}），頁面結構可能改了"
        )

    # 長情境欄是 2026-07-28 之後才有的，缺了不算錯，只是 raw 少一筆備查資料。
    col_lin = _find_col(header, _LONG_INPUT_COLS, "長情境輸入價")
    col_lout = _find_col(header, _LONG_OUTPUT_COLS, "長情境輸出價")

    models: list[dict[str, Any]] = []
    for row in rows:
        if len(row) <= max(col_in, col_out) or not row[0]:
            continue

        label = row[0]
        model_id = _CONTEXT_NOTE.sub("", label).strip()

        raw: dict[str, Any] = {"label": label, "tier": TIER, "cells": row}
        long_in = base.parse_price(row[col_lin]) if col_lin is not None and col_lin < len(row) else None
        long_out = base.parse_price(row[col_lout]) if col_lout is not None and col_lout < len(row) else None
        if long_in is not None or long_out is not None:
            raw["long_context_input_per_mtok"] = base.to_mtok(long_in)
            raw["long_context_output_per_mtok"] = base.to_mtok(long_out)
            raw["note"] = "標準（短情境）區間價；長情境請求官方另計價，見 raw 欄位"

        models.append(
            base.make_model(
                model_id=model_id,
                display_name=model_id,
                input_price_per_mtok=base.to_mtok(base.parse_price(row[col_in])),
                output_price_per_mtok=base.to_mtok(base.parse_price(row[col_out])),
                context_window=None,
                source_url=source_url,
                raw=raw,
                unavailable_fields=("context_window",),
            )
        )

    if not models:
        # 表格在、卻一個模型都解析不出來，代表列格式變了。寧可整家 failed
        # 讓 diff 沿用舊資料，也不要回傳空清單觸發整批「未再出現」。
        raise base.FetchError("Standard 價格表解析出 0 個模型，列格式可能改了")

    return models


def _parse_cyber_table(table: list[list[str]], source_url: str) -> list[dict[str, Any]]:
    """從專用模型大表挑出 Cyber 列，把短／長情境兩列收斂成一模型一筆。"""
    header, *rows = table

    col_category = _find_col(header, _CATEGORY_COLS, "分類")
    col_model = _find_col(header, _MODEL_COLS, "模型名")
    col_in = _find_col(header, _INPUT_COLS, "輸入價")
    col_out = _find_col(header, _OUTPUT_COLS, "輸出價")
    if None in (col_category, col_model, col_in, col_out):
        raise base.FetchError(
            f"專用模型價格表欄位對不上（表頭：{header}），頁面結構可能改了"
        )

    by_model: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        if len(row) <= max(col_category, col_model, col_in, col_out) or not row[col_model]:
            continue
        if not _CYBER_CATEGORY.match(row[col_category]):
            continue
        label = row[col_model]
        tier = _CONTEXT_TIER.search(label)
        # 沒標短／長情境的列就是單一價格，當短情境處理。
        by_model.setdefault(_CONTEXT_TIER.sub("", label), {})[
            tier.group(1).lower() if tier else "short"
        ] = row

    models: list[dict[str, Any]] = []
    for model_id, contexts in by_model.items():
        short = contexts.get("short")
        long = contexts.get("long")

        raw: dict[str, Any] = {"tier": TIER, "contexts": contexts}
        long_in = base.parse_price(long[col_in]) if long else None
        long_out = base.parse_price(long[col_out]) if long else None
        if long_in is not None or long_out is not None:
            raw["long_context_input_per_mtok"] = base.to_mtok(long_in)
            raw["long_context_output_per_mtok"] = base.to_mtok(long_out)
            raw["note"] = "標準（短情境）區間價；長情境請求官方另計價，見 raw 欄位"

        # 缺短情境列時價格為 None → needs_review，不拿長情境價頂替。
        models.append(
            base.make_model(
                model_id=model_id,
                display_name=model_id,
                input_price_per_mtok=base.to_mtok(base.parse_price(short[col_in])) if short else None,
                output_price_per_mtok=base.to_mtok(base.parse_price(short[col_out])) if short else None,
                context_window=None,
                source_url=source_url,
                raw=raw,
                unavailable_fields=("context_window",),
            )
        )

    if not models:
        raise base.FetchError(f"「{SPECIALIZED_SECTION}」表裡找不到 Cyber 分類，頁面結構可能改了")
    return models


def _parse_image_table(table: list[list[str]], source_url: str) -> list[dict[str, Any]]:
    """把（模型, modality）成對的列收斂成一模型一筆。

    輸入價取 Text 列（文字提示）、輸出價取 Image 列（生成的圖片 token）——
    這是文生圖的主要成本路徑。圖片輸入與快取價不當主要欄位，整列留在 raw。
    """
    header, *rows = table

    col_model = _find_col(header, _MODEL_COLS, "模型名")
    col_modality = _find_col(header, _MODALITY_COLS, "modality")
    col_in = _find_col(header, _INPUT_COLS, "輸入價")
    col_out = _find_col(header, _OUTPUT_COLS, "輸出價")
    if None in (col_model, col_modality, col_in, col_out):
        raise base.FetchError(
            f"繪圖模型價格表欄位對不上（表頭：{header}），頁面結構可能改了"
        )

    by_model: dict[str, dict[str, list[str]]] = {}
    for row in rows:
        if len(row) <= max(col_model, col_modality, col_in, col_out) or not row[col_model]:
            continue
        by_model.setdefault(row[col_model], {})[row[col_modality].lower()] = row

    models: list[dict[str, Any]] = []
    for model_id, modalities in by_model.items():
        text_row = modalities.get("text")
        image_row = modalities.get("image")

        # 缺 Text 或 Image 列時讓該欄走 needs_review（不標 unavailable）：
        # 這代表列格式變了，該進待覆核區，不是已知的永久缺口。
        input_price = base.parse_price(text_row[col_in]) if text_row else None
        output_price = base.parse_price(image_row[col_out]) if image_row else None

        models.append(
            base.make_model(
                model_id=model_id,
                display_name=model_id,
                input_price_per_mtok=base.to_mtok(input_price),
                output_price_per_mtok=base.to_mtok(output_price),
                context_window=None,
                source_url=source_url,
                modality="image",
                raw={
                    "tier": TIER,
                    "modalities": modalities,
                    "note": "輸入價＝文字提示、輸出價＝圖片輸出（每百萬 token）；"
                    "圖片輸入與快取價見 modalities 各列",
                },
                unavailable_fields=("context_window",),
            )
        )

    if not models:
        raise base.FetchError("繪圖模型價格表解析出 0 個模型，列格式可能改了")
    return models


def collect() -> base.ProviderData:
    md = base.get_markdown(PRICING_MD_URL)
    models = [m for t in _standard_tables(md) for m in _parse_table(t, PRICING_URL)]

    # 同一個 id 收兩次會在 diff 裡互相覆蓋，以主表為準、只補 Cyber 獨有的。
    seen = {m["id"] for m in models}
    cyber = _parse_cyber_table(_section_standard_table(md, SPECIALIZED_SECTION), PRICING_URL)
    models += [m for m in cyber if m["id"] not in seen]

    models += _parse_image_table(_section_standard_table(md, IMAGE_SECTION), PRICING_URL)

    data = base.ProviderData(
        display_name=DISPLAY_NAME,
        pricing_url=PRICING_URL,
        news_url=NEWS_URL,
        models=models,
        policy_pages=[base.policy_page(label, url) for label, url in POLICY_PAGES],
    )
    data.notes.append("context window 官方定價頁未提供；價格為 standard 分級的短情境（≤272K）區間價。")
    data.notes.append(
        "繪圖模型（gpt-image 系列）：輸入價為文字提示、輸出價為圖片輸出，"
        "皆為每百萬 token；圖片輸入（編輯／參考圖）與快取價請點官方連結或見 raw。"
    )
    return data
