from datetime import date

import pytest
from sqlalchemy import select

from app.db.models import RunUnit, TeacherCountRow, Unit
from app.mapping.service import import_mapping
from app.runs.scope import RunConfig
from app.runs.service import create_run
from app.teachers.moe import import_moe
from app.teachers.service import add_override, auto_link
from tests.mapping_builder import sample_mapping
from tests.moe_builder import sample_moe

TODAY = date(2026, 10, 30)


def cfg(**kw):
    base = dict(year_from=2021, year_to=2025, ncu_depts=("資訊管理學系",),
                comparisons=frozenset({"benchmark", "college"}), schools=("台大", "政治"),
                custom_unit_ids=(), academic_year=114, teacher_column="total")
    base.update(kw)
    return RunConfig(**base)


@pytest.fixture
def seeded(session):
    v, _ = import_mapping(session, "m.xlsx", sample_mapping())
    imp = import_moe(session, "moe.xlsx", sample_moe(range(105, 115)))
    auto_link(session, v.id, imp.id)
    return session


def test_create_blocks_without_teacher_import(session):
    import_mapping(session, "m.xlsx", sample_mapping())
    with pytest.raises(ValueError, match="尚未匯入教師數"):
        create_run(session, cfg(), today=TODAY)


def test_create_blocks_without_mapping(session):
    with pytest.raises(ValueError, match="mapping"):
        create_run(session, cfg(), today=TODAY)


def test_create_blocks_bad_period(seeded):
    with pytest.raises(ValueError, match="今年"):
        create_run(seeded, cfg(year_to=2026), today=TODAY)


def test_create_blocks_unknown_year(seeded):
    with pytest.raises(ValueError, match="104"):
        create_run(seeded, cfg(academic_year=104), today=TODAY)


def test_explicit_exception_without_teacher_import(session):
    import_mapping(session, "m.xlsx", sample_mapping())
    run = create_run(session, cfg(academic_year=0, allow_missing_teacher_years=True), today=TODAY)
    assert run.teacher_import_id is None
    assert all(ru.publication_teacher_total is None for ru in run_units(session, run.id))


def test_create_run_queries(seeded):
    run = create_run(seeded, cfg(), today=TODAY)
    units = {(seeded.get(Unit, ru.unit_id).school, seeded.get(Unit, ru.unit_id).ncu_dept): ru
             for ru in run_units(seeded, run.id)}
    ntu = units[("台大", "資訊管理學系")]
    assert ntu.query.startswith('AFFIL("Department of Information Management" W/15 "National Taiwan University")')
    assert ntu.teacher_count == 16
    assert len(units) == 5  # 中央 3 系所 + 台大資管 + 政治資管


def test_create_run_snapshots_teacher_counts(seeded):
    run = create_run(seeded, cfg(), today=TODAY)
    ncu_im = next(ru for ru in run_units(seeded, run.id)
                  if seeded.get(Unit, ru.unit_id).school == "中央" and seeded.get(Unit, ru.unit_id).ncu_dept == "資訊管理學系")
    assert (ncu_im.teacher_count, ncu_im.teacher_source, ncu_im.role) == (24, "moe", "ncu")
    add_override(seeded, "中央", "資訊管理學系", 114, 23, "依 SciVal")
    seeded.expire_all()
    assert seeded.get(RunUnit, ncu_im.id).teacher_count == 24
    run2 = create_run(seeded, cfg(), today=TODAY)
    again = next(ru for ru in run_units(seeded, run2.id) if ru.unit_id == ncu_im.unit_id)
    assert (again.teacher_count, again.teacher_source) == (23, "manual:依 SciVal")
    assert run.status == "pending" and run.self_citation_strategy == "scopus_co_exclude_self"


def test_unit_shared_by_groups_created_once(seeded):
    run = create_run(seeded, cfg(), today=TODAY)
    ids = [ru.unit_id for ru in run_units(seeded, run.id)]
    assert len(ids) == len(set(ids)) == 5


@pytest.mark.parametrize(("start", "counts", "total"), [
    (2025, [20], 20),
    (2023, [0, 18, 20], 38),
    (2023, [15, 18, 20], 53),
    (2021, [10, 12, 15, 18, 20], 75),
    (2020, [7, 10, 12, 15, 18, 20], 82),
    (2016, [3, 4, 5, 6, 7, 10, 12, 15, 18, 20], 100),
    (2023, [None, 18, 20], None),
])
def test_publication_teacher_total_for_selected_years(seeded, start, counts, total):
    for year, count in zip(range(start - 1911, 115), counts):
        if count is not None:
            add_override(seeded, "中央", "資訊管理學系", year, count, "系所確認")
        else:
            row = seeded.scalars(select(TeacherCountRow).where(
                TeacherCountRow.academic_year == year, TeacherCountRow.moe_unit_code == "06131053")).one()
            seeded.delete(row)
            seeded.commit()
    run = create_run(seeded, cfg(year_from=start, academic_year=113), today=TODAY)
    ru = next(ru for ru in run_units(seeded, run.id) if ru.role == "ncu"
              and seeded.get(Unit, ru.unit_id).ncu_dept == "資訊管理學系")
    assert run.uses_teacher_years
    assert ru.publication_teacher_total == total
    assert [d["academic_year"] for d in ru.publication_teacher_details] == list(range(start - 1911, 115))
    assert [d["count"] for d in ru.publication_teacher_details] == counts
    add_override(seeded, "中央", "資訊管理學系", 114, 30, "事後修正")
    seeded.expire_all()
    assert ru.publication_teacher_total == total


def test_create_run_raises_on_blocking_error(session):
    with pytest.raises(ValueError):
        create_run(session, cfg(), today=TODAY)


def run_units(session, run_id):
    return session.scalars(select(RunUnit).where(RunUnit.run_id == run_id)).all()


def test_create_run_snapshots_teacher_detail(seeded):
    import json
    from app.db.models import UnitTeacherLink
    run = create_run(seeded, cfg(), today=TODAY)
    ru = next(ru for ru in run_units(seeded, run.id)
              if seeded.get(Unit, ru.unit_id).school == "中央" and seeded.get(Unit, ru.unit_id).ncu_dept == "資訊管理學系")
    d = json.loads(ru.teacher_detail_json)
    assert (d["source"], d["academic_year"], d["column"]) == ("moe", 114, "total")
    assert sum(r["value"] for r in d["rows"]) == 24 and all(r["code"] and r["name"] for r in d["rows"])
    assert "override" not in d
    # 事後改對應，快照不變
    seeded.query(UnitTeacherLink).delete()
    seeded.commit()
    seeded.expire_all()
    assert json.loads(seeded.get(RunUnit, ru.id).teacher_detail_json) == d


def test_teacher_detail_records_override_and_moe_rows(seeded):
    import json
    add_override(seeded, "中央", "資訊管理學系", 114, 23, "依 SciVal")
    run = create_run(seeded, cfg(), today=TODAY)
    ru = next(ru for ru in run_units(seeded, run.id)
              if seeded.get(Unit, ru.unit_id).school == "中央" and seeded.get(Unit, ru.unit_id).ncu_dept == "資訊管理學系")
    d = json.loads(ru.teacher_detail_json)
    assert d["source"] == "manual" and d["override"]["count"] == 23 and d["override"]["reason"] == "依 SciVal"
    assert d["override"]["created_at"]
    assert sum(r["value"] for r in d["rows"]) == 24  # 教育部原本的人數仍記錄


def test_removed_strategy_in_settings_falls_back_to_default(seeded):
    from app.db.settings_store import set_setting
    set_setting(seeded, "self_citation_strategy", "scival_param")   # 舊版存下、已移除的策略
    assert create_run(seeded, cfg(), today=TODAY).self_citation_strategy == "scopus_co_exclude_self"
