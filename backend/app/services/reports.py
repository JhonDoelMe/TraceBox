from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, Issue, IssueNote, Project
from app.services.settings import get_effective_settings

_FONT_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ("/usr/share/fonts/dejavu/DejaVuSans.ttf", "/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf"),
    (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
    (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\segoeuib.ttf"),
)

_STATUS_LABELS_UA = {
    "unresolved": "Відкритий",
    "resolved": "Вирішений",
    "ignored": "Ігнорований",
}


def _find_unicode_fonts() -> tuple[str | None, str | None]:
    for reg, bold in _FONT_CANDIDATES:
        if Path(reg).is_file():
            return reg, (bold if Path(bold).is_file() else reg)
    return None, None


def _safe_text(text: Any, has_unicode: bool, max_len: int = 180) -> str:
    raw = str(text or "").replace("\r", " ").replace("\n", " ").strip()
    if len(raw) > max_len:
        raw = raw[: max_len - 1] + "…"
    if has_unicode:
        return raw
    return raw.encode("latin-1", "replace").decode("latin-1")


async def build_report_data(
    db: AsyncSession,
    *,
    project_id: int | None = None,
    days: int = 7,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    environment: str | None = None,
    status_filter: str | None = None,
    level: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    end_dt = date_to or now
    if end_dt.tzinfo is None:
        end_dt = end_dt.replace(tzinfo=timezone.utc)
    start_dt = date_from or (end_dt - timedelta(days=max(1, min(365, days))))
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)

    projects = list((await db.execute(select(Project).order_by(Project.name.asc()))).scalars().all())
    proj_map = {p.id: p for p in projects}

    # Fetch issues matching scope and active within [start_dt, end_dt]
    iq = select(Issue).where(Issue.last_seen >= start_dt, Issue.first_seen <= end_dt)
    if project_id is not None:
        iq = iq.where(Issue.project_id == project_id)
    if environment:
        iq = iq.where(Issue.last_environment == environment)
    if status_filter and status_filter != "all":
        if status_filter == "regressions":
            iq = iq.where(Issue.is_regression.is_(True))
        else:
            iq = iq.where(Issue.status == status_filter)
    if level:
        iq = iq.where(Issue.level == level)

    issues = list((await db.execute(iq.order_by(desc(Issue.events_count), desc(Issue.last_seen)))).scalars().all())

    # Compute period counts & breakdowns via SQL GROUP BY (O(1) RAM regardless of event volume)
    ev_filters = [
        Event.timestamp >= start_dt,
        Event.timestamp <= end_dt,
    ]
    if project_id is not None:
        ev_filters.append(Event.project_id == project_id)
    if environment:
        ev_filters.append(Event.environment == environment)
    if level:
        ev_filters.append(Event.level == level)

    events_in_period = int(
        (await db.execute(select(func.count(Event.id)).where(*ev_filters))).scalar_one()
    )

    lvl_rows = (
        await db.execute(
            select(Event.level, func.count(Event.id))
            .where(*ev_filters)
            .group_by(Event.level)
            .order_by(desc(func.count(Event.id)))
        )
    ).all()
    by_level = {str(lvl or "error"): int(cnt) for lvl, cnt in lvl_rows}

    env_rows = (
        await db.execute(
            select(Event.environment, func.count(Event.id))
            .where(*ev_filters)
            .group_by(Event.environment)
            .order_by(desc(func.count(Event.id)))
            .limit(10)
        )
    ).all()
    by_env = {str(env or "production"): int(cnt) for env, cnt in env_rows}

    rel_rows = (
        await db.execute(
            select(Event.release, func.count(Event.id))
            .where(*ev_filters, Event.release.is_not(None), Event.release != "")
            .group_by(Event.release)
            .order_by(desc(func.count(Event.id)))
            .limit(10)
        )
    ).all()
    by_release = {str(rel): int(cnt) for rel, cnt in rel_rows if rel}

    proj_rows = (
        await db.execute(
            select(Event.project_id, func.count(Event.id))
            .where(*ev_filters)
            .group_by(Event.project_id)
            .order_by(desc(func.count(Event.id)))
            .limit(12)
        )
    ).all()
    by_project = {
        (proj_map[pid].name if pid in proj_map else f"Project #{pid}"): int(cnt)
        for pid, cnt in proj_rows
    }

    # Load period event counts and notes ONLY for top 30 issues
    top_issues = issues[:30]
    ev_per_issue: dict[int, int] = {}
    notes_by_issue: dict[int, list[dict[str, str]]] = {}
    if top_issues:
        top_ids = [i.id for i in top_issues]
        top_ev_rows = (
            await db.execute(
                select(Event.issue_id, func.count(Event.id))
                .where(*ev_filters, Event.issue_id.in_(top_ids))
                .group_by(Event.issue_id)
            )
        ).all()
        ev_per_issue = {int(iid): int(cnt) for iid, cnt in top_ev_rows}

        note_rows = (
            await db.execute(
                select(IssueNote)
                .where(IssueNote.issue_id.in_(top_ids))
                .order_by(IssueNote.created_at.asc())
            )
        ).scalars().all()
        for n in note_rows:
            notes_by_issue.setdefault(n.issue_id, []).append(
                {
                    "author": n.author_username,
                    "body": n.body,
                    "created_at": n.created_at.strftime("%d.%m.%Y %H:%M"),
                }
            )

    unresolved_cnt = sum(1 for i in issues if i.status == "unresolved")
    resolved_cnt = sum(1 for i in issues if i.status == "resolved")
    ignored_cnt = sum(1 for i in issues if i.status == "ignored")
    regressions_cnt = sum(1 for i in issues if i.is_regression)

    target_project_name = (
        proj_map[project_id].name if (project_id is not None and project_id in proj_map) else "Усі проєкти"
    )

    items = []
    for i in top_issues:
        p = proj_map.get(i.project_id)
        items.append(
            {
                "id": i.id,
                "project_name": p.name if p else f"#{i.project_id}",
                "title": i.title,
                "culprit": i.culprit or "—",
                "level": i.level,
                "status": i.status,
                "is_regression": i.is_regression,
                "events_total": i.events_count,
                "events_period": ev_per_issue.get(i.id, 0),
                "environment": i.last_environment,
                "release": i.last_release or "—",
                "resolved_in_release": i.resolved_in_release,
                "last_seen": i.last_seen.strftime("%d.%m.%Y %H:%M"),
                "notes": notes_by_issue.get(i.id, []),
            }
        )

    return {
        "period_start": start_dt.strftime("%d.%m.%Y %H:%M UTC"),
        "period_end": end_dt.strftime("%d.%m.%Y %H:%M UTC"),
        "generated_at": now.strftime("%d.%m.%Y %H:%M UTC"),
        "project_name": target_project_name,
        "filters": {
            "environment": environment or "Усі",
            "status": status_filter or "all",
            "level": level or "Усі",
        },
        "kpi": {
            "total_issues": len(issues),
            "unresolved": unresolved_cnt,
            "resolved": resolved_cnt,
            "ignored": ignored_cnt,
            "regressions": regressions_cnt,
            "events_in_period": events_in_period,
        },
        "by_level": by_level,
        "by_project": by_project,
        "by_environment": by_env,
        "by_release": by_release,
        "issues": items,
    }


class _TraceBoxPDF(FPDF):
    def __init__(self, instance_name: str, org_name: str, version: str, font_family: str, has_unicode: bool) -> None:
        super().__init__(orientation="P", unit="mm", format="A4")
        self.instance_name = instance_name
        self.org_name = org_name
        self.tbx_version = version
        self.tbx_font = font_family
        self.has_unicode = has_unicode
        self.set_auto_page_break(auto=True, margin=16)

    def footer(self) -> None:
        self.set_y(-12)
        self.set_font(self.tbx_font, "", 8)
        self.set_text_color(110, 120, 138)
        left = _safe_text(f"{self.instance_name} v{self.tbx_version} · {self.org_name}", self.has_unicode, 120)
        right = _safe_text(f"Стор. {self.page_no()} / {{nb}}", self.has_unicode, 30)
        self.cell(0, 6, left, align="L")
        self.set_x(-40)
        self.cell(28, 6, right, align="R")


def render_report_pdf(report_data: dict[str, Any], *, generated_by: str) -> tuple[bytes, str]:
    """Render a clean A4 PDF report (no crypto signature) and return (pdf_bytes, sha256_hex)."""
    cfg = get_effective_settings()
    instance_name = str(cfg.get("instance_name") or "TraceBox")
    org_name = str(cfg.get("org_name") or "TraceBox Self-Hosted")
    version = str(cfg.get("version") or "0.8.0")

    reg_font, bold_font = _find_unicode_fonts()
    has_unicode = reg_font is not None
    font_family = "TBXUnicode" if has_unicode else "Helvetica"

    pdf = _TraceBoxPDF(instance_name, org_name, version, font_family, has_unicode)
    pdf.alias_nb_pages()
    if has_unicode and reg_font and bold_font:
        pdf.add_font(font_family, "", reg_font)
        pdf.add_font(font_family, "B", bold_font)

    pdf.add_page()

    # Header Banner
    pdf.set_fill_color(15, 23, 42)
    pdf.set_text_color(241, 245, 249)
    pdf.rect(10, 10, 190, 26, style="F")
    pdf.set_xy(14, 13)
    pdf.set_font(font_family, "B", 15)
    pdf.cell(
        0,
        8,
        _safe_text(f"{instance_name} — Аналітичний звіт по помилках", has_unicode, 90),
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.set_x(14)
    pdf.set_font(font_family, "", 9)
    pdf.set_text_color(148, 163, 184)
    meta_line = (
        f"Проєкт: {report_data['project_name']}  |  "
        f"Період: {report_data['period_start']} — {report_data['period_end']}"
    )
    pdf.cell(0, 6, _safe_text(meta_line, has_unicode, 120), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(14)
    pdf.cell(
        0,
        5,
        _safe_text(
            f"Організація: {org_name}  |  Сформовано: {report_data['generated_at']} ({generated_by})",
            has_unicode,
            120,
        ),
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )

    pdf.ln(8)
    pdf.set_text_color(15, 23, 42)

    # Section 1: KPI Summary Grid
    pdf.set_font(font_family, "B", 11)
    pdf.cell(
        0,
        7,
        _safe_text("1. Ключові показники (KPI)", has_unicode),
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    kpi = report_data["kpi"]
    cards = [
        ("Усього помилок", str(kpi["total_issues"])),
        ("Відкриті", str(kpi["unresolved"])),
        ("Вирішені", str(kpi["resolved"])),
        ("Регресії", str(kpi["regressions"])),
        ("Події за період", str(kpi["events_in_period"])),
    ]
    start_x = 10
    card_w = 36.4
    y_top = pdf.get_y() + 1
    for idx, (label, val) in enumerate(cards):
        x = start_x + idx * (card_w + 2)
        pdf.set_fill_color(241, 245, 249)
        pdf.set_draw_color(203, 213, 225)
        pdf.rect(x, y_top, card_w, 16, style="DF")
        pdf.set_xy(x + 2, y_top + 2)
        pdf.set_font(font_family, "", 7.5)
        pdf.set_text_color(71, 85, 105)
        pdf.cell(card_w - 4, 4, _safe_text(label, has_unicode, 24), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_x(x + 2)
        pdf.set_font(font_family, "B", 12)
        pdf.set_text_color(15, 23, 42)
        pdf.cell(card_w - 4, 7, val)

    pdf.set_y(y_top + 21)

    # Section 2: Breakdowns (Levels, Projects, Environments, Releases)
    pdf.set_font(font_family, "B", 11)
    pdf.cell(
        0,
        7,
        _safe_text("2. Розподіл подій за рівнями, проєктами та релізами", has_unicode),
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )
    pdf.set_font(font_family, "", 8.5)
    pdf.set_text_color(30, 41, 59)

    def _fmt_map(d: dict[str, int]) -> str:
        if not d:
            return "немає даних"
        return ", ".join(f"{k}: {v}" for k, v in d.items())

    for lbl, dct in (
        ("Рівні", report_data["by_level"]),
        ("Проєкти", report_data["by_project"]),
        ("Середовища", report_data["by_environment"]),
        ("Релізи", report_data["by_release"]),
    ):
        pdf.set_x(10)
        pdf.multi_cell(
            190,
            5.2,
            _safe_text(f"• {lbl}: {_fmt_map(dct)}", has_unicode, 240),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

    pdf.ln(3)

    # Section 3: Detailed Issues Table
    pdf.set_font(font_family, "B", 11)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(
        0,
        7,
        _safe_text(f"3. Детальний перелік помилок (показано до 30 з {kpi['total_issues']})", has_unicode),
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )

    issues = report_data["issues"]
    if not issues:
        pdf.set_font(font_family, "", 9)
        pdf.set_text_color(100, 116, 139)
        pdf.cell(
            0,
            8,
            _safe_text("За обраний період помилок не зафіксовано.", has_unicode),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )
    else:
        # Table header
        col_w = [12, 26, 74, 16, 22, 16, 24]
        headers = ["ID", "Проєкт", "Заголовок / Джерело", "Рівень", "Статус", "Події", "Остання"]
        pdf.set_fill_color(30, 41, 59)
        pdf.set_text_color(248, 250, 252)
        pdf.set_font(font_family, "B", 8)
        for w, h in zip(col_w, headers):
            pdf.cell(w, 7, _safe_text(h, has_unicode, 24), border=1, fill=True, align="L")
        pdf.ln()

        pdf.set_text_color(15, 23, 42)
        for idx, item in enumerate(issues):
            if pdf.get_y() > 262:
                pdf.add_page()
            fill = idx % 2 == 1
            pdf.set_fill_color(248, 250, 252)
            pdf.set_font(font_family, "", 7.5)
            st_label = _STATUS_LABELS_UA.get(item["status"], item["status"])
            if item["is_regression"]:
                st_label += " (регр.)"
            title_cell = _safe_text(item["title"], has_unicode, 46)
            row_vals = [
                f"#{item['id']}",
                _safe_text(item["project_name"], has_unicode, 16),
                title_cell,
                _safe_text(item["level"].upper(), has_unicode, 8),
                _safe_text(st_label, has_unicode, 14),
                f"{item['events_period']}/{item['events_total']}",
                _safe_text(item["last_seen"], has_unicode, 16),
            ]
            for w, val in zip(col_w, row_vals):
                pdf.cell(w, 6.5, val, border=1, fill=fill)
            pdf.ln()

            if item["culprit"] and item["culprit"] != "—":
                pdf.set_font(font_family, "", 7)
                pdf.set_text_color(71, 85, 105)
                pdf.cell(
                    190,
                    4.8,
                    _safe_text(
                        f"   Місце: {item['culprit']}  |  Реліз: {item['release']}  |  Середовище: {item['environment']}",
                        has_unicode,
                        125,
                    ),
                    border="LRB",
                    new_x=XPos.LMARGIN,
                    new_y=YPos.NEXT,
                )
                pdf.set_text_color(15, 23, 42)

            for note in item.get("notes") or []:
                pdf.set_font(font_family, "", 7)
                pdf.set_text_color(30, 64, 175)
                pdf.multi_cell(
                    190,
                    4.5,
                    _safe_text(f"   Нотатка ({note['author']}, {note['created_at']}): {note['body']}", has_unicode, 200),
                    border="LRB",
                )
                pdf.set_text_color(15, 23, 42)

    raw_bytes = bytes(pdf.output())
    sha = hashlib.sha256(raw_bytes).hexdigest()
    return raw_bytes, sha
