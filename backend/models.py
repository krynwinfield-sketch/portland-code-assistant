"""Pydantic models for the Portland Code Audit Tool API."""
from enum import Enum
from datetime import datetime
from typing import Optional, List, Dict
from pydantic import BaseModel, Field


class FindingType(str, Enum):
    CONFLICT = "CONFLICT"
    REDUNDANCY = "REDUNDANCY"
    AMBIGUITY = "AMBIGUITY"
    INCONSISTENCY = "INCONSISTENCY"
    STREAMLINE = "STREAMLINE"


class Severity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class AffectedSection(BaseModel):
    section_number: str
    section_name: str
    excerpt: str


class Finding(BaseModel):
    id: int
    audit_run_id: int
    type: FindingType
    severity: Severity
    title: str
    description: str
    affected_sections: List[AffectedSection]
    recommendation: Optional[str] = None
    confidence: float = Field(ge=0, le=1)
    created_at: datetime


class AuditRun(BaseModel):
    id: int
    started_at: datetime
    completed_at: Optional[datetime] = None
    status: str
    total_sections_analyzed: int = 0
    total_clusters_analyzed: int = 0
    total_findings: int = 0
    summary: Optional[dict] = None
    error_message: Optional[str] = None


class AuditSummary(BaseModel):
    total_findings: int
    by_type: Dict[str, int]
    by_severity: Dict[str, int]
    by_title: Dict[str, int]
    total_sections: int
    latest_run: Optional[dict] = None


class ScrapeStatus(BaseModel):
    running: bool
    current_title: str = ""
    titles_completed: int = 0
    total_titles: int = 0
    sections_found: int = 0
    errors: List[str] = []


class AnalysisStatus(BaseModel):
    running: bool
    current_cluster: str = ""
    clusters_completed: int = 0
    total_clusters: int = 0
    findings_so_far: int = 0
    audit_run_id: Optional[int] = None
    errors: List[str] = []
