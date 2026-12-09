"""SQLite 資料表（設計 §11）。JSON 內容一律以文字欄位存放，欄位名稱以 _json 結尾。"""

import json
import secrets
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Index, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator


class DecimalText(TypeDecorator):
    """以字串保存 Decimal，避免 SQLite 轉成 float 失去精度。"""

    impl = String
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return None if value is None else str(Decimal(value))

    def process_result_value(self, value, dialect):
        return None if value is None else Decimal(value)


class Base(DeclarativeBase):
    pass


class MappingVersion(Base):
    __tablename__ = "mapping_versions"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    imported_at: Mapped[datetime]
    note: Mapped[str | None] = mapped_column(Text)
    # 原始檔與檢查時的規則指紋：規則改了才用原始檔重新檢查（設計 §5.2）；content 很大，不隨查詢載入
    content: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    rules_hash: Mapped[str | None] = mapped_column(String)
    retired_at: Mapped[datetime | None]  # 有值表示不再是目前資料（舊版每次啟動時寫入），只供在此之前建立的分析使用


class Unit(Base):
    __tablename__ = "units"
    id: Mapped[int] = mapped_column(primary_key=True)
    mapping_version_id: Mapped[int] = mapped_column(ForeignKey("mapping_versions.id"), index=True)
    school: Mapped[str] = mapped_column(String)
    college: Mapped[str | None] = mapped_column(String)
    dept_zh: Mapped[str | None] = mapped_column(String)
    dept_en: Mapped[str] = mapped_column(String)
    ncu_college: Mapped[str | None] = mapped_column(String)
    ncu_dept: Mapped[str] = mapped_column(String)
    remark: Mapped[str | None] = mapped_column(Text)


class MappingIssue(Base):
    __tablename__ = "mapping_issues"
    id: Mapped[int] = mapped_column(primary_key=True)
    mapping_version_id: Mapped[int] = mapped_column(ForeignKey("mapping_versions.id"), index=True)
    sheet: Mapped[str] = mapped_column(String)
    row: Mapped[int | None] = mapped_column(Integer)
    level: Mapped[str] = mapped_column(String)
    message: Mapped[str] = mapped_column(Text)


class TeacherImport(Base):
    __tablename__ = "teacher_imports"
    id: Mapped[int] = mapped_column(primary_key=True)
    source_filename: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    imported_at: Mapped[datetime]
    years_json: Mapped[str] = mapped_column(Text, default="[]")
    retired_at: Mapped[datetime | None]  # 有值表示不再是目前資料（舊版每次啟動時寫入），只供在此之前建立的分析使用


class TeacherCountRow(Base):
    __tablename__ = "teacher_counts"
    __table_args__ = (Index("ix_teacher_counts_lookup", "teacher_import_id", "moe_school", "academic_year"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    teacher_import_id: Mapped[int] = mapped_column(ForeignKey("teacher_imports.id"))
    academic_year: Mapped[int]
    moe_school: Mapped[str] = mapped_column(String)
    moe_unit_code: Mapped[str] = mapped_column(String)
    moe_unit_name: Mapped[str] = mapped_column(String)
    total: Mapped[int]
    asst_prof_plus: Mapped[int]


class UnitTeacherLink(Base):
    __tablename__ = "unit_teacher_links"
    id: Mapped[int] = mapped_column(primary_key=True)
    school: Mapped[str] = mapped_column(String, index=True)
    dept_zh: Mapped[str] = mapped_column(String)
    moe_unit_code: Mapped[str] = mapped_column(String)
    matched_by: Mapped[str] = mapped_column(String)


class TeacherOverride(Base):
    __tablename__ = "teacher_overrides"
    id: Mapped[int] = mapped_column(primary_key=True)
    school: Mapped[str] = mapped_column(String)
    dept_zh: Mapped[str] = mapped_column(String)
    academic_year: Mapped[int]
    count: Mapped[int]
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]


def new_run_uid() -> str:
    return secrets.token_hex(4)


class SchoolAffiliation(Base):
    """學校的 Scopus 機構代碼（AF-ID）；以英文校名的比對鍵（忽略大小寫與標點）為主鍵，跨 mapping 版本沿用。"""
    __tablename__ = "school_affiliations"
    school_key: Mapped[str] = mapped_column(String, primary_key=True)
    school_en: Mapped[str] = mapped_column(String)
    af_id: Mapped[str | None] = mapped_column(String)
    af_name: Mapped[str | None] = mapped_column(String)
    matched_by: Mapped[str] = mapped_column(String, default="auto")  # "auto" 或 "manual"
    candidates_json: Mapped[str] = mapped_column(Text, default="[]")  # 最近一次搜尋的候選，供人工選擇
    # 名稱包含本校校名的其他機構與分類（affiliation.Related）；NULL 表示還沒分類過
    related_json: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(default=datetime.now)


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[int] = mapped_column(primary_key=True)  # 刪除後會重排成 1…N，不能當固定連結
    # 隨機產生、建立後不再變動的唯一鍵，版本紀錄的固定連結 /r/{uid} 用它
    # 資料庫欄位允許 NULL（加欄位時不能重建有外鍵指向的 runs 表），實際上一律由 default 填入
    uid: Mapped[str] = mapped_column(String, unique=True, index=True, nullable=True, default=new_run_uid)
    created_at: Mapped[datetime]
    period_from: Mapped[int]
    period_to: Mapped[int]
    scope_json: Mapped[str] = mapped_column(Text)
    mapping_version_id: Mapped[int] = mapped_column(ForeignKey("mapping_versions.id"))
    teacher_import_id: Mapped[int | None] = mapped_column(ForeignKey("teacher_imports.id"))
    academic_year: Mapped[int]
    teacher_column: Mapped[str] = mapped_column(String)
    self_citation_strategy: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    notes_json: Mapped[str] = mapped_column(Text, default="{}")
    error: Mapped[str | None] = mapped_column(Text)
    # 這次分析（含接續、重抓）各 API 消耗的請求數，如 {"scopus": 12, "abstract": 0, "scival": 30}；舊分析為 {}
    api_usage_json: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    # 期間比較時使用者改選的前期分析；不設外鍵以免刪除前期時卡住，由程式維護
    ai_baseline_run_id: Mapped[int | None] = mapped_column(Integer)
    # 建立分析時各校要排除的他機構 {校名: [[名稱, AF-ID], ...]}；NULL 為舊分析，只看 mapping 中的學校
    extra_others_json: Mapped[str | None] = mapped_column(Text)

    @property
    def uses_teacher_years(self) -> bool:
        return json.loads(self.scope_json or "{}").get("publication_teacher_years", False)

    @property
    def publication_teacher_years(self) -> range:
        return range(self.period_from - 1911, self.period_to - 1911 + 1)

    @property
    def publication_teacher_label(self) -> str:
        return "教師人年" if self.uses_teacher_years else "單年教師數"

    @property
    def publication_teacher_period(self) -> str:
        if not self.uses_teacher_years:
            return str(self.academic_year)
        years = self.publication_teacher_years
        return str(years[0]) if len(years) == 1 else f"{years[0]}–{years[-1]}"


class AiSummary(Base):
    __tablename__ = "ai_summaries"
    __table_args__ = (UniqueConstraint("run_id", "kind", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String)  # "dept" 或 "college"
    key: Mapped[str] = mapped_column(String)  # 系所名或學院名
    baseline_run_id: Mapped[int | None] = mapped_column(Integer)
    summary: Mapped[str] = mapped_column(Text)                    # 現況／優勢
    comparison: Mapped[str | None] = mapped_column(Text)          # 與前期比較：本系所（本院）變化
    challenges: Mapped[str | None] = mapped_column(Text)          # 挑戰／機會
    rival_changes: Mapped[str | None] = mapped_column(Text)       # 與前期比較：競爭學校變化
    input_hash: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    edited: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class AiChartNote(Base):
    """AI 圖表分析（網頁 AI 總結分頁的圖片，仿研發處過往簡報）：每個系所一筆，與 AI 總結分開產生、分開判斷是否過時。"""
    __tablename__ = "ai_chart_notes"
    __table_args__ = (UniqueConstraint("run_id", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    key: Mapped[str] = mapped_column(String)                      # 系所名
    baseline_run_id: Mapped[int | None] = mapped_column(Integer)
    notes_json: Mapped[str] = mapped_column(Text)                 # {"charts": [...], "period": {...} | null}
    input_hash: Mapped[str] = mapped_column(String)
    model: Mapped[str] = mapped_column(String)
    edited: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    updated_at: Mapped[datetime]


class AiChartImage(Base):
    """放進系所簡報的 AI 圖表分析圖片：在網頁按「放入簡報」時由瀏覽器把畫好的 SVG 轉成 PNG 上傳（伺服器不另裝轉圖套件）。
    每個系所一組，依 position 排序；note_updated_at 記錄當時圖表說明的版本，之後說明被修改或重新產生就提示重新放入。"""
    __tablename__ = "ai_chart_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    key: Mapped[str] = mapped_column(String)                      # 系所名
    position: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String)
    style: Mapped[str] = mapped_column(String)                    # 放入時逐年趨勢圖的畫法 line／bar
    png: Mapped[bytes] = mapped_column(LargeBinary)
    note_updated_at: Mapped[datetime]
    created_at: Mapped[datetime]


class RunUnit(Base):
    __tablename__ = "run_units"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"))
    role: Mapped[str] = mapped_column(String)
    query: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default="pending")
    fetched_at: Mapped[datetime | None]
    eid_count: Mapped[int | None] = mapped_column(Integer)
    teacher_count: Mapped[int | None] = mapped_column(Integer)
    teacher_source: Mapped[str] = mapped_column(Text, default="missing")
    # 建立分析時的教師數來源快照（教育部各列、人工修改）；舊分析為 None
    teacher_detail_json: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    @property
    def publication_teacher_details(self) -> list[dict]:
        return json.loads(self.teacher_detail_json or "{}").get("publication_years", [])

    @property
    def publication_teacher_total(self) -> int | None:
        details = self.publication_teacher_details
        if not details:
            return self.teacher_count
        counts = [d["count"] for d in details]
        return None if None in counts else sum(counts)

    @property
    def publication_teacher_manual(self) -> bool:
        details = self.publication_teacher_details
        return (any(d.get("override") for d in details) if details
                else self.teacher_source.startswith("manual"))


class RunPublication(Base):
    __tablename__ = "run_publications"
    __table_args__ = (Index("ix_run_publications_run_unit", "run_id", "unit_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"))
    scopus_id: Mapped[str] = mapped_column(String)
    eid: Mapped[str] = mapped_column(String)
    metrics_json: Mapped[str | None] = mapped_column(Text)


# 參考文獻快取的分類名稱（只存 Scopus ID 清單）：永久有效，重設系統時保留，設定頁另有按鈕清除
REFS_ENDPOINT = "/content/abstract/refs"
AFFIL_TEXTS_ENDPOINT = "/content/abstract/affiliations"   # 論文的機構原文，不存整份回應
REFERENCE_CHECK_ENDPOINT = "selfcite/reference-check"     # 參考文獻上次確認是否重載的日期
# 永久有效的快取；其餘依「快取有效天數」，過期就刪除
PERMANENT_ENDPOINTS = (REFS_ENDPOINT, AFFIL_TEXTS_ENDPOINT, REFERENCE_CHECK_ENDPOINT)


class ApiCache(Base):
    __tablename__ = "api_cache"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    endpoint: Mapped[str] = mapped_column(String, index=True)  # 設定頁統計參考文獻快取時依它篩選
    fetched_at: Mapped[datetime]
    response_json: Mapped[str] = mapped_column(Text)


class ApiQuota(Base):
    """各組 Key 的各 API 最近一次回應標頭中的額度（X-RateLimit-*）。key_id 是 Key 的雜湊，不存 Key 本身。"""
    __tablename__ = "api_quota"
    api: Mapped[str] = mapped_column(String, primary_key=True)
    key_id: Mapped[str] = mapped_column(String, primary_key=True, default="", server_default="")
    limit: Mapped[int | None]
    remaining: Mapped[int | None]
    reset_at: Mapped[datetime | None]
    observed_at: Mapped[datetime]


class Result(Base):
    __tablename__ = "results"
    __table_args__ = (Index("ix_results_run", "run_id", "comparison", "indicator_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"))
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"))
    comparison: Mapped[str] = mapped_column(String)
    indicator_id: Mapped[str] = mapped_column(String)
    value: Mapped[Decimal | None] = mapped_column(DecimalText)
    raw: Mapped[Decimal | None] = mapped_column(DecimalText)
    rank: Mapped[int | None] = mapped_column(Integer)


class Anomaly(Base):
    __tablename__ = "anomalies"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    unit_id: Mapped[int | None] = mapped_column(ForeignKey("units.id"))
    kind: Mapped[str] = mapped_column(String)
    detail: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String, default="open")
    resolution_note: Mapped[str | None] = mapped_column(Text)


class Export(Base):
    __tablename__ = "exports"
    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), index=True)
    kind: Mapped[str] = mapped_column(String)
    path: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime]


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String, primary_key=True)
    value_json: Mapped[str] = mapped_column(Text)


class FundingImport(Base):
    """計畫經費（經分表）匯入：研發處計畫管理系統匯出的「計畫基本資料」xlsx。"""
    __tablename__ = "funding_imports"
    id: Mapped[int] = mapped_column(primary_key=True)
    filename: Mapped[str] = mapped_column(String)
    sha256: Mapped[str] = mapped_column(String)
    imported_at: Mapped[datetime]
    generated_at: Mapped[str | None] = mapped_column(String)   # 檔案標題列的「報表產製日期時間」
    years_json: Mapped[str] = mapped_column(Text, default="[]")  # 檔案內的年度（民國年）
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    retired_at: Mapped[datetime | None]  # 有值表示不再是目前資料（舊版每次啟動時寫入），只供在此之前建立的分析使用


class FundingProject(Base):
    __tablename__ = "funding_projects"
    __table_args__ = (Index("ix_funding_projects_import_year", "funding_import_id", "year"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    funding_import_id: Mapped[int] = mapped_column(ForeignKey("funding_imports.id"))
    row: Mapped[int] = mapped_column(Integer)                  # Excel 列號，方便回頭核對
    year: Mapped[int] = mapped_column(Integer)                 # 年度（民國年）
    main_category: Mapped[str | None] = mapped_column(String)  # 計畫主類，例如 國科會計畫、產學合作計畫
    category: Mapped[str | None] = mapped_column(String)       # 計畫類別
    serial: Mapped[str | None] = mapped_column(String)         # 計畫流水號
    nstc_no: Mapped[str | None] = mapped_column(String)        # 國科會計畫編號
    title: Mapped[str | None] = mapped_column(Text)
    pi: Mapped[str | None] = mapped_column(String)
    pi_college: Mapped[str | None] = mapped_column(String)     # 計畫主持人主聘單位一級
    pi_dept: Mapped[str | None] = mapped_column(String)        # 計畫主持人主聘單位二級
    exec_college: Mapped[str | None] = mapped_column(String)   # 計畫執行單位一級名稱
    exec_dept: Mapped[str | None] = mapped_column(String)      # 計畫執行單位二級名稱
    sponsor: Mapped[str | None] = mapped_column(String)        # 委託單位名稱
    amount: Mapped[Decimal] = mapped_column(DecimalText)       # 經費總額
