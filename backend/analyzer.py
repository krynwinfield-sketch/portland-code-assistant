"""Claude-powered analysis engine for Portland Code audit."""
import json
import logging
import re
import time
import os
from collections import defaultdict
from typing import Optional, List, Dict

from pathlib import Path

import anthropic
from dotenv import load_dotenv

from backend import database

load_dotenv(dotenv_path=str(Path(__file__).parent.parent / ".env"), override=True)
logger = logging.getLogger(__name__)

# Topic clusters for grouping related sections
TOPIC_CLUSTERS = {
    "permits_and_licensing": {
        "label": "Permits & Licensing",
        "keywords": ["permit", "license", "application", "approval", "issuance"],
    },
    "enforcement_and_penalties": {
        "label": "Enforcement & Penalties",
        "keywords": ["penalty", "violation", "enforcement", "fine", "abatement", "infraction"],
    },
    "definitions": {
        "label": "Definitions",
        "keywords": ["definition", "means", "defined as", "shall mean"],
    },
    "land_use_and_zoning": {
        "label": "Land Use & Zoning",
        "keywords": ["zone", "zoning", "land use", "setback", "lot", "density", "overlay"],
    },
    "building_and_construction": {
        "label": "Building & Construction",
        "keywords": ["building", "construction", "structure", "alteration", "demolition", "renovation"],
    },
    "trees_and_vegetation": {
        "label": "Trees & Vegetation",
        "keywords": ["tree", "vegetation", "planting", "canopy", "arborist", "removal"],
    },
    "water_and_stormwater": {
        "label": "Water & Stormwater",
        "keywords": ["water", "stormwater", "drainage", "sewer", "impervious", "runoff"],
    },
    "streets_and_transportation": {
        "label": "Streets & Transportation",
        "keywords": ["street", "sidewalk", "roadway", "traffic", "right-of-way", "transportation"],
    },
    "signs": {
        "label": "Signs & Signage",
        "keywords": ["sign", "signage", "display", "advertising", "billboard"],
    },
    "fire_and_safety": {
        "label": "Fire & Safety",
        "keywords": ["fire", "safety", "hazard", "emergency", "inspection", "alarm"],
    },
    "fees_and_charges": {
        "label": "Fees & Charges",
        "keywords": ["fee", "charge", "cost", "payment", "assessment", "surcharge"],
    },
    "administrative_procedures": {
        "label": "Administrative Procedures",
        "keywords": ["hearing", "appeal", "review", "notice", "decision", "variance", "exemption"],
    },
    "environmental": {
        "label": "Environmental",
        "keywords": ["erosion", "sediment", "environmental", "habitat", "conservation", "wetland"],
    },
    "housing_and_maintenance": {
        "label": "Housing & Maintenance",
        "keywords": ["housing", "maintenance", "habitable", "repair", "dwelling", "occupancy"],
    },
    "noise": {
        "label": "Noise",
        "keywords": ["noise", "sound", "decibel", "quiet", "amplified"],
    },
}

ANALYSIS_SYSTEM_PROMPT = """You are a legal code analyst specializing in municipal law.
You are reviewing sections of the Portland, Oregon City Code to identify issues.

For each issue found, provide a JSON object with these exact fields:
- type: One of CONFLICT, REDUNDANCY, AMBIGUITY, INCONSISTENCY, STREAMLINE
- severity: One of CRITICAL, HIGH, MEDIUM, LOW
- title: Brief title of the issue (under 100 chars)
- description: Detailed explanation of the issue
- affected_sections: Array of objects, each with {section_number, section_name, excerpt}
- recommendation: Specific suggestion for how to resolve
- confidence: 0.0-1.0 how confident you are this is a real issue

Definitions:
- CONFLICT: Two sections directly contradict each other
- REDUNDANCY: Same requirement stated in multiple places (risk of divergence during updates)
- AMBIGUITY: Language that could be interpreted multiple ways, creating enforcement uncertainty
- INCONSISTENCY: Similar concepts handled differently without clear reason
- STREAMLINE: Sections that could be consolidated or simplified without changing meaning

Be thorough but precise. Only flag genuine issues, not stylistic preferences.
Focus especially on cross-title conflicts where different titles regulate the same activity differently.
Return ONLY a JSON array of findings. If no issues found, return [].
Do NOT wrap the JSON in markdown code fences."""

# Status dict for polling
analysis_status = {
    "running": False,
    "current_cluster": "",
    "clusters_completed": 0,
    "total_clusters": 0,
    "findings_so_far": 0,
    "audit_run_id": None,
    "errors": [],
}


def _reset_status():
    analysis_status.update({
        "running": False,
        "current_cluster": "",
        "clusters_completed": 0,
        "total_clusters": 0,
        "findings_so_far": 0,
        "audit_run_id": None,
        "errors": [],
    })


def cluster_sections(sections: list[dict]) -> dict[str, list[dict]]:
    """Group sections into topic clusters based on keyword matching."""
    clusters = defaultdict(list)
    unclustered = []

    for section in sections:
        searchable = (
            section.get("section_name", "").lower() + " " +
            section.get("content", "").lower()[:2000]  # First 2000 chars for speed
        )
        matched = False
        for cluster_id, cluster_info in TOPIC_CLUSTERS.items():
            score = sum(1 for kw in cluster_info["keywords"] if kw in searchable)
            if score >= 2:  # At least 2 keyword matches
                clusters[cluster_id].append(section)
                matched = True
        if not matched:
            unclustered.append(section)

    # Also create cross-title clusters for sections that reference other titles
    cross_ref_pattern = re.compile(r"Title\s+(\d+[A-Za-z]?)", re.IGNORECASE)
    cross_refs = defaultdict(list)
    for section in sections:
        content = section.get("content", "")
        refs = cross_ref_pattern.findall(content)
        for ref_title in refs:
            if ref_title != section.get("title_number"):
                key = f"cross_ref_{min(section['title_number'], ref_title)}_{max(section['title_number'], ref_title)}"
                cross_refs[key].append(section)

    # Only keep cross-ref clusters with sections from multiple titles
    for key, secs in cross_refs.items():
        title_nums = set(s["title_number"] for s in secs)
        if len(title_nums) >= 2:
            clusters[key] = secs

    # Add unclustered sections as a misc group if large enough
    if len(unclustered) >= 3:
        clusters["miscellaneous"] = unclustered

    return dict(clusters)


def _format_sections_for_prompt(sections: list[dict], max_chars: int = 400000) -> str:
    """Format sections into text for the Claude prompt, respecting size limits."""
    parts = []
    total_chars = 0

    for s in sections:
        header = f"--- Section {s['section_number']}: {s['section_name']} (Title {s['title_number']}) ---"
        content = s.get("content", "")
        entry = f"{header}\n{content}\n"

        if total_chars + len(entry) > max_chars:
            break
        parts.append(entry)
        total_chars += len(entry)

    return "\n".join(parts)


def _parse_claude_response(text: str) -> list[dict]:
    """Parse Claude's JSON response, handling markdown fences and partial output."""
    # Strip markdown code fences if present
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    try:
        findings = json.loads(text)
        if isinstance(findings, list):
            return findings
    except json.JSONDecodeError:
        pass

    # Try to extract JSON array from the response
    match = re.search(r"\[.*\]", text, re.DOTALL)
    if match:
        try:
            findings = json.loads(match.group(0))
            if isinstance(findings, list):
                return findings
        except json.JSONDecodeError:
            pass

    logger.warning("Could not parse Claude response as JSON")
    return []


def _validate_finding(finding: dict) -> Optional[dict]:
    """Validate and normalize a finding from Claude's response."""
    valid_types = {"CONFLICT", "REDUNDANCY", "AMBIGUITY", "INCONSISTENCY", "STREAMLINE"}
    valid_severities = {"CRITICAL", "HIGH", "MEDIUM", "LOW"}

    f_type = finding.get("type", "").upper()
    f_severity = finding.get("severity", "").upper()

    if f_type not in valid_types or f_severity not in valid_severities:
        return None

    affected = finding.get("affected_sections", [])
    if not isinstance(affected, list) or len(affected) < 1:
        return None

    # Normalize affected sections
    normalized_sections = []
    for s in affected:
        if isinstance(s, dict) and "section_number" in s:
            normalized_sections.append({
                "section_number": str(s["section_number"]),
                "section_name": str(s.get("section_name", "")),
                "excerpt": str(s.get("excerpt", ""))[:500],
            })

    if not normalized_sections:
        return None

    confidence = finding.get("confidence", 0.5)
    try:
        confidence = float(confidence)
        confidence = max(0.0, min(1.0, confidence))
    except (ValueError, TypeError):
        confidence = 0.5

    return {
        "type": f_type,
        "severity": f_severity,
        "title": str(finding.get("title", "Untitled finding"))[:200],
        "description": str(finding.get("description", "")),
        "affected_sections": normalized_sections,
        "recommendation": str(finding.get("recommendation", "")),
        "confidence": confidence,
    }


def analyze_cluster(
    cluster_id: str,
    sections: List[dict],
    client: anthropic.Anthropic,
    audit_run_id: int,
    max_retries: int = 3,
) -> int:
    """Analyze a single cluster of sections with Claude. Returns number of findings."""
    cluster_label = TOPIC_CLUSTERS.get(cluster_id, {}).get("label", cluster_id.replace("_", " ").title())

    sections_text = _format_sections_for_prompt(sections)
    if not sections_text.strip():
        return 0

    title_nums = sorted(set(s["title_number"] for s in sections))
    prompt = (
        f"Analyze the following Portland City Code sections for conflicts, "
        f"contradictions, redundancies, ambiguities, and inconsistencies.\n\n"
        f"These sections are grouped because they all relate to: {cluster_label}\n"
        f"Titles represented: {', '.join(title_nums)}\n"
        f"Total sections: {len(sections)}\n\n"
        f"{sections_text}\n\n"
        f"Respond with ONLY a JSON array of findings."
    )

    for attempt in range(max_retries):
        try:
            response = client.messages.create(
                model="claude-sonnet-4-20250514",
                max_tokens=8192,
                system=ANALYSIS_SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
            )

            response_text = response.content[0].text
            raw_findings = _parse_claude_response(response_text)

            count = 0
            for raw in raw_findings:
                validated = _validate_finding(raw)
                if validated:
                    validated["audit_run_id"] = audit_run_id
                    database.insert_finding(validated)
                    count += 1

            return count

        except anthropic.RateLimitError as e:
            wait_time = 60 * (attempt + 1)  # 60s, 120s, 180s
            logger.warning(f"Rate limited on cluster {cluster_id}, waiting {wait_time}s (attempt {attempt + 1}/{max_retries})")
            time.sleep(wait_time)
            if attempt == max_retries - 1:
                raise
        except anthropic.APIError as e:
            logger.error(f"Claude API error for cluster {cluster_id}: {e}")
            raise
        except Exception as e:
            logger.error(f"Error analyzing cluster {cluster_id}: {e}")
            raise
    return 0


def run_analysis():
    """Run full audit analysis on all scraped sections."""
    _reset_status()
    analysis_status["running"] = True

    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        analysis_status["errors"].append("ANTHROPIC_API_KEY not set in .env")
        analysis_status["running"] = False
        return

    client = anthropic.Anthropic(api_key=api_key)

    try:
        database.init_db()
        sections = database.get_all_sections()

        if not sections:
            analysis_status["errors"].append("No code sections found. Run scraper first.")
            analysis_status["running"] = False
            return

        audit_run_id = database.create_audit_run()
        analysis_status["audit_run_id"] = audit_run_id

        logger.info(f"Starting analysis of {len(sections)} sections (audit run {audit_run_id})")

        # Phase 1: Cluster sections
        clusters = cluster_sections(sections)
        # Filter out clusters with fewer than 2 sections (nothing to compare)
        clusters = {k: v for k, v in clusters.items() if len(v) >= 2}

        analysis_status["total_clusters"] = len(clusters)
        logger.info(f"Created {len(clusters)} topic clusters")

        total_findings = 0

        # Phase 2: Analyze each cluster
        for cluster_id, cluster_sections_list in clusters.items():
            cluster_label = TOPIC_CLUSTERS.get(cluster_id, {}).get("label", cluster_id.replace("_", " ").title())
            analysis_status["current_cluster"] = cluster_label

            logger.info(f"Analyzing cluster: {cluster_label} ({len(cluster_sections_list)} sections)")

            try:
                count = analyze_cluster(cluster_id, cluster_sections_list, client, audit_run_id)
                total_findings += count
                analysis_status["findings_so_far"] = total_findings
                logger.info(f"  -> {count} findings")
            except Exception as e:
                error_msg = f"Error in cluster {cluster_label}: {e}"
                logger.error(error_msg)
                analysis_status["errors"].append(error_msg)

            analysis_status["clusters_completed"] += 1
            time.sleep(10)  # Rate limiting between API calls

        # Finalize
        summary = database.get_findings_summary()
        database.update_audit_run(
            audit_run_id,
            status="completed",
            completed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            total_sections_analyzed=len(sections),
            total_clusters_analyzed=len(clusters),
            total_findings=total_findings,
            summary=json.dumps(summary),
        )

        logger.info(f"Analysis complete. {total_findings} findings across {len(clusters)} clusters.")

    except Exception as e:
        error_msg = f"Fatal analysis error: {e}"
        logger.error(error_msg)
        analysis_status["errors"].append(error_msg)
        if analysis_status.get("audit_run_id"):
            database.update_audit_run(
                analysis_status["audit_run_id"],
                status="failed",
                error_message=str(e),
            )
    finally:
        analysis_status["running"] = False
        analysis_status["current_cluster"] = ""
