"""Local résumé extraction and reviewable experience import."""
from io import BytesIO
from pathlib import PurePath
import re
from zipfile import BadZipFile, ZipFile
from xml.etree import ElementTree

from pydantic import BaseModel, Field
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from .store import digest

MAX_PDF_BYTES = 5 * 1024 * 1024
MAX_RESUME_TEXT = 40_000
MAX_CANDIDATES = 40

BULLET = re.compile(r"^(?:[•●▪◦∙·*–—-]|\d+[.)])\s*(?=\S)")
ACTION = re.compile(
    r"^(?:built|led|architected|designed|implemented|developed|shipped|owned|delivered|"
    r"managed|established|created|deployed|migrated|optimized|improved|partnered|"
    r"maintained|operated|mentored|worked|launched|translated|reduced|introduced)\b",
    re.I,
)
SECTION = re.compile(
    r"^(?:professional experience|work experience|experience|employment|career history|work history|"
    r"technical skills|skills|education|publications|certifications|languages|"
    r"summary|profile|projects|selected projects)\s*:?$", re.I,
)
WORK_SECTIONS = {"professional experience", "work experience", "experience", "employment", "career history", "work history",
                 "projects", "selected projects"}


class ResumeCandidate(BaseModel):
    source: str = Field(min_length=15, max_length=2000)
    text: str = Field(min_length=5, max_length=2000)


class ResumeImport(BaseModel):
    filename: str = Field(default="Pasted résumé", max_length=256)
    candidates: list[ResumeCandidate] = Field(max_length=MAX_CANDIDATES)
    skills: list[str] | None = Field(default=None, max_length=80)


def safe_name(value: str) -> str:
    name = PurePath(value.replace("\\", "/")).name.replace("\x00", "").strip()
    return name[:128] or "Résumé"


def pdf_text(content: bytes) -> str:
    if not content.startswith(b"%PDF-"):
        raise ValueError("Choose a PDF file or paste the résumé text.")
    if len(content) > MAX_PDF_BYTES:
        raise ValueError("The PDF exceeds 5 MB.")
    try:
        reader = PdfReader(BytesIO(content))
        if reader.is_encrypted or len(reader.pages) > 12:
            raise ValueError("Use an unlocked PDF of up to 12 pages.")
        pages = []
        for page in reader.pages:
            streams = page.get_contents()
            if streams is not None and len(streams.get_data()) > 3_000_000:
                raise ValueError("This PDF page is too complex. Paste the text instead.")
            pages.append(page.extract_text())
    except (PdfReadError, OSError, RecursionError, KeyError, TypeError) as exc:
        raise ValueError("Could not read this PDF. Paste the résumé text instead.") from exc
    text = "\n".join(pages)
    if not text.strip():
        raise ValueError("This PDF has no selectable text. Paste the résumé text instead.")
    return text


# A bounded vocabulary produces suggestions; people can add other skills manually.
SKILLS = ["Python", "SQL", "JavaScript", "TypeScript", "Java", "Go", "Rust", "R", "Bash",
          "React", "Next.js", "Node.js", "FastAPI", "Django", "Flask", "AWS", "Azure", "Google Cloud",
          "Docker", "Kubernetes", "Terraform", "Snowflake", "PostgreSQL", "BigQuery", "dbt", "Spark",
          "Airflow", "Databricks", "Data engineering", "Data architecture", "Data modeling", "Data governance",
          "Data analytics", "Analytics engineering", "Business intelligence", "ETL", "ELT", "Machine learning",
          "Deep learning", "Natural language processing", "Computer vision", "Generative AI", "Large language models",
          "LLM", "RAG", "Retrieval augmented generation", "Agentic workflows", "AI agents", "Agent orchestration",
          "MCP", "Context engineering", "Knowledge graphs", "Vector databases", "Prompt engineering", "Evaluation",
          "Product management", "Project management", "Leadership", "Stakeholder management", "Communication",
          "Data visualization", "Tableau", "Power BI", "PostHog", "Git"]


def extract_skills(text: str) -> list[str]:
    text = re.sub(r"[\u2010-\u2015]", "-", text)
    return [skill for skill in SKILLS if re.search(
        r"(?<![a-z0-9])" + re.escape(skill).replace(r"\ ", r"[\s-]+") + r"(?![a-z0-9])", text, re.I)]


def docx_text(content: bytes) -> str:
    try:
        with ZipFile(BytesIO(content)) as archive:
            info = archive.getinfo("word/document.xml")
            if info.file_size > 5 * 1024 * 1024:
                raise ValueError("This document is too large.")
            root = ElementTree.fromstring(archive.read(info))
            paragraphs = root.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p")
            text = "\n".join("".join(node.text or "" for node in paragraph.iter(
                "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")) for paragraph in paragraphs)
    except (BadZipFile, KeyError, ElementTree.ParseError, OSError) as exc:
        raise ValueError("Could not read this DOCX file.") from exc
    if not text.strip():
        raise ValueError("This document has no readable text.")
    return text


def statements(text: str) -> list[str]:
    """Extract literal work bullets and unwrap lines. Skills lists alone are not experience."""
    if len(text) > MAX_RESUME_TEXT:
        raise ValueError("Use up to 40,000 characters of résumé text.")
    entries, pending = [], []
    in_work = True

    def finish():
        if pending:
            source = " ".join(pending)
            if (24 <= len(source) <= 2000 and len(source.split()) >= 5
                    and not re.search(r"\S+@\S+|https?://|\b(?:phone|e-mail|email):", source, re.I)):
                entries.append(source)
            pending.clear()

    for line in text.splitlines():
        line = " ".join(line.split())
        if not line:
            finish()
            continue
        if SECTION.fullmatch(line):
            finish()
            in_work = line.rstrip(":").casefold() in WORK_SECTIONS
            continue
        marker = BULLET.match(line)
        body = line[marker.end():].strip() if marker else line
        if marker or (ACTION.match(body) and (not pending or body[0].isupper())):
            finish()
            if in_work and (ACTION.match(body) or (marker and len(body.split()) >= 6)):
                pending.append(body)
        elif pending:
            if re.search(r"\b(?:19|20)\d{2}\b", line) and len(line.split()) < 12:
                finish()
            elif line[0].islower() or pending[-1][-1:] not in ".!?":
                pending.append(line)
            else:
                finish()
    finish()
    return list(dict.fromkeys(entries))[:MAX_CANDIDATES]


def fact_id(source: str) -> str:
    return "resume-" + digest(" ".join(source.split()).casefold())[:24]


def existing_fact(facts, source):
    target = source.casefold()
    return next((fact for fact in facts if fact["id"] == fact_id(source)
                 or fact["text"].casefold() == target
                 or (fact["id"].startswith("cv-") and fact["text"].partition(": ")[2].casefold() == target)), None)


def retired_facts(profile, retained):
    facts = {fact["id"]: fact for fact in profile["facts"]}
    return [
        {"text": facts[entry["id"]]["text"], "preserved": facts[entry["id"]]["text"] != entry["source"]}
        for entry in profile.get("resume_evidence", []) if entry["owned"] and entry["id"] in facts
        and fact_id(entry["source"]) not in retained
    ]


def preview(profile: dict, text: str, filename: str) -> dict:
    candidates = []
    owned = {entry["id"]: entry["source"] for entry in profile.get("resume_evidence", []) if entry["owned"]}
    for source in statements(text):
        current = existing_fact(profile["facts"], source)
        candidates.append({"id": fact_id(source), "source": source, "text": current["text"] if current else source,
                           "existing": bool(current),
                           "retire_on_deselect": current["text"] if current and current["id"] in owned and current["text"] == owned[current["id"]] else None})
    skills = extract_skills(text)
    if not text.strip():
        raise ValueError("This résumé has no readable text.")
    return {"filename": safe_name(filename), "candidates": candidates, "skills": skills,
            "retired": retired_facts(profile, {candidate["id"] for candidate in candidates})}


def merge(profile: dict, requested: ResumeImport, imported_at: str) -> dict:
    old_sources = {row["id"]: row["source"] for row in profile.get("resume_evidence", []) if row["owned"]}
    selected = {fact_id(row.source): row for row in requested.candidates}
    if len(selected) != len(requested.candidates) or (not selected and requested.skills is None):
        raise ValueError("Select at least one unique experience statement.")
    facts = {}
    for existing in profile["facts"]:
        old = old_sources.get(existing["id"])
        if old is None or (existing["id"] not in selected and existing["text"] != old):
            facts[existing["id"]] = existing
    evidence = []
    for key, row in selected.items():
        source, text = row.source.strip(), row.text.strip()
        if len(source) < 15 or len(text) < 5:
            raise ValueError("An experience statement is blank or too short.")
        matched = existing_fact(list(facts.values()), source)
        if matched and text in (source, matched["text"]):
            evidence.append({"id": matched["id"], "source": source, "owned": False})
        else:
            facts[key] = {"id": key, "text": text}
            evidence.append({"id": key, "source": source, "owned": True})
    if requested.skills is not None:
        for key in list(facts):
            if key.startswith("skill-resume-"):
                del facts[key]
        seen = {fact["text"].casefold() for fact in facts.values()}
        for skill in requested.skills:
            skill = " ".join(skill.split())
            if not skill or len(skill) > 100:
                raise ValueError("Skills must be between 1 and 100 characters.")
            text = "Skill: " + skill
            if text.casefold() not in seen:
                facts["skill-resume-" + digest(skill.casefold())[:24]] = {"id": "skill-resume-" + digest(skill.casefold())[:24], "text": text}
                seen.add(text.casefold())
    if len(facts) > 80:
        raise ValueError("Keep at most 80 experience statements.")
    return {**profile, "facts": list(facts.values()), "resume_evidence": evidence,
            "resume": {"filename": safe_name(requested.filename), "imported_at": imported_at, "count": len(evidence)}}
