from pathlib import Path

from sqlalchemy import delete, func, select

from app.db.models import MappingIssue, MappingVersion, Unit
from app.mapping.service import RULES_HASH, error_count, import_mapping, recheck_mapping, units_of

# 2026/10 的原始檔（尚無「中央」分頁），固定下來，docs/ 中的檔案填寫後測試不受影響
REAL = Path("tests/fixtures/mapping_2026-10.xlsx").read_bytes()


def test_import_creates_version_with_units_and_issues(session):
    v, created = import_mapping(session, "mapping.xlsx", REAL)
    assert created and v.filename == "mapping.xlsx" and len(v.sha256) == 64
    assert len(units_of(session, v.id)) == 161
    levels = session.scalars(select(MappingIssue.level).where(MappingIssue.mapping_version_id == v.id)).all()
    assert "error" in levels


def test_same_file_not_duplicated(session):
    v1, _ = import_mapping(session, "a.xlsx", REAL)
    v2, created = import_mapping(session, "b.xlsx", REAL)
    assert created is False and v2.id == v1.id
    assert session.scalar(select(func.count()).select_from(MappingVersion)) == 1


def test_same_file_refreshes_issues(session):
    # 檢查規則更新後，重新上傳同一個檔案要看到新的檢查結果（例如之前誤報的錯誤）
    v, _ = import_mapping(session, "a.xlsx", REAL)
    session.add(MappingIssue(mapping_version_id=v.id, sheet="x", row=None, level="error", message="舊規則的誤報"))
    session.commit()
    import_mapping(session, "a.xlsx", REAL)
    messages = session.scalars(select(MappingIssue.message).where(MappingIssue.mapping_version_id == v.id)).all()
    assert "舊規則的誤報" not in messages and messages


def test_same_file_parsed_differently_creates_version(session):
    # 舊規則把整份檔判為無效（0 個單位）；規則更新後重新上傳同一檔案，要建立新版本
    v1, _ = import_mapping(session, "a.xlsx", REAL)
    session.execute(delete(Unit).where(Unit.mapping_version_id == v1.id))
    session.commit()
    v2, created = import_mapping(session, "a.xlsx", REAL)
    assert created and v2.id != v1.id and len(units_of(session, v2.id)) == 161


def test_recheck_skips_when_rules_unchanged(session):
    v, _ = import_mapping(session, "a.xlsx", REAL)
    assert v.rules_hash == RULES_HASH
    session.add(MappingIssue(mapping_version_id=v.id, sheet="x", row=None, level="error", message="不會被重算"))
    session.commit()
    recheck_mapping(session, v)
    assert "不會被重算" in session.scalars(select(MappingIssue.message)).all()


def test_recheck_after_rules_change(session):
    # 程式更新後（指紋不同）首頁載入時用保存的原始檔重新檢查，取代舊規則的結果
    v, _ = import_mapping(session, "a.xlsx", REAL)
    errors = error_count(session, v.id)
    session.add(MappingIssue(mapping_version_id=v.id, sheet="x", row=None, level="error", message="舊規則的誤報"))
    v.rules_hash = "old"
    session.commit()
    recheck_mapping(session, v)
    assert v.rules_hash == RULES_HASH and error_count(session, v.id) == errors
    assert "舊規則的誤報" not in session.scalars(select(MappingIssue.message)).all()


def test_recheck_flags_units_parsed_differently(session):
    v, _ = import_mapping(session, "a.xlsx", REAL)
    session.execute(delete(Unit).where(Unit.mapping_version_id == v.id))
    v.rules_hash = "old"
    session.commit()
    recheck_mapping(session, v)
    assert any("請重新上傳" in m for m in session.scalars(select(MappingIssue.message)))


def test_recheck_keeps_result_without_stored_file(session):
    # 舊版本匯入時沒有保存原始檔，無法重新檢查，保留原結果
    v, _ = import_mapping(session, "a.xlsx", REAL)
    v.content, v.rules_hash = None, "old"
    session.commit()
    before = error_count(session, v.id)
    recheck_mapping(session, v)
    assert error_count(session, v.id) == before and v.rules_hash == "old"
