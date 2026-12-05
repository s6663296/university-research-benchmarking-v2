"""簡報版面的指紋：每張投影片每個 shape 的位置、大小、表格列高欄寬與字級（不含 shape 名稱）。
用來確認「沒有自訂版面時，產出與版面編輯器加入前完全相同」。"""

from pptx.presentation import Presentation as Deck
from sqlalchemy import select

from app.ai.service import SummaryDraft
from app.db.models import Anomaly, RunUnit
from app.db.settings_store import set_setting
from app.reports.college_report import CollegeReportBuilder
from app.reports.pptx_report import ReportBuilder

TWO_COL = SummaryDraft("・Q1 師均**排名第一**，領先台大、政治\n・國際合著排名第二", "・FWCI 由 1.10 提升至 1.20（+9.09%）",
                       has_baseline=True, challenges="・**台大**在 Top 1% 領先 0.05\n・政治逼近本系所",
                       rival_changes="・台大 Q1 成長 **+50.00%**")
LEGACY = SummaryDraft("本系 Q1 表現穩定。", "Q1 師均由 1.10 提升至 1.20。")


def _pts(frames) -> list[float]:
    return sorted({r.font.size.pt for f in frames for p in f.paragraphs for r in p.runs if r.font.size})


def _shape(s) -> list:
    if s.has_table:
        t = s.table
        frames = [c.text_frame for row in t.rows for c in row.cells]
        return [s.left, s.top, s.width, s.height, [r.height for r in t.rows], [c.width for c in t.columns], _pts(frames)]
    if s.has_chart:
        size = s.chart.font.size
        return [s.left, s.top, s.width, s.height, [], [], [size.pt] if size else []]
    return [s.left, s.top, s.width, s.height, [], [], _pts([s.text_frame]) if s.has_text_frame else []]


def deck_signature(prs: Deck) -> list[list[list]]:
    return [[_shape(s) for s in slide.shapes] for slide in prs.slides]


def baseline_cases(session, run_id: int) -> dict[str, Deck]:
    """四種簡報：一般系所、含趨勢＋待確認＋兩欄 AI、舊版單欄 AI、全院兩欄。"""
    cases = {"dept_default": ReportBuilder(session, run_id, "資訊管理學系").compose(),
             "dept_legacy_ai": ReportBuilder(session, run_id, "資訊管理學系", LEGACY).compose(),
             "college": CollegeReportBuilder(session, run_id, "管理學院", TWO_COL).compose()}
    set_setting(session, "report_trends", True)
    ru = session.scalars(select(RunUnit).where(RunUnit.run_id == run_id)).first()
    session.add(Anomaly(run_id=run_id, unit_id=ru.unit_id, kind="zero_results", detail="x", status="open"))
    session.commit()
    cases["dept_full"] = ReportBuilder(session, run_id, "資訊管理學系", TWO_COL).compose()
    return cases
