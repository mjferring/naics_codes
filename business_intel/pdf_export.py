"""Generate a print-optimised HTML report of all non-paint-unlikely companies."""
from __future__ import annotations

import html
import sqlite3
from datetime import datetime


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def esc(value) -> str:
    """HTML-escape a value, returning '' for None."""
    if value is None or value == "":
        return ""
    return html.escape(str(value))


def val(value, fallback: str = "—") -> str:
    v = esc(value)
    return v if v else fallback


def money(value) -> str:
    if value is None:
        return "—"
    try:
        return f"${float(value):,.0f}"
    except (TypeError, ValueError):
        return str(value)


def number(value) -> str:
    if value is None:
        return "—"
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return str(value)


def quality_class(score) -> str:
    try:
        s = float(score)
    except (TypeError, ValueError):
        return ""
    if s < 55:
        return "badge-low"
    if s < 75:
        return "badge-mid"
    return "badge-high"


def marketing_outlook(score) -> str:
    try:
        s = float(score)
    except (TypeError, ValueError):
        return "Unknown"
    if s >= 85:
        return "Ready for segmented, personalised multi-channel campaigns"
    if s >= 70:
        return "Ready with light enrichment"
    if s >= 55:
        return "Usable — campaign personalisation is limited"
    if s >= 40:
        return "Needs enrichment before modern campaigns"
    return "Not campaign-ready"


INTEL_LABELS = {
    "buying_signal": ("Buying Signal", "type-buying"),
    "hiring": ("Hiring", "type-hiring"),
    "news": ("News", "type-news"),
    "customer_signal": ("Customer Signal", "type-customer"),
    "social": ("Social", "type-social"),
    "company_page": ("Company Page", "type-page"),
}


# ---------------------------------------------------------------------------
# Section builders
# ---------------------------------------------------------------------------

def _fact_row(label: str, value: str) -> str:
    if not value or value == "—":
        return ""
    return f'<div class="fact"><span>{esc(label)}</span><strong>{value}</strong></div>'


def _render_snapshot(c: dict, p: dict) -> str:
    address_parts = [c.get("street"), c.get("city"), c.get("state"), c.get("postal_code")]
    address = ", ".join(p for p in address_parts if p) or "—"
    rows = [
        _fact_row("Phone", val(c.get("phone"))),
        _fact_row("Email", val(c.get("email"))),
        _fact_row("Website", val(c.get("website"))),
        _fact_row("LinkedIn", val(c.get("linkedin_url"))),
        _fact_row("Address", address),
        _fact_row("NAICS", val(c.get("primary_naics"))),
        _fact_row("Industry", val(c.get("naics_title"))),
        _fact_row("Employees", number(c.get("employee_count"))),
        _fact_row("Revenue", money(c.get("annual_revenue"))),
        _fact_row("Fax", val(p.get("fax"))),
        _fact_row("Year established", val(p.get("year_established"))),
        _fact_row("Business type", val(p.get("type_of_business"))),
        _fact_row("Location type", val(p.get("location_type"))),
        _fact_row("Square footage", val(p.get("square_footage"))),
        _fact_row("Federal contractor", val(p.get("federal_contractor"))),
        _fact_row("Credit score", val(p.get("credit_score_alpha"))),
        _fact_row("Parent company", val(p.get("parent_company_name"))),
    ]
    inner = "\n".join(r for r in rows if r)
    return f'<div class="facts">{inner}</div>'


def _render_quality(c: dict, intel_count: int) -> str:
    rows = [
        _fact_row("Quality score", f'{val(c.get("quality_score"))} ({val(c.get("quality_grade"))})'),
        _fact_row("Marketing score", f'{val(c.get("marketing_score"))} ({val(c.get("marketing_grade"))})'),
        _fact_row("Campaign outlook", marketing_outlook(c.get("marketing_score"))),
        _fact_row("Sales intel items", str(intel_count) if intel_count else "—"),
        _fact_row("Last updated", val(c.get("updated_at", "")[:10])),
    ]
    inner = "\n".join(r for r in rows if r)
    return f'<div class="facts">{inner}</div>'


def _render_executives(executives: list[dict]) -> str:
    if not executives:
        return '<p class="empty">No executives on record.</p>'
    parts = []
    for ex in executives:
        name = " ".join(p for p in (ex.get("first_name"), ex.get("last_name")) if p).strip() or "Unknown"
        rows = [
            _fact_row("Title", val(ex.get("title"))),
            _fact_row("Email", val(ex.get("email"))),
            _fact_row("Phone", val(ex.get("direct_phone"))),
            _fact_row("LinkedIn", val(ex.get("linkedin_url"))),
        ]
        inner = "\n".join(r for r in rows if r)
        parts.append(f'<div class="exec-card"><strong class="exec-name">{esc(name)}</strong><div class="facts">{inner}</div></div>')
    return "\n".join(parts)


def _render_intel(intelligence: list[dict]) -> str:
    if not intelligence:
        return '<p class="empty">No sales intelligence on record.</p>'
    parts = []
    for item in intelligence:
        itype = item.get("intel_type", "news")
        label, cls = INTEL_LABELS.get(itype, ("Intel", "type-news"))
        score = item.get("relevance_score") or 0
        pct = min(100, max(0, int(float(score))))
        highlight = " intel-highlight" if pct >= 70 else ""
        title = esc(item.get("title") or "")
        summary = esc(item.get("summary") or "")
        sales_use = esc(item.get("sales_use") or "")
        url = esc(item.get("url") or item.get("source_url") or "")
        date_str = (item.get("published_at") or item.get("discovered_at") or "")[:10]

        sales_block = f'<div class="sales-use">{sales_use}</div>' if sales_use else ""
        source_block = f'<a class="intel-source" href="{url}" target="_blank">Source</a>' if url else ""
        date_block = f'<span class="intel-date">{esc(date_str)}</span>' if date_str else ""

        parts.append(f"""
<div class="intel-card{highlight}">
  <div class="intel-header">
    <span class="intel-badge {cls}">{esc(label)}</span>
    <span class="intel-score">{pct}%</span>
  </div>
  <div class="intel-bar"><div class="intel-fill" style="width:{pct}%"></div></div>
  <h3 class="intel-title">{title}</h3>
  <p class="intel-summary">{summary}</p>
  {sales_block}
  <div class="intel-footer">{date_block}{source_block}</div>
</div>""")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Per-company page
# ---------------------------------------------------------------------------

def _company_page(c: dict, p: dict, executives: list[dict], intelligence: list[dict]) -> str:
    name = esc(c.get("name") or "Unknown Company")
    subtitle = esc(c.get("naics_title") or "")
    qcls = quality_class(c.get("quality_score"))
    mcls = quality_class(c.get("marketing_score"))
    qbadge = f'<span class="badge {qcls}">{val(c.get("quality_grade"))} {val(c.get("quality_score"))}</span>'
    mbadge = f'<span class="badge {mcls}">Mktg {val(c.get("marketing_grade"))} {val(c.get("marketing_score"))}</span>'

    description = esc(p.get("description") or "")
    desc_block = f'<p class="description">{description}</p>' if description else '<p class="empty">No description available.</p>'

    snapshot_html = _render_snapshot(c, p)
    quality_html = _render_quality(c, len(intelligence))
    exec_html = _render_executives(executives)
    intel_html = _render_intel(intelligence)

    return f"""
<div class="company-page">
  <div class="company-hero">
    <div class="company-hero-main">
      <h2 class="company-name">{name}</h2>
      <p class="company-subtitle">{subtitle}</p>
    </div>
    <div class="company-badges">{qbadge}{mbadge}</div>
  </div>

  <div class="two-col">
    <div class="panel">
      <h3 class="section-title">Company Snapshot</h3>
      {snapshot_html}
    </div>
    <div class="panel">
      <h3 class="section-title">Quality &amp; Marketing</h3>
      {quality_html}
      <h3 class="section-title" style="margin-top:16px">Executives</h3>
      {exec_html}
    </div>
  </div>

  <div class="panel full">
    <h3 class="section-title">Description</h3>
    {desc_block}
  </div>

  <div class="panel full">
    <h3 class="section-title">Sales Intelligence ({len(intelligence)} items)</h3>
    <div class="intel-grid">
      {intel_html}
    </div>
  </div>
</div>
"""


# ---------------------------------------------------------------------------
# CSS
# ---------------------------------------------------------------------------

CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }

body {
  font: 11px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  color: #1d2430;
  background: #fff;
}

/* ---- Report header ---- */
.report-header {
  padding: 24px 32px 16px;
  border-bottom: 2px solid #0f766e;
  margin-bottom: 0;
}
.report-header h1 { font-size: 20px; color: #0f766e; }
.report-header p { color: #667085; font-size: 11px; margin-top: 4px; }

/* ---- Per-company page ---- */
.company-page {
  padding: 20px 32px;
  border-bottom: 1px solid #d9dee7;
  page-break-after: always;
}
.company-page:last-child { page-break-after: avoid; border-bottom: none; }

.company-hero {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  margin-bottom: 14px;
  padding-bottom: 10px;
  border-bottom: 1px solid #edf0f5;
}
.company-name { font-size: 16px; font-weight: 800; color: #0f766e; }
.company-subtitle { font-size: 11px; color: #667085; margin-top: 2px; }
.company-badges { display: flex; gap: 6px; flex-shrink: 0; align-items: center; }

/* ---- Layout ---- */
.two-col {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin-bottom: 10px;
}
.full { margin-bottom: 10px; }

.panel {
  border: 1px solid #edf0f5;
  border-radius: 6px;
  padding: 12px;
  background: #fafbfc;
}

.section-title {
  font-size: 11px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: #344054;
  margin-bottom: 8px;
}

/* ---- Facts grid ---- */
.facts { display: grid; gap: 5px; }
.fact {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 10.5px;
  border-bottom: 1px solid #f2f4f7;
  padding-bottom: 4px;
}
.fact span { color: #667085; flex-shrink: 0; }
.fact strong { text-align: right; font-weight: 600; word-break: break-word; }

/* ---- Badges ---- */
.badge {
  display: inline-flex;
  align-items: center;
  padding: 3px 8px;
  border-radius: 999px;
  font-weight: 800;
  font-size: 10px;
  background: #f2f4f7;
  color: #344054;
}
.badge-low { background: #fee4e2; color: #b42318; }
.badge-mid { background: #fef3c7; color: #b45309; }
.badge-high { background: #d1fae5; color: #047857; }

/* ---- Description ---- */
.description { font-size: 11px; line-height: 1.6; color: #344054; }
.empty { color: #9ca3af; font-style: italic; font-size: 10.5px; }

/* ---- Executives ---- */
.exec-card { margin-bottom: 10px; padding-bottom: 10px; border-bottom: 1px solid #f2f4f7; }
.exec-card:last-child { border-bottom: none; margin-bottom: 0; padding-bottom: 0; }
.exec-name { font-size: 11px; font-weight: 700; display: block; margin-bottom: 5px; }

/* ---- Intel ---- */
.intel-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.intel-card {
  border: 1px solid #edf0f5;
  border-radius: 6px;
  padding: 10px;
  background: #fff;
  font-size: 10.5px;
}
.intel-highlight {
  border-color: #fcd34d;
  background: #fffdf0;
}
.intel-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 4px;
}
.intel-badge {
  display: inline-block;
  padding: 1px 6px;
  border-radius: 3px;
  font-size: 9px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.intel-score { font-size: 9px; color: #9ca3af; }
.type-buying   { background: #fff3cd; color: #92400e; }
.type-hiring   { background: #dbeafe; color: #1e40af; }
.type-news     { background: #f3f4f6; color: #374151; }
.type-customer { background: #ede9fe; color: #5b21b6; }
.type-social   { background: #e0e7ff; color: #3730a3; }
.type-page     { background: #f3f4f6; color: #6b7280; }
.intel-bar { height: 2px; background: #e5e7eb; border-radius: 2px; margin-bottom: 6px; }
.intel-fill { height: 100%; background: #0f766e; border-radius: 2px; }
.intel-title { font-size: 11px; font-weight: 700; margin-bottom: 4px; color: #1d2430; }
.intel-summary { color: #4b5563; font-size: 10.5px; line-height: 1.5; margin-bottom: 6px; }
.sales-use {
  padding: 5px 8px;
  border-left: 2px solid #0f766e;
  background: #eef8f6;
  color: #344054;
  font-size: 10px;
  margin-bottom: 6px;
}
.intel-footer { display: flex; justify-content: space-between; font-size: 9px; color: #9ca3af; margin-top: 4px; }
.intel-source { color: #0f766e; text-decoration: none; }
.intel-date { color: #9ca3af; }

/* ---- Print ---- */
@page {
  size: Letter;
  margin: 0.5in;
}
@media print {
  body { font-size: 10px; }
  .company-page { page-break-after: always; padding: 0 0 16px; }
  .company-page:last-child { page-break-after: avoid; }
  .intel-grid { grid-template-columns: 1fr 1fr; }
  a { color: inherit; text-decoration: none; }
}
"""


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def generate_pdf_html(conn: sqlite3.Connection) -> str:
    """Return a complete HTML document for all non-paint-unlikely companies."""
    companies = conn.execute(
        """
        SELECT * FROM company_search
        WHERE paint_unlikely = 0
        ORDER BY marketing_score DESC, quality_score DESC
        """
    ).fetchall()

    total = len(companies)
    generated_at = datetime.now().strftime("%B %d, %Y at %I:%M %p")

    pages = []
    for c in companies:
        cid = c["id"]

        profile_row = conn.execute(
            "SELECT * FROM company_profiles WHERE company_id = ?", (cid,)
        ).fetchone()
        p = dict(profile_row) if profile_row else {}

        executives = conn.execute(
            """
            SELECT * FROM executives
            WHERE company_id = ?
            ORDER BY
                CASE WHEN email IS NOT NULL THEN 0 ELSE 1 END,
                contact_confidence DESC,
                slot ASC
            """,
            (cid,),
        ).fetchall()

        intelligence = conn.execute(
            """
            SELECT * FROM company_intel
            WHERE company_id = ?
            ORDER BY relevance_score DESC
            """,
            (cid,),
        ).fetchall()

        pages.append(_company_page(
            dict(c),
            p,
            [dict(e) for e in executives],
            [dict(i) for i in intelligence],
        ))

    body = "\n".join(pages)

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Company Report — {esc(generated_at)}</title>
  <style>{CSS}</style>
</head>
<body>
  <div class="report-header">
    <h1>Company Report</h1>
    <p>{total:,} companies &mdash; Generated {esc(generated_at)} &mdash; Excludes paint-unlikely companies</p>
  </div>
  {body}
</body>
</html>"""
