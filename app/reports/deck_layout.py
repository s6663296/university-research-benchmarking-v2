"""簡報版面：每頁有哪些可拖拉的框、框的內建預設位置，以及使用者的覆寫（存在設定 deck_layout）。

取值順序：單頁覆寫（pages[頁鍵]["類型/角色"]）→ 頁面類型覆寫（types[類型][角色]）→ 內建預設。
字級倍率分三類（title / body / table），百分比 50–200，乘在各元素原本的字級上下限上。
座標單位 EMU。內建預設由下列版面格線組成，沒有覆寫時產出與加入版面編輯器之前相同。
"""

from copy import deepcopy
from dataclasses import dataclass
from typing import Literal, NamedTuple

# 版面格線（16:9，12192000 x 6858000 EMU）：由上而下各區塊不重疊
SLIDE_W, SLIDE_H = 12192000, 6858000
MARGIN, GAP = 380000, 300000
CONTENT_W = SLIDE_W - 2 * MARGIN
HALF_W = (CONTENT_W - GAP) // 2
LEFT_X, RIGHT_X = MARGIN, MARGIN + HALF_W + GAP
KICKER_Y, KICKER_H = 200000, 280000          # 章節標籤
TITLE_Y, TITLE_H = 500000, 530000            # 頁面標題
RULE_Y, RULE_H = 1060000, 25400              # 標題下細線
RULE_GAP = RULE_Y - TITLE_Y - TITLE_H        # 細線與標題框下緣的距離
SUB_Y, SUB_H = 1110000, 300000               # 副標（指標重要性）
LABEL_Y, LABEL_H = 1460000, 330000           # 「對標學校比較」等表格名稱
TABLE_Y = 1830000                            # 左右兩表
SUMMARY_Y = 1460000                          # 單一大表（排名總表、計畫經費）
NOTE_Y, NOTE_H = 5540000, 830000             # 底部：計算方式＋資料註腳
BOTTOM = NOTE_Y - 70000                      # 表格不可超過
FOOTER_RULE_Y = 6420000
FOOTER_Y, FOOTER_H = 6450000, 260000
# 兩欄頁：色塊欄名在上、條列內文在下，底部 AI 註記
COL_HEAD_Y, COL_HEAD_H = SUB_Y + 60000, 460000
COL_BODY_GAP = 120000
COL_BODY_Y = COL_HEAD_Y + COL_HEAD_H + COL_BODY_GAP
AI_NOTE_H = 280000
COL_BODY_H = FOOTER_RULE_Y - 60000 - AI_NOTE_H - COL_BODY_Y
# 與前期比較頁：標題下多一行副標（前期期間），兩欄從副標下方開始
CMP_HEAD_Y = SUB_Y + SUB_H + 40000
CMP_COL_H = COL_HEAD_H + COL_BODY_GAP + COL_BODY_H - (CMP_HEAD_Y - COL_HEAD_Y)
TEXT_TOP = SUB_Y + 100000                    # 文字頁內文起點
BAR_NOTE_H = 380000                          # 直條圖頁：圖上方的排名指標說明（一行）
BAR_CHART_Y = LABEL_Y + BAR_NOTE_H + 40000

MIN_SIZE = 180000                            # 框的最小寬高（約 0.5 cm）
SCALE_RANGE = (50, 200)
FONT_KINDS = ("title", "body", "table")


class Box(NamedTuple):
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class PageRef:
    """投影片對應的邏輯頁：頁面類型、頁鍵（同一頁在每個系所的簡報裡相同）、續頁序號。"""
    type: str
    key: str
    part: int = 0


_NOTES = {"formula": ("body", Box(LEFT_X, NOTE_Y, HALF_W, NOTE_H)),
          "notes": ("body", Box(RIGHT_X, NOTE_Y, HALF_W, NOTE_H))}
_BIG_TABLE = ("table", Box(MARGIN, SUMMARY_Y, CONTENT_W, BOTTOM - SUMMARY_Y))
_LABELS = {"left_label": ("title", Box(LEFT_X, LABEL_Y, HALF_W, LABEL_H)),
           "right_label": ("title", Box(RIGHT_X, LABEL_Y, HALF_W, LABEL_H))}
_COL_H = COL_HEAD_H + COL_BODY_GAP + COL_BODY_H

# 類型 → 角色 → (字級類, 內建預設框)
_SPEC: dict[str, dict[str, tuple[str, Box]]] = {
    "common": {"kicker": ("title", Box(MARGIN, KICKER_Y, CONTENT_W - 100000, KICKER_H)),
               "title": ("title", Box(MARGIN, TITLE_Y, CONTENT_W, TITLE_H)),
               "subtitle": ("body", Box(MARGIN, SUB_Y, CONTENT_W, SUB_H))},
    "toc": {"body": ("body", Box(MARGIN + 200000, SUB_Y + 100000, CONTENT_W - 400000,
                                 FOOTER_RULE_Y - SUB_Y - 250000))},
    "funding": {"table": _BIG_TABLE, **_NOTES},
    "summary": {"table": _BIG_TABLE, **_NOTES},
    "indicator": {**_LABELS, "left_table": ("table", Box(LEFT_X, TABLE_Y, HALF_W, BOTTOM - TABLE_Y)),
                  "right_table": ("table", Box(RIGHT_X, TABLE_Y, HALF_W, BOTTOM - TABLE_Y)), **_NOTES},
    "trend": {**_LABELS, "left_chart": ("table", Box(LEFT_X, TABLE_Y, HALF_W, BOTTOM - TABLE_Y)),
              "right_chart": ("table", Box(RIGHT_X, TABLE_Y, HALF_W, BOTTOM - TABLE_Y)), **_NOTES},
    # 直條圖版（研發處過往簡報的樣式）：一頁一張全寬圖，上方黃底紅字的排名指標說明
    "trend_bar": {"note": ("body", Box(MARGIN, LABEL_Y, CONTENT_W, BAR_NOTE_H)),
                  "chart": ("table", Box(MARGIN, BAR_CHART_Y, CONTENT_W, BOTTOM - BAR_CHART_Y)), **_NOTES},
    "ai_columns": {"left_col": ("body", Box(LEFT_X, COL_HEAD_Y, HALF_W, _COL_H)),
                   "right_col": ("body", Box(RIGHT_X, COL_HEAD_Y, HALF_W, _COL_H)),
                   "ai_note": ("body", Box(MARGIN, FOOTER_RULE_Y - 40000 - AI_NOTE_H, CONTENT_W, AI_NOTE_H))},
    "ai_compare": {"left_col": ("body", Box(LEFT_X, CMP_HEAD_Y, HALF_W, CMP_COL_H)),
                   "right_col": ("body", Box(RIGHT_X, CMP_HEAD_Y, HALF_W, CMP_COL_H)),
                   "ai_note": ("body", Box(MARGIN, FOOTER_RULE_Y - 40000 - AI_NOTE_H, CONTENT_W, AI_NOTE_H))},
    "text": {"body": ("body", Box(MARGIN, TEXT_TOP, CONTENT_W, FOOTER_RULE_Y - 100000 - TEXT_TOP))},
}
# 編輯器「已移除」清單上的名稱
ROLE_LABELS = {"kicker": "章節標籤", "title": "標題", "subtitle": "副標", "body": "內文", "table": "表格",
               "formula": "計算方式", "notes": "資料註腳", "left_label": "左表名稱", "right_label": "右表名稱",
               "left_table": "左表", "right_table": "右表", "left_chart": "左圖", "right_chart": "右圖", "chart": "圖表", "note": "指標說明",
               "left_col": "左欄", "right_col": "右欄", "ai_note": "AI 註記"}
ROLES: dict[str, dict[str, str]] = {t: {r: kind for r, (kind, _) in roles.items()} for t, roles in _SPEC.items()}
DEFAULT_LAYOUT: dict[str, dict[str, Box]] = {t: {r: box for r, (_, box) in roles.items()} for t, roles in _SPEC.items()}

Scope = Literal["type", "page"]


def _clean_box(raw) -> dict | None:
    try:
        x, y, w, h = (float(raw[k]) for k in "xywh")
    except (KeyError, TypeError, ValueError):
        return None
    w = int(min(max(w, MIN_SIZE), SLIDE_W))
    h = int(min(max(h, MIN_SIZE), SLIDE_H))
    x = int(min(max(x, 0), SLIDE_W - w))
    y = int(min(max(y, 0), SLIDE_H - h))
    out = {"x": x, "y": y, "w": w, "h": h}
    if raw.get("hidden") is True:      # 使用者移除了這個元件（位置保留，還原時回到原位）
        out["hidden"] = True
    return out


def _page_role(name: str) -> bool:
    page_type, _, role = name.partition("/")
    return role in ROLES.get(page_type, {})


def clean_layout(raw: dict | None) -> dict:
    """只留合法的覆寫：未知類型、角色、字級類丟掉，框夾回投影片範圍，倍率取整數並限制在 50–200。"""
    raw = raw if isinstance(raw, dict) else {}
    out: dict = {}
    types = {}
    for page_type, roles in (raw.get("types") or {}).items():
        if page_type in ROLES and isinstance(roles, dict):
            kept = {r: b for r, v in roles.items() if r in ROLES[page_type] and (b := _clean_box(v))}
            if kept:
                types[page_type] = kept
    pages = {}
    for key, roles in (raw.get("pages") or {}).items():
        if isinstance(roles, dict):
            kept = {r: b for r, v in roles.items() if _page_role(r) and (b := _clean_box(v))}
            if kept:
                pages[str(key)] = kept
    fonts = {}
    for kind, pct in (raw.get("fonts") or {}).items():
        try:
            value = int(round(float(pct)))
        except (TypeError, ValueError):
            continue
        if kind in FONT_KINDS:
            value = min(max(value, SCALE_RANGE[0]), SCALE_RANGE[1])
            if value != 100:
                fonts[kind] = value
    for name, part in (("types", types), ("pages", pages), ("fonts", fonts)):
        if part:
            out[name] = part
    return out


class Layout:
    def __init__(self, raw: dict | None):
        self.raw = clean_layout(raw)

    def _override(self, page_type: str, role: str, page_key: str | None) -> tuple[str, dict | None]:
        if page_key is not None and (b := self.raw.get("pages", {}).get(page_key, {}).get(f"{page_type}/{role}")):
            return "page", b
        if b := self.raw.get("types", {}).get(page_type, {}).get(role):
            return "type", b
        return "default", None

    def box(self, page_type: str, role: str, page_key: str | None = None) -> Box:
        _, b = self._override(page_type, role, page_key)
        return Box(*(b[k] for k in "xywh")) if b else DEFAULT_LAYOUT[page_type][role]

    def hidden(self, page_type: str, role: str, page_key: str | None = None) -> bool:
        _, b = self._override(page_type, role, page_key)
        return bool(b and b.get("hidden"))

    def layer(self, page_type: str, role: str, page_key: str | None = None) -> Literal["page", "type", "default"]:
        return self._override(page_type, role, page_key)[0]

    def scale(self, kind: str) -> float:
        return self.raw.get("fonts", {}).get(kind, 100) / 100


def set_box(raw: dict, page_type: str, role: str, page_key: str | None, scope: Scope, box: Box) -> dict:
    """改一個框。同類頁面範圍會一併移除此頁的單頁覆寫，讓這頁跟著類型走。"""
    out = clean_layout(deepcopy(raw))
    value = dict(box._asdict())
    pages = out.setdefault("pages", {})
    if scope == "page" and page_key is not None:
        pages.setdefault(page_key, {})[f"{page_type}/{role}"] = value
    else:
        out.setdefault("types", {}).setdefault(page_type, {})[role] = value
        if page_key is not None:
            pages.get(page_key, {}).pop(f"{page_type}/{role}", None)
    return clean_layout(out)


def set_hidden(raw: dict, page_type: str, role: str, page_key: str | None, scope: Scope, hidden: bool) -> dict:
    """移除（hidden=True）或還原一個元件，位置保留。同類頁面範圍會一併移除此頁的單頁設定；
    還原後與下一層完全相同的覆寫會被拿掉，避免留下沒有作用的設定。"""
    out = clean_layout(deepcopy(raw))
    name = f"{page_type}/{role}"
    pages = out.setdefault("pages", {})
    types = out.setdefault("types", {}).setdefault(page_type, {})
    default = dict(DEFAULT_LAYOUT[page_type][role]._asdict())
    if scope == "page" and page_key is not None:
        layer, key = pages.setdefault(page_key, {}), name
        below = types.get(role) or default
        current = Layout(out).box(page_type, role, page_key)._asdict()
    else:
        if page_key is not None:
            pages.get(page_key, {}).pop(name, None)
        layer, key, below = types, role, default
        current = types.get(role) or default
    entry = dict(layer.get(key) or current)
    if hidden:
        entry["hidden"] = True
    else:
        entry.pop("hidden", None)
    layer[key] = entry
    if not hidden and not below.get("hidden") and all(entry[k] == below[k] for k in "xywh"):
        layer.pop(key)                    # 與下一層相同：這層的覆寫已經沒有作用
    return clean_layout(out)


def reset_box(raw: dict, page_type: str, role: str, page_key: str | None) -> dict:
    """還原一層：有單頁覆寫就移除它（回到類型設定），否則移除類型覆寫（回到預設）。"""
    out = clean_layout(deepcopy(raw))
    page = out.get("pages", {}).get(page_key or "", {})
    if f"{page_type}/{role}" in page:
        page.pop(f"{page_type}/{role}")
    else:
        out.get("types", {}).get(page_type, {}).pop(role, None)
    return clean_layout(out)


def set_font(raw: dict, kind: str, pct: float) -> dict:
    out = clean_layout(deepcopy(raw))
    out.setdefault("fonts", {})[kind] = pct
    return clean_layout(out)
