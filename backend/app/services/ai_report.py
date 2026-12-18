from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, Issue, IssueNote, Project

_VOLATILE_URL_RE = re.compile(r"https?://\S+|/api/\S+", re.IGNORECASE)
_VOLATILE_NUM_RE = re.compile(r"\b\d{2,}\b")
_WS_RE = re.compile(r"\s+")

_KEEP_REQUEST_KEYS = (
    "method",
    "url",
    "path",
    "query_string",
    "status_code",
    "viewport",
    "user_agent",
)


def _trim(val: Any, max_len: int = 240) -> str:
    s = str(val or "").strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


def _fmt_iso(dt: datetime | None) -> str:
    if dt is None:
        return "-"
    return dt.strftime("%Y-%m-%d %H:%M UTC")


def _normalize_for_cluster(text: str) -> str:
    s = _VOLATILE_URL_RE.sub("<url>", text or "")
    s = _VOLATILE_NUM_RE.sub("<n>", s)
    s = _WS_RE.sub(" ", s).strip().lower()
    return s[:160]


def _parse_json(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        return raw
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return None
    return None


def _cluster_key(issue: Issue, ev: Event | None) -> tuple[Any, ...]:
    exc_type = (ev.exception_type if ev and ev.exception_type else "") or ""
    msg = (ev.message if ev and ev.message else issue.title) or ""
    norm_msg = _normalize_for_cluster(msg)
    ua = ""
    req_obj = _parse_json(ev.request_json) if ev else None
    if isinstance(req_obj, dict):
        ua = str(req_obj.get("user_agent") or "")[:90]
    if exc_type == "ApiNetworkError" or "load failed" in norm_msg or "failed to fetch" in norm_msg:
        return ("net", issue.project_id, exc_type, norm_msg, ua)
    culprit_norm = _normalize_for_cluster(issue.culprit or "")
    return ("std", issue.project_id, exc_type, culprit_norm, norm_msg)


def _format_stacktrace(frames: Any) -> list[str]:
    frames = _parse_json(frames)
    if not isinstance(frames, list) or not frames:
        return []
    in_app = [f for f in frames if isinstance(f, dict) and f.get("in_app")]
    lib = [f for f in frames if isinstance(f, dict) and not f.get("in_app")]
    selected = in_app[-12:] if in_app else lib[-4:]
    if in_app and lib:
        # Include the topmost lib frame if it's the crash origin
        top_lib = lib[-1]
        if top_lib not in selected:
            selected = [*selected, top_lib]
    lines: list[str] = []
    for f in selected:
        fn = f.get("filename") or "?"
        line = f.get("lineno") or "?"
        func_name = f.get("function") or "<anonymous>"
        tag = "in_app" if f.get("in_app") else "lib"
        lines.append(f"  at {fn}:{line} in {func_name} [{tag}]")
    return lines


def _compact_request(req: Any) -> dict[str, Any]:
    req = _parse_json(req)
    if not isinstance(req, dict):
        return {}
    out: dict[str, Any] = {}
    for k in _KEEP_REQUEST_KEYS:
        v = req.get(k)
        if v is None or v == "":
            continue
        out[k] = _trim(v, 180) if isinstance(v, str) else v
    return out


def _compact_extra(extra: Any) -> dict[str, Any]:
    extra = _parse_json(extra)
    if not isinstance(extra, dict):
        return {}
    out: dict[str, Any] = {}
    for idx, (k, v) in enumerate(extra.items()):
        if idx >= 8:
            break
        if v is None or v == "":
            continue
        if isinstance(v, (dict, list)):
            out[k] = _trim(json.dumps(v, ensure_ascii=False), 200)
        else:
            out[k] = _trim(v, 220)
    return out


def _format_breadcrumbs(crumbs: Any) -> list[str]:
    crumbs = _parse_json(crumbs)
    if not isinstance(crumbs, list) or not crumbs:
        return []
    lines: list[str] = []
    for c in crumbs[-5:]:
        if not isinstance(c, dict):
            continue
        ts = str(c.get("timestamp") or "")
        time_part = ts[11:19] if len(ts) >= 19 else ts[:8]
        cat = c.get("category") or "event"
        msg = _trim(c.get("message") or "", 140)
        lines.append(f"- `{time_part}` **{cat}**: {msg}")
    return lines


async def build_bulk_ai_report(
    db: AsyncSession,
    issues: list[Issue],
    projects_by_id: dict[int, Project],
    *,
    group_similar: bool = True,
    include_breadcrumbs: bool = True,
    include_notes: bool = True,
    period_label: str | None = None,
) -> dict[str, Any]:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    date_tag = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    filename = f"tracebox-ai-report-{date_tag}.md"

    if not issues:
        md = "# TraceBox — Звіт для ШІ\n\nНемає помилок для експорту за обраними критеріями.\n"
        return {
            "markdown": md,
            "issues_count": 0,
            "clusters_count": 0,
            "total_events": 0,
            "char_count": len(md),
            "approx_tokens": max(1, round(len(md) / 3.6)),
            "filename": filename,
        }

    issue_ids = [i.id for i in issues]

    # Batch-fetch latest event per issue (no N+1)
    latest_subq = (
        select(Event.issue_id, func.max(Event.id).label("max_id"))
        .where(Event.issue_id.in_(issue_ids))
        .group_by(Event.issue_id)
        .subquery()
    )
    ev_rows = (
        await db.execute(
            select(Event).join(latest_subq, Event.id == latest_subq.c.max_id)
        )
    ).scalars().all()
    events_by_issue: dict[int, Event] = {ev.issue_id: ev for ev in ev_rows}

    # Batch-fetch notes if requested
    notes_by_issue: dict[int, list[IssueNote]] = defaultdict(list)
    if include_notes:
        note_rows = (
            await db.execute(
                select(IssueNote)
                .where(IssueNote.issue_id.in_(issue_ids))
                .order_by(IssueNote.created_at.desc())
            )
        ).scalars().all()
        for n in note_rows:
            if len(notes_by_issue[n.issue_id]) < 5:
                notes_by_issue[n.issue_id].append(n)

    # Summary stats
    total_events = sum(i.events_count for i in issues)
    levels = Counter(i.level for i in issues)
    releases = sorted({i.last_release for i in issues if i.last_release})
    proj_names = sorted(
        {
            projects_by_id[i.project_id].name
            for i in issues
            if i.project_id in projects_by_id
        }
    )

    # Group issues into clusters (or 1-per-issue when group_similar=False)
    clusters: list[list[Issue]] = []
    if group_similar:
        grouped: dict[tuple[Any, ...], list[Issue]] = {}
        for issue in issues:
            key = _cluster_key(issue, events_by_issue.get(issue.id))
            grouped.setdefault(key, []).append(issue)
        clusters = list(grouped.values())
    else:
        clusters = [[i] for i in issues]

    lines: list[str] = [
        "# TraceBox — Зведений звіт помилок для ШІ",
        "",
        f"- **Сформовано:** {now_str}",
        f"- **Проєкти:** {', '.join(proj_names) if proj_names else '-'}",
        f"- **Релізи:** {', '.join(releases) if releases else '-'}",
    ]
    if period_label:
        lines.append(f"- **Період:** {period_label}")
    level_str = ", ".join(f"{k}: {v}" for k, v in levels.most_common())
    cluster_note = (
        f" (згорнуто у **{len(clusters)}** груп)"
        if group_similar and len(clusters) < len(issues)
        else ""
    )
    lines.extend(
        [
            f"- **Вибрано інцидентів:** {len(issues)}{cluster_note} | **Усього подій:** {total_events}",
            f"- **Рівні:** {level_str}",
            "",
            "---",
            "",
        ]
    )

    for idx, group in enumerate(clusters, start=1):
        primary = group[0]
        proj = projects_by_id.get(primary.project_id)
        proj_label = f"{proj.name} (`{proj.slug}`)" if proj else f"project#{primary.project_id}"
        ev = events_by_issue.get(primary.id)

        if len(group) == 1:
            lines.append(f"## {idx}. Issue #{primary.id}: {_trim(primary.title, 180)}")
            lines.append(
                f"- **Проєкт:** {proj_label} | **Рівень:** `{primary.level}` | **Статус:** `{primary.status}`"
                f" | **Реліз:** `{primary.last_release or '-'}` | **Середовище:** `{primary.last_environment}`"
            )
            lines.append(
                f"- **Подій:** {primary.events_count} ({_fmt_iso(primary.first_seen)} → {_fmt_iso(primary.last_seen)})"
            )
        else:
            ids_str = ", ".join(f"#{x.id}" for x in group)
            sum_events = sum(x.events_count for x in group)
            first_dt = min(x.first_seen for x in group)
            last_dt = max(x.last_seen for x in group)
            exc_head = (ev.exception_type if ev and ev.exception_type else primary.level.upper())
            lines.append(f"## {idx}. Кластер із {len(group)} схожих інцидентів ({exc_head})")
            lines.append(f"- **IDs:** {ids_str}")
            lines.append(
                f"- **Проєкт:** {proj_label} | **Рівень:** `{primary.level}` | **Реліз:** `{primary.last_release or '-'}`"
                f" | **Середовище:** `{primary.last_environment}`"
            )
            lines.append(
                f"- **Подій разом:** {sum_events} ({_fmt_iso(first_dt)} → {_fmt_iso(last_dt)})"
            )
            sample_urls: list[str] = []
            for x in group[:15]:
                x_ev = events_by_issue.get(x.id)
                x_req = _parse_json(x_ev.request_json) if x_ev else None
                url = x_req.get("url") if isinstance(x_req, dict) else None
                sample_urls.append(f"#{x.id}: `{_trim(url or x.culprit or x.title, 120)}` ({x.events_count}x)")
            if len(group) > 15:
                sample_urls.append(f"... та ще {len(group) - 15}")
            lines.append("- **Зачеплені точки:**")
            for u in sample_urls:
                lines.append(f"  - {u}")

        # Message
        msg = (ev.message if ev and ev.message else primary.title) or ""
        if msg:
            lines.extend(["", "**Повідомлення:**", "```", _trim(msg, 600), "```"])

        # Stack trace
        if ev:
            st_lines = _format_stacktrace(ev.stacktrace_json)
            if st_lines:
                lines.extend(["", "**Stack Trace:**", "```", *st_lines, "```"])

            # Compact request (no noisy headers)
            req = _compact_request(ev.request_json)
            if req:
                lines.extend(
                    [
                        "",
                        "**Request:**",
                        "```json",
                        json.dumps(req, ensure_ascii=False, indent=2),
                        "```",
                    ]
                )

            # Compact extra
            extra = _compact_extra(ev.extra_json)
            if extra:
                lines.extend(
                    [
                        "",
                        "**Extra:**",
                        "```json",
                        json.dumps(extra, ensure_ascii=False, indent=2),
                        "```",
                    ]
                )

            # Last 5 breadcrumbs
            if include_breadcrumbs:
                bc_lines = _format_breadcrumbs(ev.breadcrumbs_json)
                if bc_lines:
                    lines.extend(["", "**Останні дії (breadcrumbs):**", *bc_lines])

        # Notes
        if include_notes:
            group_notes = [n for x in group for n in notes_by_issue.get(x.id, [])]
            if group_notes:
                lines.append("")
                lines.append("**Нотатки команди:**")
                for n in group_notes[:5]:
                    lines.append(f"- `{n.author_username}` ({_fmt_iso(n.created_at)}): {_trim(n.body, 240)}")

        lines.extend(["", "---", ""])

    lines.append(
        "> **Завдання для ШІ:** Проаналізуй кореневі причини помилок вище, визнач пріоритети та запропонуй мінімальні, безпечні виправлення."
    )
    md = "\n".join(lines).strip() + "\n"
    return {
        "markdown": md,
        "issues_count": len(issues),
        "clusters_count": len(clusters),
        "total_events": total_events,
        "char_count": len(md),
        "approx_tokens": max(1, round(len(md) / 3.6)),
        "filename": filename,
    }
