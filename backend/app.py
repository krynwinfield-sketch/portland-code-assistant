"""FastAPI application for the Portland Code Audit Tool."""
import logging
import threading
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, BackgroundTasks, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from backend import database
from backend.scraper import scrape_all, scrape_status
from backend.analyzer import run_analysis, analysis_status
from backend.reports import generate_html_report, generate_csv_report

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

app = FastAPI(title="Portland City Code Audit Tool", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"

# Initialize database on startup
@app.on_event("startup")
def startup():
    database.init_db()


# --- Frontend ---

@app.get("/")
def serve_frontend():
    return FileResponse(FRONTEND_DIR / "index.html")


# --- Health ---

@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "total_sections": database.get_total_section_count(),
        "latest_run": database.get_latest_audit_run(),
    }


# --- Scraping ---

_scrape_lock = threading.Lock()

@app.post("/api/scrape")
def trigger_scrape(background_tasks: BackgroundTasks):
    if scrape_status["running"]:
        raise HTTPException(status_code=409, detail="Scrape already in progress")

    if not _scrape_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Scrape already in progress")

    def _run():
        try:
            scrape_all()
        finally:
            _scrape_lock.release()

    background_tasks.add_task(_run)
    return {"message": "Scraping started", "status": "running"}


@app.get("/api/scrape/status")
def get_scrape_status():
    return scrape_status


# --- Sections ---

@app.get("/api/sections/stats")
def section_stats():
    return database.get_section_stats()


@app.get("/api/titles")
def list_titles():
    stats = database.get_section_stats()
    return [
        {
            "number": s["title_number"],
            "name": s["title_name"],
            "section_count": s["section_count"],
            "total_words": s["total_words"],
        }
        for s in stats
    ]


# --- Analysis ---

_analysis_lock = threading.Lock()

@app.post("/api/analyze")
def trigger_analysis(background_tasks: BackgroundTasks):
    if analysis_status["running"]:
        raise HTTPException(status_code=409, detail="Analysis already in progress")

    if database.get_total_section_count() == 0:
        raise HTTPException(status_code=400, detail="No code sections found. Run scraper first.")

    if not _analysis_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="Analysis already in progress")

    def _run():
        try:
            run_analysis()
        finally:
            _analysis_lock.release()

    background_tasks.add_task(_run)
    return {"message": "Analysis started", "status": "running"}


@app.get("/api/analyze/status")
def get_analysis_status():
    return analysis_status


# --- Findings ---

@app.get("/api/findings")
def list_findings(
    type: Optional[str] = Query(None),
    severity: Optional[str] = Query(None),
    title_number: Optional[str] = Query(None),
    search: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return database.get_findings(
        finding_type=type,
        severity=severity,
        title_number=title_number,
        search=search,
        limit=limit,
        offset=offset,
    )


@app.get("/api/findings/summary")
def findings_summary():
    return database.get_findings_summary()


@app.get("/api/findings/{finding_id}")
def get_finding(finding_id: int):
    finding = database.get_finding_by_id(finding_id)
    if not finding:
        raise HTTPException(status_code=404, detail="Finding not found")
    return finding


# --- Reports ---

@app.get("/api/reports/html")
def download_html_report():
    summary = database.get_findings_summary()
    findings = database.get_findings(limit=None)

    if not findings:
        raise HTTPException(status_code=404, detail="No findings available. Run analysis first.")

    html_content = generate_html_report(summary, findings)

    return Response(
        content=html_content,
        media_type="text/html",
        headers={
            "Content-Disposition": "attachment; filename=portland-code-audit-report.html"
        },
    )


@app.get("/api/reports/csv")
def download_csv_report():
    findings = database.get_findings(limit=None)

    if not findings:
        raise HTTPException(status_code=404, detail="No findings available. Run analysis first.")

    csv_content = generate_csv_report(findings)

    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=portland-code-audit-findings.csv"
        },
    )


# --- Audit Runs ---

@app.get("/api/audit-runs")
def list_audit_runs():
    return database.get_audit_runs()
