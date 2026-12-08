"""openai.py 解析器測試（不需網路、不需 pytest）：python collector/test_openai_parser.py

2026-07-28 OpenAI 定價頁改版（JS rows= 陣列 → Markdown 表格、短／長情境分欄計價），
解析器重寫過。這裡用固定的 Markdown 片段驗證：取對表、取對欄、錯誤要拋得出來。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from providers import base
from providers import openai as op

fails = []
def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else "  <-- " + str(extra)))
    if not cond: fails.append(name)

def raises(fn):
    try:
        fn(); return None
    except base.FetchError as e:
        return str(e)

# 2026-07-28 改版後的頁面縮影：Standard 在前、Batch 在後，模型同名但價格減半。
NEW_PAGE = """
# Pricing

### Standard pricing data

| Model | Short context input | Short context cached input | Short context cache writes | Short context output | Long context input | Long context cached input | Long context cache writes | Long context output |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt-5.6-sol | $5.00 | $0.50 | $6.25 | $30.00 | $10.00 | $1.00 | $12.50 | $45.00 |
| gpt-5.5 (<272K context length) | $5.00 | $0.50 | - | $30.00 | $10.00 | $1.00 | - | $45.00 |
| gpt-5-nano | $0.05 | $0.005 | - | $0.40 | - | - | - | - |
| broken-row | - | - | - | - | - | - | - | - |

### Batch pricing data

| Model | Short context input | Short context cached input | Short context cache writes | Short context output | Long context input | Long context cached input | Long context cache writes | Long context output |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt-5.6-sol | $2.50 | $0.25 | $3.125 | $15.00 | $5.00 | $0.50 | $6.25 | $22.50 |
"""

tables = op._standard_tables(NEW_PAGE)
models = op._parse_table(tables[0], "u")
by_id = {m["id"]: m for m in models}

# 1. 只取 Standard 表，不吃到後面的 Batch 半價
check("解析出 Standard 表的 4 列", len(models) == 4, [m["id"] for m in models])
check("取 Standard 價非 Batch 價", by_id["gpt-5.6-sol"]["input_price_per_mtok"] == 5.0,
      by_id["gpt-5.6-sol"])

# 2. 短／長情境分欄：主要價格取短情境欄，長情境進 raw
m = by_id["gpt-5.6-sol"]
check("輸出價取短情境欄", m["output_price_per_mtok"] == 30.0, m)
check("長情境價記進 raw", m["raw"].get("long_context_input_per_mtok") == 10.0
      and m["raw"].get("long_context_output_per_mtok") == 45.0, m["raw"])

# 3. 名稱裡的計價註記要剝掉
check("剝除 (<272K context length) 註記", "gpt-5.5" in by_id, sorted(by_id))
check("剝註記後保留原始 label", by_id["gpt-5.5"]["raw"]["label"] == "gpt-5.5 (<272K context length)")

# 4. 沒有長情境價的模型 raw 不塞 None 欄位
check("無長情境價不進 raw", "long_context_input_per_mtok" not in by_id["gpt-5-nano"]["raw"],
      by_id["gpt-5-nano"]["raw"])

# 5. '-' 解析成 None → needs_review（讓 diff 沿用舊值，而不是寫入 0 或假資料）
b = by_id["broken-row"]
check("'-' 價格解析成 None", b["input_price_per_mtok"] is None and b["output_price_per_mtok"] is None, b)
check("None 價格標 needs_review", b["field_status"]["input_price_per_mtok"] == "needs_review", b)
check("context window 維持 unavailable", b["field_status"]["context_window"] == "unavailable", b)

# 6. 若官方改回單一 Input/Output 欄位也接得住
OLD_STYLE = """
### Standard pricing data

| Model | Input | Cached input | Output |
| --- | --- | --- | --- |
| gpt-x | $1.25 | $0.125 | $10.00 |
"""
simple = op._parse_table(op._standard_tables(OLD_STYLE)[0], "u")
check("單一 Input/Output 表頭也解析得出", simple[0]["input_price_per_mtok"] == 1.25
      and simple[0]["output_price_per_mtok"] == 10.0, simple)

# 7. 頁面結構改了要拋 FetchError（整家 failed → diff 沿用舊資料），不能靜默回空
check("找不到 Standard 標題拋錯", raises(lambda: op._standard_tables("# Pricing\n\nnothing here")))
check("標題在但沒表格拋錯", raises(lambda: op._standard_tables("### Standard pricing data\n\n字而已")))

RENAMED = """
### Standard pricing data

| Model | Prompt price | Completion price |
| --- | --- | --- |
| gpt-x | $1.00 | $2.00 |
"""
check("欄名改掉拋錯而非抓錯欄", raises(lambda: op._parse_table(op._standard_tables(RENAMED)[0], "u")))

EMPTY = """
### Standard pricing data

| Model | Input | Output |
| --- | --- | --- |
"""
check("表格空的拋錯而非回空清單", raises(lambda: op._standard_tables(EMPTY)))

# 8. 2026-10-20 起 Standard 段落拆成兩張表（新模型短／長情境表 + 舊模型 Input/Output 表）。
#    只取第一張的話，第二張整批會被當成「未再出現」。兩張都要取，欄位各自依表頭找。
SPLIT = """
### Standard pricing data

| Model | Short context input | Short context output | Short context cached input | Long context input | Long context output |
| --- | --- | --- | --- | --- | --- |
| gpt-6-sol | $2.00 | $10.00 | $0.20 | $4.00 | $15.00 |

| Model | Input | Output | Cached input |
| --- | --- | --- | --- |
| gpt-4o | $2.50 | $10.00 | $1.25 |
| o3 | $2.00 | $8.00 | $0.50 |

### Batch pricing data

| Model | Input | Output | Cached input |
| --- | --- | --- | --- |
| gpt-4o | $1.25 | $5.00 | - |
"""
split = {m["id"]: m for t in op._standard_tables(SPLIT) for m in op._parse_table(t, "u")}
check("拆成兩張表時兩張都取到", sorted(split) == ["gpt-4o", "gpt-6-sol", "o3"], sorted(split))
check("第二張表依自己的表頭取欄", split["gpt-4o"]["input_price_per_mtok"] == 2.5
      and split["gpt-4o"]["output_price_per_mtok"] == 10.0, split.get("gpt-4o"))
check("第一張表輸出價不被 cached 欄搶走", split["gpt-6-sol"]["output_price_per_mtok"] == 10.0,
      split.get("gpt-6-sol"))

# 9. 2026-11-10 起 Cyber 併進「Specialized models」大表、繪圖段落改名「Images」。
#    只取 Standard 分級、只收 Cyber 分類，短／長情境兩列收斂成一筆。
SECTIONS_PAGE = """
### Standard pricing data

| Model | Input | Output |
| --- | --- | --- |
| gpt-x | $1.00 | $2.00 |

Multimodal models

Images

Standard

### Grouped Pricing Table data

| Model | Modality | Input | Output | Cached input |
| --- | --- | --- | --- | --- |
| gpt-image-x | Image | $8.00 | $30.00 | $2.00 |
| gpt-image-x | Text | $5.00 | - | $1.25 |

Batch

### Grouped Pricing Table data

| Model | Modality | Input | Output | Cached input |
| --- | --- | --- | --- | --- |
| gpt-image-x | Image | $4.00 | $15.00 | $1.00 |
| gpt-image-x | Text | $2.50 | - | $0.625 |

Specialized models

Standard

### Grouped Pricing Table data

| Category | Model | Input | Output | Cached input |
| --- | --- | --- | --- | --- |
| <a id="cyber-models"></a>Cyber — Trusted Access: [Daybreak](https://x/) | gpt-x-cyber (short context) | $20.00 | $100.00 | $2.00 |
| Cyber — Trusted Access: [Daybreak](https://x/) | gpt-x-cyber (long context) | $40.00 | $150.00 | $4.00 |
| Cyber — Trusted Access: [Daybreak](https://x/) | gpt-y-cyber (short context) | $12.50 | $75.00 | $1.25 |
| Cyber — Trusted Access: [Daybreak](https://x/) | gpt-y-cyber (long context) | - | - | - |
| Cyber — Trusted Access: [Daybreak](https://x/) | gpt-z-cyber (long context) | $9.00 | $9.00 | - |
| Life Sciences | gpt-bio (short context) | $5.00 | $25.00 | $0.50 |

Fast

### Grouped Pricing Table data

| Category | Model | Input | Output | Cached input |
| --- | --- | --- | --- | --- |
| Cyber | gpt-x-cyber (short context) | $99.00 | $99.00 | - |
"""
cyber = {m["id"]: m for m in op._parse_cyber_table(
    op._section_standard_table(SECTIONS_PAGE, op.SPECIALIZED_SECTION), "u")}
check("只收 Cyber 分類、短長情境收斂成一筆",
      sorted(cyber) == ["gpt-x-cyber", "gpt-y-cyber", "gpt-z-cyber"], sorted(cyber))
x = cyber["gpt-x-cyber"]
check("Cyber 價格取短情境列、不吃 Fast 表", x["input_price_per_mtok"] == 20.0
      and x["output_price_per_mtok"] == 100.0, x)
check("Cyber 長情境價記進 raw", x["raw"].get("long_context_input_per_mtok") == 40.0, x["raw"])
check("長情境列是 '-' 時不覆蓋短情境價", cyber["gpt-y-cyber"]["input_price_per_mtok"] == 12.5
      and "long_context_input_per_mtok" not in cyber["gpt-y-cyber"]["raw"], cyber["gpt-y-cyber"])
check("缺短情境列標 needs_review 而非拿長情境價頂替",
      cyber["gpt-z-cyber"]["input_price_per_mtok"] is None
      and cyber["gpt-z-cyber"]["field_status"]["input_price_per_mtok"] == "needs_review",
      cyber["gpt-z-cyber"])

image = op._parse_image_table(op._section_standard_table(SECTIONS_PAGE, op.IMAGE_SECTION), "u")
check("Images 段落取 Standard 價非 Batch 價", len(image) == 1
      and image[0]["input_price_per_mtok"] == 5.0 and image[0]["output_price_per_mtok"] == 30.0, image)

main_ids = [m["id"] for t in op._standard_tables(SECTIONS_PAGE) for m in op._parse_table(t, "u")]
check("主表不把專用模型併進來", main_ids == ["gpt-x"], main_ids)
check("找不到段落拋錯", raises(lambda: op._section_standard_table(NEW_PAGE, op.SPECIALIZED_SECTION)))
check("大表裡沒有 Cyber 分類拋錯", raises(lambda: op._parse_cyber_table(
    [["Category", "Model", "Input", "Output"], ["Codex", "gpt-c", "$1.00", "$2.00"]], "u")))

print("\n" + (f"{len(fails)} 個測試失敗" if fails else "全部通過"))
sys.exit(1 if fails else 0)
