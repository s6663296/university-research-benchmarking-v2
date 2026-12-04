"""請 Claude 判斷 Scopus 機構與本校的關係：規則分不出來、或 Scopus 沒有與校名完全相同的機構時才用。

只能從 Scopus 回傳的候選中選，回答會再比對代碼（affiliation._classify），不在候選中的忽略。
"""

import json

from app.ai.claude import ClaudeWriter
from app.elsevier.affiliation import Candidate

KINDS = ["main", "self", "other", "unrelated"]
SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"af_id": {"type": "string"}, "kind": {"type": "string", "enum": KINDS}},
        "required": ["af_id", "kind"],
        "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}
SYSTEM = """你協助一套大學論文統計系統判斷 Scopus 機構代碼（AF-ID）與某間台灣大學的關係。
系統用校名片語查論文，名稱包含這個校名的其他機構也會被比對到，所以要知道哪些代碼屬於本校、哪些屬於其他機構。

每個候選機構回答一種 kind：
- main：就是這間大學本身的主要機構代碼（通常名稱與校名相同、論文數最多）。最多一個。
- self：這間大學底下的學院、系所、研究所、中心等單位。
- other：另一個獨立的機構，例如名稱相近的其他大學（National Taiwan University of Science and Technology 不是 National Taiwan University）、
  以及醫院（包括附設醫院與其分院，一律算 other）。
- unrelated：與這間大學無關，或無法判斷。

只根據你有把握的知識判斷，不確定時回答 unrelated。每個候選都要回答。"""


def classify(writer: ClaudeWriter, school_en: str, candidates: list[Candidate]) -> dict[str, str]:
    payload = [{"af_id": c.af_id, "name": c.name, "city": c.city, "documents": c.doc_count} for c in candidates]
    user = (f"大學校名：{school_en}\n候選機構（Scopus Affiliation Search 結果）：\n"
            + json.dumps(payload, ensure_ascii=False, indent=1))
    data = writer._ask(SYSTEM, user, SCHEMA)
    return {str(i.get("af_id")): str(i.get("kind")) for i in data.get("items") or [] if isinstance(i, dict)}
