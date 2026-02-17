"""Portland City Code scraper. Fetches code sections from portland.gov/code."""
import re
import time
import logging
from typing import Optional, List, Dict
from bs4 import BeautifulSoup, Tag
import requests

from backend import database

logger = logging.getLogger(__name__)

BASE_URL = "https://www.portland.gov"

# Boilerplate markers — if a section's content contains these, it's banner junk
BOILERPLATE_MARKERS = [
    "martin luther king",
    "offices will be closed",
    "sanctuary city",
    "portland.gov is transitioning",
    "skip to main content",
]

# Status dict for polling from the API
scrape_status = {
    "running": False,
    "current_title": "",
    "titles_completed": 0,
    "total_titles": 0,
    "sections_found": 0,
    "errors": [],
}


def _reset_status():
    scrape_status.update({
        "running": False,
        "current_title": "",
        "titles_completed": 0,
        "total_titles": 0,
        "sections_found": 0,
        "errors": [],
    })


def fetch_page(url: str) -> Optional[str]:
    try:
        resp = requests.get(url, timeout=30, headers={
            "User-Agent": "PortlandCodeAuditTool/1.0 (City of Portland internal tool)"
        })
        resp.raise_for_status()
        return resp.text
    except requests.RequestException as e:
        logger.error(f"Failed to fetch {url}: {e}")
        return None


def get_title_list() -> list[dict]:
    """Fetch the main /code/ page and extract all title links."""
    html = fetch_page(f"{BASE_URL}/code")
    if not html:
        return []

    soup = BeautifulSoup(html, "lxml")
    titles = []
    seen = set()

    # Look for links matching /code/{number}
    for link in soup.find_all("a", href=True):
        href = link["href"]
        match = re.match(r"^/code/(\d+[A-Za-z]?)$", href)
        if match and match.group(1) not in seen:
            title_num = match.group(1)
            seen.add(title_num)
            title_name = link.get_text(strip=True)
            titles.append({
                "number": title_num,
                "name": title_name,
                "url": f"{BASE_URL}{href}",
            })

    titles.sort(key=lambda t: (
        int(re.match(r"(\d+)", t["number"]).group(1)),
        t["number"]
    ))
    return titles


def _strip_boilerplate(soup: BeautifulSoup):
    """Remove alert banners, navigation, footers, and other non-content elements."""
    selectors = [
        ".alert", ".banner", ".menu", "nav", "footer", ".sidebar",
        ".field--name-field-display-groups",
        ".block-system-breadcrumb-block",
        "[role='navigation']", "[role='banner']",
        ".visually-hidden", ".contextual",
        ".node__submitted", ".node__links",
        ".block-local-tasks-block",
        "script", "style", "noscript",
    ]
    for selector in selectors:
        for el in soup.select(selector):
            el.decompose()


def _is_boilerplate(text: str) -> bool:
    lower = text.lower()
    return any(marker in lower for marker in BOILERPLATE_MARKERS)


def _extract_text_between(start_tag: Tag, stop_tag: Optional[Tag]) -> str:
    """Extract text from all sibling elements between start_tag and stop_tag."""
    parts = []
    current = start_tag.next_sibling
    while current and current != stop_tag:
        if isinstance(current, Tag):
            text = current.get_text(separator=" ", strip=True)
            if text:
                parts.append(text)
        current = current.next_sibling
    return "\n\n".join(parts)


def scrape_title(title_info: dict) -> list[dict]:
    """Scrape all sections from a single title using the /all consolidated page."""
    title_num = title_info["number"]
    title_name = title_info["name"]

    # Try the consolidated /all page first
    url = f"{BASE_URL}/code/{title_num}/all"
    html = fetch_page(url)

    if not html:
        # Fallback to the title index page
        url = title_info["url"]
        html = fetch_page(url)
        if not html:
            return []

    soup = BeautifulSoup(html, "lxml")
    main = soup.select_one("#main-content") or soup.select_one("main")
    if not main:
        logger.warning(f"No main content found for Title {title_num}")
        return []

    # Strip boilerplate BEFORE parsing
    _strip_boilerplate(main)

    sections = []
    current_chapter_num = ""
    current_chapter_name = ""

    # Section number pattern: 1.01.010 or 14B.30.010
    section_pattern = re.compile(r"^(\d+[A-Za-z]?\.\d+\.\d+)\s+(.+)")
    chapter_pattern = re.compile(r"^Chapter\s+(\d+[A-Za-z]?\.\d+)\s+(.+)", re.IGNORECASE)

    # Build chapter map from h2 tags
    for h2 in main.find_all("h2"):
        ch_match = chapter_pattern.match(h2.get_text(strip=True))
        if ch_match:
            # Store chapter info on the tag for later lookup
            h2["data-chapter-num"] = ch_match.group(1)
            h2["data-chapter-name"] = ch_match.group(2)

    # Sections are in h3 tags (or sometimes h2 on some titles)
    # Try h3 first; if none found, fall back to h2
    section_tags = main.find_all("h3")
    if not section_tags:
        section_tags = main.find_all("h2")

    for i, tag in enumerate(section_tags):
        tag_text = tag.get_text(strip=True)

        # Check if this is a section heading
        sec_match = section_pattern.match(tag_text)
        if not sec_match:
            continue

        section_number = sec_match.group(1)
        section_name = sec_match.group(2).strip().rstrip(".")

        # Find the chapter this section belongs to by looking at preceding h2 tags
        prev_h2 = tag.find_previous("h2")
        if prev_h2:
            ch_num = prev_h2.get("data-chapter-num", "")
            ch_name = prev_h2.get("data-chapter-name", "")
            if ch_num:
                current_chapter_num = ch_num
                current_chapter_name = ch_name

        # Extract content up to the next section tag
        next_tag = section_tags[i + 1] if i + 1 < len(section_tags) else None
        content = _extract_text_between(tag, next_tag)

        # Quality checks
        if len(content) < 50:
            continue
        if _is_boilerplate(content):
            logger.warning(f"Skipping boilerplate section {section_number}")
            continue

        # Infer chapter from section number if not set
        if not current_chapter_num:
            parts = section_number.split(".")
            if len(parts) >= 2:
                current_chapter_num = f"{parts[0]}.{parts[1]}"

        section_parts = section_number.split(".")
        if len(section_parts) == 3:
            section_url = f"{BASE_URL}/code/{title_num}/{section_parts[1]}/{section_parts[2]}"
        else:
            section_url = url

        sections.append({
            "title_number": title_num,
            "title_name": title_name,
            "chapter_number": current_chapter_num,
            "chapter_name": current_chapter_name,
            "section_number": section_number,
            "section_name": section_name,
            "content": content,
            "url": section_url,
            "word_count": len(content.split()),
        })

    return sections


def scrape_all():
    """Scrape all Portland city code titles and store in the database."""
    _reset_status()
    scrape_status["running"] = True

    try:
        logger.info("Fetching title list from portland.gov/code...")
        titles = get_title_list()
        if not titles:
            scrape_status["errors"].append("Failed to fetch title list")
            return

        # Skip Title 33 (PDF-only)
        titles = [t for t in titles if t["number"] != "33"]
        scrape_status["total_titles"] = len(titles)

        logger.info(f"Found {len(titles)} titles to scrape (excluding Title 33 - PDF only)")

        database.init_db()

        for title_info in titles:
            title_num = title_info["number"]
            title_name = title_info["name"]
            scrape_status["current_title"] = f"Title {title_num}: {title_name}"
            logger.info(f"Scraping {scrape_status['current_title']}...")

            try:
                sections = scrape_title(title_info)
                for section in sections:
                    database.upsert_section(section)
                    scrape_status["sections_found"] += 1

                logger.info(f"  -> {len(sections)} sections extracted")
            except Exception as e:
                error_msg = f"Error scraping Title {title_num}: {e}"
                logger.error(error_msg)
                scrape_status["errors"].append(error_msg)

            scrape_status["titles_completed"] += 1
            time.sleep(1)  # Rate limiting

        logger.info(f"Scraping complete. Total sections: {scrape_status['sections_found']}")

    except Exception as e:
        error_msg = f"Fatal scraping error: {e}"
        logger.error(error_msg)
        scrape_status["errors"].append(error_msg)
    finally:
        scrape_status["running"] = False
        scrape_status["current_title"] = ""
