"""建立分析版本：查詢字串、教師數快照（設計 §5.6、§6 步驟 3）。"""

import json
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Run, RunUnit, TeacherImport, Unit
from app.db.settings_store import get_setting
from app.elsevier.selfcite import usable_strategy_id
from app.elsevier.scival import scival_year_ranges
from app.elsevier import affiliation
from app.elsevier.scopus import MISSING_AF_ID, build_query, overlapping_schools, school_names
from app.mapping.parser import NCU_SHEET, is_ncu
from app.mapping.service import latest_version, units_of
from app.runs.scope import RunConfig, build_groups
from app.teachers.moe import import_years, latest_import
from app.teachers.service import TeacherCount, teacher_counts, teacher_key


def validate_run_period(cfg: RunConfig, imp: TeacherImport | None, today: date | None = None) -> None:
    scival_year_ranges(cfg.year_from, cfg.year_to, (today or date.today()).year)
    if cfg.allow_missing_teacher_years:
        return
    if imp is None:
        raise ValueError("尚未匯入教師數（教育部檔案）")
    imported = set(import_years(imp))
    missing = [str(year) for year in range(cfg.year_from - 1911, cfg.year_to - 1911 + 1) if year not in imported]
    if missing:
        raise ValueError(f"{'、'.join(missing)} 學年度教師數尚未匯入")


def _plan(session: Session, cfg: RunConfig, today: date | None):
    """回傳（mapping 版本, 教師數匯入, 本次的單位清單, (mapping 中的英文校名, 機構代碼), 阻擋錯誤）。"""
    errors: list[str] = []
    version, imp = latest_version(session), latest_import(session)
    if version is None:
        errors.append("尚未匯入 mapping 表")
    if imp is not None and cfg.academic_year not in import_years(imp):
        errors.append(f"教師數資料中沒有 {cfg.academic_year} 學年度")
    try:
        validate_run_period(cfg, imp, today)
    except ValueError as e:
        errors.append(str(e))
    units: list[Unit] = []
    schools: list[str] = []
    af_ids: dict[str, tuple[str, ...]] = {}
    extra: dict[str, list[tuple[str, str]]] = {}
    if version is not None:
        all_units = {u.id: u for u in units_of(session, version.id)}
        schools = school_names(u.dept_en for u in all_units.values())
        ids = dict.fromkeys(uid for g in build_groups(list(all_units.values()), cfg) for uid in g.unit_ids)
        units = [all_units[i] for i in ids if i in all_units]
        if not units:
            errors.append(f"沒有任何可分析的單位，請確認已選擇系所，且 mapping 的「{NCU_SHEET}」分頁有這些系所的英文名稱")
        af_ids, extra = affiliation.query_scope(session, schools)
        if any(MISSING_AF_ID in build_query(u.dept_en, cfg.year_from, cfg.year_to, schools, af_ids, extra)
               for u in units):
            needed = set(overlapping_schools(schools)) | set(extra)
            missing = [s for s in schools if s in needed and s not in af_ids]
            errors.append(f"尚未取得 {'、'.join(missing)} 的 Scopus 機構代碼（用來區分名稱相近的學校），"
                          "請到「對標學校資料表」頁指定")
    return version, imp, units, (schools, af_ids, extra), errors


def _teacher_detail(tc: TeacherCount, year: int, column: str) -> dict:
    detail = dict(source=tc.source, academic_year=year, column=column, rows=tc.rows)
    if tc.override:
        detail["override"] = tc.override
    return detail


def create_run(session: Session, cfg: RunConfig, today: date | None = None) -> Run:
    version, imp, units, schools, errors = _plan(session, cfg, today)
    if errors:
        raise ValueError("；".join(errors))
    scope = json.loads(cfg.to_json())
    scope["publication_teacher_years"] = True
    run = Run(created_at=datetime.now(), period_from=cfg.year_from, period_to=cfg.year_to,
              scope_json=json.dumps(scope, ensure_ascii=False), mapping_version_id=version.id,
              teacher_import_id=imp.id if imp else None,
              academic_year=cfg.academic_year, teacher_column=cfg.teacher_column,
              self_citation_strategy=usable_strategy_id(get_setting(session, "self_citation_strategy")), status="pending",
              notes_json="{}", extra_others_json=json.dumps(schools[2], ensure_ascii=False))
    session.add(run)
    session.flush()
    keys = [teacher_key(u) for u in units]
    imported = set(import_years(imp)) if imp else set()
    annual = {year: teacher_counts(session, imp.id, year, cfg.teacher_column, keys)
              for year in dict.fromkeys([*run.publication_teacher_years, cfg.academic_year]) if year in imported}
    missing_teacher = TeacherCount(None, "missing")
    for u, key in zip(units, keys):
        tc = annual.get(cfg.academic_year, {}).get(key, missing_teacher)
        source = f"manual:{tc.reason}" if tc.source == "manual" else tc.source
        detail = _teacher_detail(tc, cfg.academic_year, cfg.teacher_column)
        detail["publication_years"] = []
        for year in run.publication_teacher_years:
            year_count = annual.get(year, {}).get(key, missing_teacher)
            detail["publication_years"].append(dict(_teacher_detail(year_count, year, cfg.teacher_column),
                                                    count=year_count.value))
        session.add(RunUnit(run_id=run.id, unit_id=u.id, role="ncu" if is_ncu(u.school) else "benchmark",
                            query=build_query(u.dept_en, cfg.year_from, cfg.year_to, *schools), status="pending",
                            teacher_count=tc.value, teacher_source=source,
                            teacher_detail_json=json.dumps(detail, ensure_ascii=False)))
    session.commit()
    return run




def mapping_schools(session: Session) -> list[str]:
    """目前 mapping 中的英文校名：開始分析前都要查過 Scopus 機構代碼與名稱相近的機構。"""
    version = latest_version(session)
    if version is None:
        return []
    return school_names(u.dept_en for u in units_of(session, version.id))


def schools_needing_af_id(session: Session) -> list[str]:
    """需要人工指定機構代碼的學校：查詢要用到本校代碼（有名稱相近的他機構），但自動與 Claude 都判斷不了。"""
    schools = mapping_schools(session)
    af_ids, extra = affiliation.query_scope(session, schools)
    needed = set(overlapping_schools(schools)) | set(extra)
    return [s for s in schools if s in needed and s not in af_ids]
