"""Report generation for Portland Code Audit Tool."""
import csv
import html
import io
import json
from datetime import datetime
from typing import List


# --- Color constants ---
SEVERITY_COLORS = {
    "CRITICAL": "#dc2626",
    "HIGH": "#ea580c",
    "MEDIUM": "#ca8a04",
    "LOW": "#2563eb",
}

TYPE_COLORS = {
    "CONFLICT": "#dc2626",
    "REDUNDANCY": "#8b5cf6",
    "AMBIGUITY": "#ca8a04",
    "INCONSISTENCY": "#ea580c",
    "STREAMLINE": "#2563eb",
}


def _build_report_css() -> str:
    return """
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
            max-width: 900px;
            margin: 0 auto;
            padding: 20px;
            background: #fff;
            color: #1e293b;
            line-height: 1.6;
        }
        header {
            background: linear-gradient(135deg, #0d9488, #0f766e);
            color: white;
            padding: 30px;
            border-radius: 12px;
            margin-bottom: 30px;
        }
        header h1 { font-size: 1.8rem; margin-bottom: 5px; }
        header p { opacity: 0.9; font-size: 0.95rem; }

        .summary-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
            gap: 15px;
            margin-bottom: 30px;
        }
        .stat-card {
            background: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 8px;
            padding: 15px;
            text-align: center;
        }
        .stat-card .number { font-size: 2rem; font-weight: 700; }
        .stat-card .label { font-size: 0.85rem; color: #64748b; margin-top: 4px; }

        .breakdown-table {
            width: 100%;
            border-collapse: collapse;
            margin-bottom: 30px;
        }
        .breakdown-table th, .breakdown-table td {
            padding: 10px 15px;
            text-align: left;
            border-bottom: 1px solid #e2e8f0;
        }
        .breakdown-table th { background: #f1f5f9; font-weight: 600; }

        h2 {
            font-size: 1.4rem;
            margin: 30px 0 15px;
            padding-bottom: 8px;
            border-bottom: 2px solid #0d9488;
        }
        h3 { font-size: 1.15rem; margin: 25px 0 12px; }

        .severity-header {
            display: inline-block;
            color: white;
            padding: 4px 14px;
            border-radius: 6px;
            font-size: 1rem;
            font-weight: 600;
        }

        .finding-card {
            border: 1px solid #e2e8f0;
            border-radius: 8px;
            padding: 18px;
            margin-bottom: 16px;
            border-left: 4px solid #94a3b8;
            page-break-inside: avoid;
        }
        .finding-title { font-size: 1.05rem; font-weight: 600; margin-bottom: 8px; }
        .badge {
            display: inline-block;
            padding: 2px 10px;
            border-radius: 12px;
            font-size: 0.75rem;
            font-weight: 600;
            color: white;
            margin-right: 6px;
            margin-bottom: 6px;
        }
        .confidence { color: #64748b; font-size: 0.85rem; margin-left: 8px; }

        .finding-description { margin: 10px 0; color: #334155; }

        .affected-box {
            background: #f8fafc;
            border: 1px solid #e2e8f0;
            border-radius: 6px;
            padding: 12px;
            margin: 10px 0;
        }
        .affected-box h4 { font-size: 0.85rem; color: #64748b; margin-bottom: 8px; }
        .affected-item { margin-bottom: 6px; font-size: 0.9rem; }
        .affected-item strong { color: #0f766e; }
        .excerpt { color: #64748b; font-size: 0.85rem; font-style: italic; margin-left: 10px; }

        .recommendation-box {
            background: #f0fdf4;
            border: 1px solid #bbf7d0;
            border-radius: 6px;
            padding: 12px;
            margin: 10px 0;
        }
        .recommendation-box h4 { font-size: 0.85rem; color: #15803d; margin-bottom: 6px; }
        .recommendation-box p { color: #166534; font-size: 0.9rem; }

        footer {
            margin-top: 40px;
            padding-top: 20px;
            border-top: 1px solid #e2e8f0;
            text-align: center;
            color: #94a3b8;
            font-size: 0.85rem;
        }

        @media print {
            body { padding: 0; }
            header { border-radius: 0; }
            .finding-card { page-break-inside: avoid; }
        }
    """


def _build_summary_section(summary: dict) -> str:
    total = summary.get("total_findings", 0)
    by_severity = summary.get("by_severity", {})
    by_type = summary.get("by_type", {})
    total_sections = summary.get("total_sections", 0)

    critical = by_severity.get("CRITICAL", 0)
    high = by_severity.get("HIGH", 0)
    medium = by_severity.get("MEDIUM", 0)
    low = by_severity.get("LOW", 0)

    cards = f"""
    <div class="summary-grid">
        <div class="stat-card">
            <div class="number">{total}</div>
            <div class="label">Total Findings</div>
        </div>
        <div class="stat-card">
            <div class="number" style="color: #dc2626">{critical + high}</div>
            <div class="label">Critical + High</div>
        </div>
        <div class="stat-card">
            <div class="number" style="color: #ca8a04">{medium}</div>
            <div class="label">Medium</div>
        </div>
        <div class="stat-card">
            <div class="number" style="color: #2563eb">{low}</div>
            <div class="label">Low</div>
        </div>
        <div class="stat-card">
            <div class="number">{total_sections}</div>
            <div class="label">Sections Analyzed</div>
        </div>
    </div>
    """

    # Severity breakdown table
    severity_rows = ""
    for sev in ["CRITICAL", "HIGH", "MEDIUM", "LOW"]:
        count = by_severity.get(sev, 0)
        color = SEVERITY_COLORS.get(sev, "#94a3b8")
        severity_rows += f"""
        <tr>
            <td><span class="badge" style="background:{color}">{sev}</span></td>
            <td>{count}</td>
        </tr>"""

    # Type breakdown table
    type_rows = ""
    for t in ["CONFLICT", "REDUNDANCY", "AMBIGUITY", "INCONSISTENCY", "STREAMLINE"]:
        count = by_type.get(t, 0)
        color = TYPE_COLORS.get(t, "#94a3b8")
        type_rows += f"""
        <tr>
            <td><span class="badge" style="background:{color}">{t}</span></td>
            <td>{count}</td>
        </tr>"""

    tables = f"""
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 20px; margin-bottom: 20px;">
        <div>
            <h3>By Severity</h3>
            <table class="breakdown-table">
                <tr><th>Severity</th><th>Count</th></tr>
                {severity_rows}
            </table>
        </div>
        <div>
            <h3>By Type</h3>
            <table class="breakdown-table">
                <tr><th>Type</th><th>Count</th></tr>
                {type_rows}
            </table>
        </div>
    </div>
    """

    return cards + tables


def _build_finding_card(finding: dict) -> str:
    f_type = finding.get("type", "UNKNOWN")
    severity = finding.get("severity", "UNKNOWN")
    title = html.escape(str(finding.get("title", "Untitled")))
    description = html.escape(str(finding.get("description", "")))
    recommendation = finding.get("recommendation", "")
    confidence = finding.get("confidence", 0)
    affected = finding.get("affected_sections", [])

    sev_color = SEVERITY_COLORS.get(severity, "#94a3b8")
    type_color = TYPE_COLORS.get(f_type, "#94a3b8")

    # Confidence display
    conf_pct = f"{float(confidence) * 100:.0f}%" if confidence else "N/A"

    # Affected sections
    affected_html = ""
    if isinstance(affected, list):
        for s in affected:
            sec_num = html.escape(str(s.get("section_number", "")))
            sec_name = html.escape(str(s.get("section_name", "")))
            excerpt = html.escape(str(s.get("excerpt", "")))
            excerpt_html = f'<span class="excerpt">"{excerpt[:200]}"</span>' if excerpt else ""
            affected_html += f'<div class="affected-item"><strong>{sec_num}</strong> {sec_name} {excerpt_html}</div>'

    # Recommendation
    rec_html = ""
    if recommendation:
        rec_html = f"""
        <div class="recommendation-box">
            <h4>Recommendation</h4>
            <p>{html.escape(str(recommendation))}</p>
        </div>"""

    return f"""
    <div class="finding-card" style="border-left-color: {sev_color}">
        <div>
            <span class="badge" style="background:{sev_color}">{severity}</span>
            <span class="badge" style="background:{type_color}">{f_type}</span>
            <span class="confidence">Confidence: {conf_pct}</span>
        </div>
        <div class="finding-title">{title}</div>
        <div class="finding-description">{description}</div>
        <div class="affected-box">
            <h4>Affected Sections</h4>
            {affected_html}
        </div>
        {rec_html}
    </div>"""


def generate_html_report(summary: dict, findings: list) -> str:
    """Generate a self-contained HTML report of all findings."""
    now = datetime.now().strftime("%B %d, %Y at %I:%M %p")
    css = _build_report_css()
    summary_html = _build_summary_section(summary)

    # Group findings by severity
    severity_order = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
    grouped = {s: [] for s in severity_order}
    for f in findings:
        sev = f.get("severity", "LOW")
        if sev in grouped:
            grouped[sev].append(f)
        else:
            grouped["LOW"].append(f)

    # Build findings sections
    findings_html = ""
    for sev in severity_order:
        if grouped[sev]:
            color = SEVERITY_COLORS.get(sev, "#94a3b8")
            findings_html += f'<h3><span class="severity-header" style="background:{color}">{sev}</span> ({len(grouped[sev])} findings)</h3>'
            for f in grouped[sev]:
                findings_html += _build_finding_card(f)

    latest_run = summary.get("latest_run")
    run_info = ""
    if latest_run:
        started = html.escape(str(latest_run.get("started_at", "N/A")))
        completed = html.escape(str(latest_run.get("completed_at", "N/A")))
        run_info = f"<p>Audit Run: Started {started}, Completed {completed}</p>"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Portland City Code Audit Report - {html.escape(now)}</title>
    <style>{css}</style>
</head>
<body>
    <header>
        <h1>Portland City Code Audit Report</h1>
        <p>Generated: {html.escape(now)}</p>
        {run_info}
    </header>

    <h2>Summary</h2>
    {summary_html}

    <h2>Findings</h2>
    {findings_html if findings_html else '<p style="color: #64748b">No findings to display.</p>'}

    <footer>
        <p>Report generated by Portland City Code Audit Tool</p>
    </footer>
</body>
</html>"""


def generate_csv_report(findings: list) -> str:
    """Generate a CSV report of all findings."""
    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        "ID", "Type", "Severity", "Title", "Description",
        "Affected Sections", "Recommendation", "Confidence", "Created At",
    ])

    for f in findings:
        affected = f.get("affected_sections", [])
        if isinstance(affected, list):
            sections_str = "; ".join(
                f"{s.get('section_number', '')} ({s.get('section_name', '')})"
                for s in affected
            )
        else:
            sections_str = str(affected)

        writer.writerow([
            f.get("id", ""),
            f.get("type", ""),
            f.get("severity", ""),
            f.get("title", ""),
            f.get("description", ""),
            sections_str,
            f.get("recommendation", ""),
            f.get("confidence", ""),
            f.get("created_at", ""),
        ])

    return output.getvalue()
