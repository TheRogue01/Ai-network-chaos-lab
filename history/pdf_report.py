"""PDF reports (reportlab). Uses the standard PDF fonts, so text is simplified to Latin-1."""

import io
import json
import re
from datetime import datetime
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from experiments.runner import format_value

_REPLACEMENTS = {
    "\u2192": "->", "\u2265": ">=", "\u2264": "<=", "\u2713": "ok", "\u2705": "[OK]", "\u274c": "[X]",
    "\u2014": "-", "\u2013": "-", "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
}


def _clean(value):
    text = "" if value is None else str(value)
    for old, new in _REPLACEMENTS.items():
        text = text.replace(old, new)
    return text.encode("cp1252", "replace").decode("cp1252")


def _when(t):
    return "" if t is None else datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def _styles():
    base = getSampleStyleSheet()
    return {
        "title": ParagraphStyle("title", parent=base["Title"], fontSize=20, spaceAfter=4),
        "subtitle": ParagraphStyle("subtitle", parent=base["Normal"], fontSize=11,
                                   textColor=colors.HexColor("#555555"), spaceAfter=10),
        "h2": ParagraphStyle("h2", parent=base["Heading2"], fontSize=13, spaceBefore=12, spaceAfter=4,
                             textColor=colors.HexColor("#0b5d4b")),
        "h3": ParagraphStyle("h3", parent=base["Heading3"], fontSize=11, spaceBefore=8, spaceAfter=3),
        "body": ParagraphStyle("body", parent=base["BodyText"], fontSize=9.5, leading=13),
        "bullet": ParagraphStyle("bullet", parent=base["BodyText"], fontSize=9.5, leading=13,
                                 leftIndent=14, bulletIndent=4),
        "small": ParagraphStyle("small", parent=base["BodyText"], fontSize=8, leading=10),
        "note": ParagraphStyle("note", parent=base["BodyText"], fontSize=8, leading=10,
                               textColor=colors.HexColor("#666666")),
    }


def _p(text, style):
    return Paragraph(escape(_clean(text)), style)


def _inline(text):
    text = escape(_clean(text))
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"`(.+?)`", r'<font face="Courier">\1</font>', text)
    return text


def _markdown(text, st):
    flow = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            flow.append(Spacer(1, 4))
        elif stripped.startswith("## "):
            flow.append(Paragraph(_inline(stripped[3:]), st["h3"]))
        elif stripped.startswith("# "):
            flow.append(Paragraph(_inline(stripped[2:]), st["h2"]))
        elif stripped.startswith(("- ", "* ")):
            flow.append(Paragraph(_inline(stripped[2:]), st["bullet"], bulletText="-"))
        else:
            flow.append(Paragraph(_inline(stripped), st["body"]))
    return flow


def _table(data, st, widths_cm):
    rows = []
    for i, row in enumerate(data):
        cells = []
        for cell in row:
            text = escape(_clean(cell))
            cells.append(Paragraph(f"<b>{text}</b>" if i == 0 else text, st["small"]))
        rows.append(cells)
    table = Table(rows, colWidths=[w * cm for w in widths_cm], repeatRows=1)
    table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#c8c8c8")),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8f3f0")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _footer(canvas, doc):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.grey)
    canvas.drawString(2 * cm, 1.2 * cm, "AI Network Chaos Lab")
    canvas.drawRightString(A4[0] - 2 * cm, 1.2 * cm, f"Page {doc.page}")
    canvas.restoreState()


def _build(story, title):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=2 * cm, rightMargin=2 * cm,
                            topMargin=2 * cm, bottomMargin=2 * cm, title=_clean(title),
                            author="AI Network Chaos Lab")
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()


def _change_text(row):
    if row.get("change") is None:
        return ""
    text = f"{row['change']:+.1f}"
    if row.get("change_pct") is not None:
        text += f" ({row['change_pct']:+.0f}%)"
    return text


# =====================================================================
# experiment report
# =====================================================================

def experiment_pdf(exp):
    st = _styles()
    story = [
        _p("Experiment report", st["title"]),
        _p(f"{exp['scenario_name']} on {exp['target_server']}", st["subtitle"]),
        _table([
            ["Item", "Value"],
            ["Run id", exp["id"]],
            ["Protocol", str(exp.get("protocol", "")).upper()],
            ["Random seed", exp.get("seed")],
            ["Started", _when(exp.get("started_at"))],
            ["Duration", f"{exp.get('duration_s') or 0:.1f} s"],
            ["Problem left active", "yes" if exp.get("problem_left_active") else "no"],
        ], st, [5, 12]),
        _p("What this experiment tests", st["h2"]),
        _p(exp.get("description"), st["body"]),
        _p("What should be seen: " + str(exp.get("expectation") or ""), st["body"]),
        _p("Parameters and settings applied", st["h2"]),
        _table([["Parameter", "Value"]] + [[k, f"{v:g}" if isinstance(v, (int, float)) else v]
                                           for k, v in (exp.get("params") or {}).items()], st, [8, 9]),
        Spacer(1, 6),
        _table([["Link setting during the problem", "Value"]] + [[k, v] for k, v in
                                                                 (exp.get("config_applied") or {}).items()],
               st, [8, 9]),
    ]

    left_active = exp.get("problem_left_active")
    rows = [["Metric", "Baseline", "With problem", "After recovery", "Change"]]
    for r in exp.get("comparison") or []:
        rows.append([r["label"], format_value(r.get("baseline"), r.get("unit", "")),
                     format_value(r.get("problem"), r.get("unit", "")),
                     "not run" if left_active else format_value(r.get("recovery"), r.get("unit", "")),
                     _change_text(r)])
    story += [_p("Results: before, during and after", st["h2"]), _table(rows, st, [5.5, 2.6, 3, 3, 2.9])]

    story.append(_p("Judgement", st["h2"]))
    story.append(_p(f"Problem measurable: {'yes' if exp.get('effect_observed') else 'NO'}. "
                    f"{exp.get('effect_text') or ''}", st["body"]))
    if left_active:
        story.append(_p("Recovery: not run, the problem was left active on purpose.", st["body"]))
    else:
        story.append(_p(f"Recovery verified: {'yes' if exp.get('recovery_verified') else 'NO'}. "
                        f"{exp.get('verify_text') or ''}", st["body"]))

    story.append(_p("Timeline", st["h2"]))
    story.append(_table([["Seconds", "What happened"]] + [[f"{t['t_offset_s']:.1f}", t["message"]]
                                                          for t in exp.get("timeline") or []], st, [2.5, 14.5]))

    events = (exp.get("events") or [])[:25]
    if events:
        story.append(_p("Events recorded during the run", st["h2"]))
        story.append(_table([["Time", "Level", "Source", "Message"]] + [
            [datetime.fromtimestamp(e["time"]).strftime("%H:%M:%S"), e["level"], e["source"], e["message"]]
            for e in events], st, [2, 2, 4, 9]))

    story.append(Spacer(1, 10))
    story.append(_p(exp.get("basis") or "", st["note"]))
    return _build(story, f"Experiment {exp['id']}")


# =====================================================================
# investigation report
# =====================================================================

def investigation_pdf(inv, actions=None):
    st = _styles()
    usage = inv.get("usage") or {}
    cost = inv.get("est_cost_usd")
    took = (inv.get("finished_at") or inv.get("started_at") or 0) - (inv.get("started_at") or 0)
    story = [
        _p("AI Network Doctor investigation", st["title"]),
        _p(f"Investigation {inv['id']}", st["subtitle"]),
        _table([
            ["Item", "Value"],
            ["Started", _when(inv.get("started_at"))],
            ["Duration", f"{took:.0f} s"],
            ["Model", inv.get("model")],
            ["Stop reason", inv.get("stop_reason")],
            ["Tool calls", inv.get("tool_calls")],
            ["Tokens (in / out)", f"{usage.get('input_tokens')} / {usage.get('output_tokens')}"],
            ["Estimated cost", "n/a" if cost is None else f"${cost:.4f}"],
            ["Symptom reported by the user", inv.get("question") or "(none)"],
        ], st, [5, 12]),
    ]

    for i, report in enumerate(inv.get("reports") or []):
        story.append(_p("Diagnosis" if i == 0 else f"Report {i + 1}", st["h2"]))
        story.extend(_markdown(report, st))

    evidence = inv.get("evidence") or []
    if evidence:
        story.append(_p("Evidence", st["h2"]))
        story.append(_table([["Id", "Tool", "Input", "Result"]] + [
            [e["id"], e["tool"], json.dumps(e.get("input")), e.get("summary")] for e in evidence],
            st, [1.2, 3.6, 4.7, 7.5]))

    if actions:
        story.append(_p("Recovery actions", st["h2"]))
        for a in actions:
            story.append(_p(f"{a['proposal_id']}: {a.get('title')} on {a.get('server')} "
                            f"(status: {a.get('status')})", st["h3"]))
            story.append(_p("The Doctor's reason: " + str(a.get("reason") or "(none)"), st["body"]))
            if a.get("verdict"):
                story.append(_p(f"Verdict: {a['verdict']}. {a.get('explanation') or ''}", st["body"]))
            comparison = a.get("comparison") or []
            if comparison:
                story.append(Spacer(1, 4))
                story.append(_table([["Test", "Metric", "Before", "After"]] + [
                    [c["test"], c["label"], format_value(c.get("before"), c.get("unit", "")),
                     format_value(c.get("after"), c.get("unit", ""))] for c in comparison],
                    st, [3, 6, 4, 4]))

    story.append(Spacer(1, 10))
    story.append(_p("All measurements come from a simulation on the loopback interface. UDP loss is "
                    "application-level (sequence-number based), not physical packet loss. No TCP "
                    "retransmission counts are claimed. The AI's explanations are only as reliable as the "
                    "evidence cited.", st["note"]))
    return _build(story, f"Investigation {inv['id']}")
