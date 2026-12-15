"""經分表：匯入、選用資料、計算各系所國科會及產學計畫經費年平均（報告第 I 部分，範例第 3 頁）。

計算方式：
- 國科會：計畫主類為「國科會計畫」；產學：計畫主類為「產學合作計畫」；其他主類（技術服務收入等）不計入
- 歸屬系所：以「計畫主持人主聘單位二級」對應中大系所（財經系報告註明以主持人主聘單位計算）
- 年平均 = 分析期間內各年度加總 ÷ 有經分表資料的年度數；件數同樣取年平均
- 師均經費 = 經費年度的經費總額 ÷ 同年度教師數加總（教師人年），與論文師均同一口徑；
  舊分析（論文仍用單年教師數）維持（國科會年平均 + 產學年平均）÷ 分析設定所選學年度的教師數
"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.db.models import FundingImport, FundingProject, Run, RunUnit, Unit
from app.funding.parser import parse_funding
from app.mapping.parser import is_ncu
from app.mapping.service import units_of
from app.reports.provenance import teacher_detail_text, teacher_text
from app.runs.scope import RunConfig
from app.teachers.service import TeacherCount, teacher_count, teacher_counts, teacher_key
from app.textnorm import norm_name

ROC_OFFSET = 1911
NSTC_CATEGORIES = ("國科會計畫",)
INDUSTRY_CATEGORIES = ("產學合作計畫",)
FUNDING_NOTE_TEMPLATES = (
    "註1：資料來源為計畫管理系統經分表 {經費檔案}，採用 {經費年度} 年度。",
    f"註2：國科會為計畫主類「{'、'.join(NSTC_CATEGORIES)}」，產學為「{'、'.join(INDUSTRY_CATEGORIES)}」；以計畫主持人主聘單位計算。",
    "註3：{經費師資分母}來自教育部公開資訊平台（{經費師資期間} 學年度）；標 * 者為人工修改。",
)


def to_roc(year: int) -> int:
    return year - ROC_OFFSET


def import_funding(session: Session, filename: str, data: bytes) -> tuple[FundingImport, list[str]]:
    """匯入經分表；內容與既有檔案相同時不重複匯入。回傳（匯入紀錄, 略過的列）。"""
    sha = hashlib.sha256(data).hexdigest()
    same = session.scalars(select(FundingImport).where(FundingImport.sha256 == sha)).first()
    if same is not None:
        if same.retired_at is not None:  # 啟動程式後重新匯入同一份檔案：恢復使用
            same.retired_at, same.imported_at, same.filename = None, datetime.now(), filename
            session.commit()
        return same, []
    parsed = parse_funding(data)
    imp = FundingImport(filename=filename, sha256=sha, imported_at=datetime.now(), generated_at=parsed.generated_at,
                        years_json=json.dumps(parsed.years), row_count=len(parsed.projects))
    session.add(imp)
    session.flush()
    session.add_all(FundingProject(funding_import_id=imp.id, row=p.row, year=p.year, main_category=p.main_category,
                                   category=p.category, serial=p.serial, nstc_no=p.nstc_no, title=p.title, pi=p.pi,
                                   pi_college=p.pi_college, pi_dept=p.pi_dept, exec_college=p.exec_college,
                                   exec_dept=p.exec_dept, sponsor=p.sponsor, amount=p.amount)
                    for p in parsed.projects)
    session.commit()
    return imp, parsed.warnings


def delete_import(session: Session, import_id: int) -> None:
    session.execute(delete(FundingProject).where(FundingProject.funding_import_id == import_id))
    session.execute(delete(FundingImport).where(FundingImport.id == import_id))
    session.commit()


def imports(session: Session) -> list[FundingImport]:
    """目前使用的匯入（新的在前）；尚未匯入時為空。"""
    return list(session.scalars(select(FundingImport).where(FundingImport.retired_at.is_(None))
                                .order_by(FundingImport.id.desc())))


def import_years(imp: FundingImport) -> list[int]:
    return json.loads(imp.years_json or "[]")


def effective_imports(session: Session, roc_years: list[int] | None = None,
                      run: Run | None = None) -> dict[int, FundingImport]:
    """每個年度採用最後匯入、且含有該年度的檔案（新檔取代舊檔）。roc_years 為 None 時取全部年度。
    指定 run 時，還包含該分析建立時仍在使用的舊檔，過去的分析才能維持原本的經費資料。"""
    candidates = imports(session) if run is None else session.scalars(
        select(FundingImport).where(or_(FundingImport.retired_at.is_(None), FundingImport.retired_at > run.created_at))
        .order_by(FundingImport.id.desc()))
    chosen: dict[int, FundingImport] = {}
    for imp in candidates:  # 新的在前
        for y in import_years(imp):
            if (roc_years is None or y in roc_years) and y not in chosen:
                chosen[y] = imp
    return dict(sorted(chosen.items()))


def category_of(main_category: str | None) -> str | None:
    if main_category in NSTC_CATEGORIES:
        return "nstc"
    if main_category in INDUSTRY_CATEGORIES:
        return "industry"
    return None


def projects_of(session: Session, sources: dict[int, FundingImport]) -> list[FundingProject]:
    out: list[FundingProject] = []
    for year, imp in sources.items():
        out += session.scalars(select(FundingProject).where(
            FundingProject.funding_import_id == imp.id, FundingProject.year == year).order_by(FundingProject.row))
    return out


@dataclass
class TeacherPart:
    """教師數的一個學年度：人數（缺為 None）與來源說明，供逐格來源說明使用。"""
    academic_year: int | None
    count: int | None
    text: str
    detail: dict | None = None       # 教育部對應明細（academic_year、rows、override），明細抽屜用


@dataclass
class FundingRow:
    ncu_dept: str
    unit_id: int
    nstc_count: int = 0
    nstc_amount: Decimal = Decimal(0)
    industry_count: int = 0
    industry_amount: Decimal = Decimal(0)
    years: int = 1
    teachers: int | None = None
    teacher_manual: bool = False
    teacher_years: bool = False      # teachers 為經費年度的教師人年（新分析）；False 為單年教師數（舊分析）
    teacher_parts: list["TeacherPart"] = field(default_factory=list)
    projects: list[FundingProject] = field(default_factory=list)

    @property
    def nstc_count_avg(self) -> Decimal:
        return Decimal(self.nstc_count) / self.years

    @property
    def nstc_avg(self) -> Decimal:
        return self.nstc_amount / self.years

    @property
    def industry_avg(self) -> Decimal:
        return self.industry_amount / self.years

    @property
    def total_avg(self) -> Decimal:
        return self.nstc_avg + self.industry_avg

    @property
    def per_faculty(self) -> Decimal | None:
        if not self.teachers:
            return None
        if self.teacher_years:  # 經費總額 ÷ 教師人年，與論文「期間篇數 ÷ 教師人年」一致
            return (self.nstc_amount + self.industry_amount) / self.teachers
        return self.total_avg / self.teachers


@dataclass
class FundingTable:
    college: str
    rows: list[FundingRow]
    years: list[int]                 # 採用的年度（民國年）
    missing_years: list[int]         # 期間內沒有經分表資料的年度
    sources: dict[int, FundingImport]
    teacher_years: bool = False
    academic_year: int | None = None  # 舊分析的單年教師數學年度

    @property
    def has_data(self) -> bool:
        return bool(self.years)

    @property
    def teacher_label(self) -> str:
        return "教師人年" if self.teacher_years else "單年教師數"

    @property
    def teacher_period(self) -> str:
        return "、".join(map(str, self.years)) if self.teacher_years else str(self.academic_year)

    @property
    def per_faculty_formula(self) -> str:
        n = len(self.years)
        return f"C × {n} ÷ D（{n} 年經費總額 ÷ 教師人年）" if self.teacher_years and n > 1 else "C ÷ D"

    @property
    def per_faculty_header(self) -> str:
        n = len(self.years)
        return f"C×{n}/D" if self.teacher_years and n > 1 else "C/D"


def money(value: Decimal | None) -> str:
    """金額四捨五入到元，加千分位；0 顯示「-」（範例第 3 頁）。"""
    if value is None:
        return "待確認"
    n = value.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return "-" if n == 0 else f"{n:,}"


def count_text(value: Decimal) -> str:
    if value == value.to_integral_value():
        return str(int(value))
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)}"


def _live_part(tc: TeacherCount, year: int, column: str) -> TeacherPart:
    detail = dict(academic_year=year, column=column, rows=tc.rows, override=tc.override)
    return TeacherPart(year, tc.value, teacher_detail_text(detail), detail)


def _teachers(session: Session, run: Run, unit: Unit, run_units: dict[int, RunUnit],
              years: list[int]) -> tuple[int | None, bool, list[TeacherPart]]:
    """經費師均的教師數。新分析：經費年度（民國年 = 學年度）的教師數加總，分析中有這個單位就用建立分析時
    保存的逐年人數，否則依分析設定查教育部資料；任一年缺人數即為待確認。舊分析：單年教師數。"""
    ru = run_units.get(unit.id)
    if not run.uses_teacher_years:
        if ru is not None:
            detail = json.loads(ru.teacher_detail_json) if ru.teacher_detail_json else None
            return (ru.teacher_count, ru.teacher_source.startswith("manual"),
                    [TeacherPart(run.academic_year, ru.teacher_count, teacher_text(ru), detail)])
        if run.teacher_import_id is None:
            return None, False, [TeacherPart(None, None, "分析未設定教育部教師數資料")]
        tc = teacher_count(session, run.teacher_import_id, run.academic_year, run.teacher_column, *teacher_key(unit))
        return (tc.value, tc.source == "manual",
                [_live_part(tc, run.academic_year, run.teacher_column)])
    saved = {d["academic_year"]: d for d in ru.publication_teacher_details} if ru is not None else {}
    parts, manual = [], False
    for year in years:
        if year in saved:
            parts.append(TeacherPart(year, saved[year]["count"], teacher_detail_text(saved[year]), saved[year]))
            manual = manual or bool(saved[year].get("override"))
        elif ru is None and run.teacher_import_id is not None:
            tc = teacher_counts(session, run.teacher_import_id, year, run.teacher_column, [teacher_key(unit)])
            tc = next(iter(tc.values()))
            parts.append(_live_part(tc, year, run.teacher_column))
            manual = manual or tc.source == "manual"
        else:
            parts.append(TeacherPart(year, None, "本次分析沒有保存這個學年度的教師數"))
    counts = [p.count for p in parts]
    return (None if None in counts else sum(counts)), manual, parts


def funding_table(session: Session, run: Run, college: str) -> FundingTable:
    period = [to_roc(y) for y in range(run.period_from, run.period_to + 1)]
    sources = effective_imports(session, period, run=run)
    years = list(sources)
    projects = projects_of(session, sources)
    run_units = {ru.unit_id: ru for ru in session.scalars(select(RunUnit).where(RunUnit.run_id == run.id))}
    rows = []
    for unit in units_of(session, run.mapping_version_id):
        if not is_ncu(unit.school) or unit.ncu_college != college:
            continue
        teachers, manual, parts = _teachers(session, run, unit, run_units, years)
        row = FundingRow(unit.ncu_dept, unit.id, years=max(len(years), 1), teachers=teachers, teacher_manual=manual,
                         teacher_years=run.uses_teacher_years, teacher_parts=parts)
        target = norm_name(unit.ncu_dept)
        for p in projects:
            kind = category_of(p.main_category)
            if kind is None or norm_name(p.pi_dept or "") != target:
                continue
            row.projects.append(p)
            if kind == "nstc":
                row.nstc_count += 1
                row.nstc_amount += p.amount
            else:
                row.industry_count += 1
                row.industry_amount += p.amount
        rows.append(row)
    rows.sort(key=lambda r: (-r.nstc_avg, -r.total_avg))   # 範例依國科會年平均由高到低
    return FundingTable(college, rows, years, [y for y in period if y not in sources], sources,
                        teacher_years=run.uses_teacher_years, academic_year=run.academic_year)


def run_colleges(session: Session, run: Run) -> list[str]:
    """這次分析選到的系所所屬的學院。"""
    depts = set(RunConfig.from_json(run.scope_json).ncu_depts)
    return list(dict.fromkeys(u.ncu_college for u in units_of(session, run.mapping_version_id)
                              if is_ncu(u.school) and u.ncu_dept in depts and u.ncu_college))


def funding_notes(table: FundingTable) -> list[str]:
    """報告註腳：資料來源、年度、計算方式。"""
    values = funding_values(table)
    notes = []
    for n in FUNDING_NOTE_TEMPLATES:
        for name, value in values.items():
            n = n.replace("{" + name + "}", str(value))
        notes.append(n)
    return notes + funding_warnings(table)


def funding_values(table: FundingTable) -> dict[str, str | int]:
    """經費頁文字可代入的變數。"""
    return {"經費年度": "、".join(map(str, table.years)), "經費年數": len(table.years),
            "經費檔案": funding_files_text(table), "經費師資分母": table.teacher_label,
            "經費師資期間": table.teacher_period, "經費師均算式": table.per_faculty_formula}


def funding_files_text(table: FundingTable) -> str:
    return "、".join(dict.fromkeys(
        imp.filename + (f"（產製 {imp.generated_at}）" if imp.generated_at else "") for imp in table.sources.values()))


def funding_warnings(table: FundingTable) -> list[str]:
    """資料缺漏警示：屬於資料狀態，不是可改的說明文字，簡報上一定顯示。"""
    if not table.missing_years:
        return []
    return [f"※經分表缺少 {'、'.join(map(str, table.missing_years))} 年度，年平均只以有資料的年度計算。"]
