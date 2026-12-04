"""Document upload + text extract for any profession (PDF/DOCX/TXT/images/JSON)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from agent.profile.loader import get_active_profile, import_profile_json, save_profile
from agent.profile.workspace import get_active_slug, uploads_dir, workspace_dir

ALLOWED_EXT = {
    ".pdf",
    ".docx",
    ".doc",
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".tex",
}

# Same folders as repo `documents/` — per-workspace copies under data/workspaces/<slug>/documents/
DOC_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("cv", "CV / Resume", "Master CV (PDF, DOCX, TXT, TEX)"),
    ("linkedin", "LinkedIn", "LinkedIn export / profile PDF or CSV"),
    ("diplomas", "Diplomas", "Degrees, certificates, transcripts"),
    ("references", "References", "Reference letters"),
    ("projects", "Projects", "Portfolio / case studies"),
    ("postings", "Postings", "Saved job posting text"),
    ("applications", "Applications", "Past applications / cover letters"),
)

DOC_CATEGORY_IDS = {c[0] for c in DOC_CATEGORIES}

# Categories that prefill looking-for / skills when parsed
_PARSE_CATEGORIES = {"cv", "linkedin", "projects"}

# Broad skill/keyword tokens — profession-agnostic signal words + common tech/trade terms
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.#/-]{1,40}")
_TITLE_HINTS = re.compile(
    r"(?i)\b("
    r"(?:senior|junior|lead|staff|principal|head of|chief|assistant)?\s*"
    r"(?:software|frontend|backend|full[-\s]?stack|data|devops|cloud|mobile|"
    r"accountant|accounting|cpa|bookkeeper|auditor|nurse|nursing|rn|"
    r"teacher|designer|marketer|marketing|sales|product|project|hr|"
    r"recruiter|engineer|developer|analyst|consultant|manager|director|"
    r"architect|technician|coordinator|specialist|officer|"
    r"civil\s+engineer|structural\s+engineer|mechanical\s+engineer|"
    r"electrical\s+engineer|site\s+engineer|quantity\s+surveyor|"
    r"research\s+assistant|research\s+associate|policy\s+analyst|"
    r"program\s+assistant|project\s+assistant|communications\s+assistant|"
    r"international\s+relations|international\s+development|"
    r"human\s+rights|social\s+impact|humanitarian|"
    r"advocacy|editorial\s+assistant|community\s+development)"
    r"(?:\s+engineer|\s+developer|\s+manager|\s+analyst|\s+officer|\s+assistant)?"
    r")\b"
)


def extract_text_from_file(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in {".txt", ".md", ".csv", ".tex", ".json"}:
        return path.read_text(encoding="utf-8", errors="replace")
    if ext == ".pdf":
        return _extract_pdf(path)
    if ext in {".docx", ".doc"}:
        return _extract_docx(path)
    if ext in {".png", ".jpg", ".jpeg", ".webp"}:
        # Store only; optional caption left to user (no OCR dependency required)
        return ""
    return ""


def _extract_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        parts: list[str] = []
        for page in reader.pages[:40]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001
                continue
        return "\n".join(parts)
    except Exception:  # noqa: BLE001
        return ""


def _extract_docx(path: Path) -> str:
    try:
        import docx  # python-docx

        document = docx.Document(str(path))
        return "\n".join(p.text for p in document.paragraphs if p.text)
    except Exception:  # noqa: BLE001
        return ""


_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24})(?![A-Za-z0-9._%+-])"
)
_PHONE_RE = re.compile(
    r"(?<!\d)(\+?\d[\d\s().-]{7,18}\d)(?!\d)"
)
_LINKEDIN_RE = re.compile(
    r"(?:https?://)?(?:[a-z]{2,3}\.|www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", re.I
)
_GITHUB_RE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9\-]+/?", re.I
)
_URL_RE = re.compile(
    r"https?://(?!(?:www\.)?(?:linkedin|github|facebook|twitter|instagram)\.com)"
    r"[A-Za-z0-9./?#\-_%]+",
    re.I,
)
_NAME_LINE_RE = re.compile(
    r"^([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})\s*$"
)


def _extract_identity(text: str) -> dict[str, str]:
    """Pull name/email/phone/links/location/headline from CV header area."""
    head = text[:2500]
    lines = [ln.strip() for ln in head.splitlines() if ln.strip()]

    email = ""
    for m in _EMAIL_RE.finditer(head):
        email = m.group(1).strip()
        break

    phone = ""
    for m in _PHONE_RE.finditer(head):
        cand = re.sub(r"\s+", " ", m.group(1)).strip()
        digits = re.sub(r"\D", "", cand)
        if 8 <= len(digits) <= 15:
            phone = cand
            break

    linkedin = ""
    m = _LINKEDIN_RE.search(head)
    if m:
        linkedin = m.group(0).rstrip("/")
        if not linkedin.lower().startswith("http"):
            linkedin = "https://" + linkedin

    github = ""
    m = _GITHUB_RE.search(head)
    if m:
        github = m.group(0).rstrip("/")
        if not github.lower().startswith("http"):
            github = "https://" + github

    portfolio = ""
    for m in _URL_RE.finditer(head):
        u = m.group(0).rstrip("/).,;")
        if "@" in u:
            continue
        portfolio = u
        break

    name = ""
    for ln in lines[:8]:
        if "@" in ln or "http" in ln.casefold() or re.search(r"\d{3,}", ln):
            continue
        # Strip common labels
        clean = re.sub(r"(?i)^(name|full name)\s*[:\-]\s*", "", ln).strip()
        if _NAME_LINE_RE.match(clean) and 2 <= len(clean.split()) <= 4:
            name = clean
            break
        # "IBAD AKBAR" all caps
        if re.match(r"^[A-Z][A-Z\s.'-]{2,40}$", clean) and 2 <= len(clean.split()) <= 4:
            name = clean.title()
            break

    location = ""
    # Prefer "City, Country" on its own line (avoids grabbing TypeScript\nKarachi)
    for ln in lines[:15]:
        if "@" in ln or "http" in ln.casefold():
            continue
        loc_line = re.match(
            r"(?i)^(?:location|based in|lives? in)\s*[:\-]\s*(.+)$",
            ln,
        )
        cand = (loc_line.group(1).strip() if loc_line else ln).strip(" ·|-")
        if re.match(
            r"(?i)^("
            r"(?:karachi|lahore|islamabad|rawalpindi|peshawar|quetta|faisalabad|"
            r"london|berlin|dubai|abu dhabi|toronto|sydney|melbourne|auckland|"
            r"amsterdam|dublin|singapore|riyadh|doha)"
            r"(?:\s*[,|/]\s*[A-Za-z][A-Za-z .]+)?|"
            r"[A-Z][a-zA-Z .'-]{1,40}\s*,\s*"
            r"(?:Pakistan|India|Germany|Netherlands|United Kingdom|UK|UAE|"
            r"United States|USA|Canada|Australia|New Zealand|Ireland|Sweden|"
            r"Finland|Denmark|Norway|Belgium|Switzerland|Singapore|Saudi Arabia|Qatar)"
            r")$",
            cand,
        ):
            location = re.sub(r"\s+", " ", cand)
            break
    if not location:
        loc_m = re.search(
            r"(?i)\b("
            r"(?:karachi|lahore|islamabad|rawalpindi|peshawar|quetta|faisalabad|"
            r"london|berlin|dubai|abu dhabi|toronto|sydney|melbourne|auckland|"
            r"amsterdam|dublin|singapore|riyadh|doha)"
            r"(?:\s*,\s*(?:Pakistan|UAE|UK|USA|Canada|Australia|Germany|Netherlands|"
            r"Ireland|New Zealand|Sweden|Singapore))?"
            r")\b",
            head,
        )
        if loc_m:
            location = re.sub(r"\s+", " ", loc_m.group(1)).strip()

    headline = ""
    # Line after name that looks like a title
    if name:
        for i, ln in enumerate(lines[:12]):
            if name.casefold() in ln.casefold() or ln.casefold() == name.casefold():
                for nxt in lines[i + 1 : i + 4]:
                    if "@" in nxt or "http" in nxt.casefold():
                        continue
                    if _TITLE_HINTS.search(nxt) or "|" in nxt or len(nxt.split()) <= 12:
                        headline = re.sub(r"\s+", " ", nxt)[:160]
                        break
                break
    if not headline:
        for m in _TITLE_HINTS.finditer(head[:1500]):
            headline = re.sub(r"\s+", " ", m.group(0)).strip()[:160]
            break

    industry = ""
    # Ignore section headings ("EDUCATION", "Skills") so they are not read as the industry
    head_no_headings = "\n".join(
        ln for ln in head.splitlines() if len(ln.strip().split()) > 2 or ":" in ln
    )
    ind_m = re.search(
        r"(?i)\b(software|accounting|finance|healthcare|nursing|education|"
        r"marketing|design|construction|logistics|retail|legal|hospitality|"
        r"engineering|information technology|IT|saas)\b",
        head_no_headings,
    )
    if ind_m:
        industry = ind_m.group(1).title()
        if industry.lower() == "it":
            industry = "Information Technology"

    return {
        "name": name,
        "email": email,
        "phone": phone,
        "linkedin": linkedin,
        "github": github,
        "portfolio": portfolio,
        "location": location,
        "headline": headline,
        "industry": industry,
    }


_CONFIDENCE_FIELDS = (
    "name",
    "email",
    "phone",
    "linkedin",
    "github",
    "portfolio",
    "location",
    "headline",
    "industry",
    "looking_for",
    "titles",
    "skills",
)


def confidence_for_suggestions(suggestions: dict[str, Any], *, text_len: int = 0) -> dict[str, str]:
    """Per-field confidence: high / medium / low (empty → low)."""
    out: dict[str, str] = {}
    email = str(suggestions.get("email") or "").strip()
    phone = str(suggestions.get("phone") or "").strip()
    name = str(suggestions.get("name") or "").strip()
    linkedin = str(suggestions.get("linkedin") or "").strip()
    github = str(suggestions.get("github") or "").strip()
    portfolio = str(suggestions.get("portfolio") or "").strip()
    location = str(suggestions.get("location") or "").strip()
    headline = str(suggestions.get("headline") or "").strip()
    industry = str(suggestions.get("industry") or "").strip()
    looking = str(suggestions.get("looking_for") or "").strip()
    titles = [t for t in (suggestions.get("titles") or []) if str(t).strip()]
    skills = [s for s in (suggestions.get("skills") or []) if str(s).strip()]

    def _level(ok_high: bool, ok_med: bool) -> str:
        if ok_high:
            return "high"
        if ok_med:
            return "medium"
        return "low"

    out["email"] = _level(bool(email and "@" in email and "." in email.split("@")[-1]), False)
    out["phone"] = _level(bool(phone and len(re.sub(r"\D", "", phone)) >= 8), False)
    out["name"] = _level(bool(name and 2 <= len(name.split()) <= 4), bool(name))
    out["linkedin"] = _level("linkedin.com/in/" in linkedin.casefold(), bool(linkedin))
    out["github"] = _level("github.com/" in github.casefold(), bool(github))
    out["portfolio"] = _level(portfolio.startswith("http"), bool(portfolio))
    out["location"] = _level(bool(location and ("," in location or len(location.split()) >= 1)), bool(location))
    out["headline"] = _level(bool(headline and ("|" in headline or _TITLE_HINTS.search(headline))), bool(headline))
    out["industry"] = _level(False, bool(industry))
    out["looking_for"] = _level(bool(looking and " OR " in looking), bool(looking))
    out["titles"] = _level(len(titles) >= 2, len(titles) == 1)
    out["skills"] = _level(len(skills) >= 5, 1 <= len(skills) < 5)
    if text_len == 0:
        for k in _CONFIDENCE_FIELDS:
            if out.get(k) != "high":
                out[k] = "low"
    return out


def llm_enrich_suggestions(text: str, suggestions: dict[str, Any]) -> dict[str, Any]:
    """Optional LLM fill for empty/low-confidence fields. Env: UJFA_LLM_EXTRACT=1 + API key.

    Never invents employers/dates. Only fills blank or low-confidence contact/role fields.
    """
    import json as _json
    import os

    if os.environ.get("UJFA_LLM_EXTRACT", "").strip() not in {"1", "true", "yes", "on"}:
        return suggestions
    api_key = (
        os.environ.get("OPENAI_API_KEY")
        or os.environ.get("UJFA_OPENAI_API_KEY")
        or ""
    ).strip()
    if not api_key or not (text or "").strip():
        return suggestions

    conf = confidence_for_suggestions(suggestions, text_len=len(text))
    need = [
        f
        for f in ("name", "email", "phone", "headline", "location", "looking_for", "titles", "skills")
        if conf.get(f) == "low" or not suggestions.get(f)
    ]
    if not need:
        return suggestions

    prompt = (
        "Extract job-seeker profile fields from this CV text. "
        "Return JSON only with keys among: name, email, phone, linkedin, github, "
        "portfolio, location, headline, industry, looking_for, titles (array), skills (array). "
        "Fill ONLY these missing/weak fields: "
        + ", ".join(need)
        + ". Do not invent employers, dates, or credentials. Use empty string/[] if unknown.\n\n"
        + text[:12000]
    )
    try:
        import urllib.request

        body = _json.dumps(
            {
                "model": os.environ.get("UJFA_LLM_MODEL", "gpt-4o-mini"),
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": "You extract CV fields. JSON only. No invention."},
                    {"role": "user", "content": prompt},
                ],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=45) as resp:  # noqa: S310
            payload = _json.loads(resp.read().decode("utf-8"))
        content = (
            ((payload.get("choices") or [{}])[0].get("message") or {}).get("content") or "{}"
        )
        parsed = _json.loads(content)
        if not isinstance(parsed, dict):
            return suggestions
    except Exception:  # noqa: BLE001
        return suggestions

    merged = dict(suggestions)
    for key in (
        "name",
        "email",
        "phone",
        "linkedin",
        "github",
        "portfolio",
        "location",
        "headline",
        "industry",
        "looking_for",
    ):
        if key not in need:
            continue
        val = str(parsed.get(key) or "").strip()
        if val and (not merged.get(key) or conf.get(key) == "low"):
            merged[key] = val
    if "titles" in need:
        titles = parsed.get("titles") or []
        if isinstance(titles, list) and titles:
            cleaned = [str(t).strip() for t in titles if str(t).strip()][:8]
            if cleaned and (not merged.get("titles") or conf.get("titles") == "low"):
                merged["titles"] = cleaned
    if "skills" in need:
        skills = parsed.get("skills") or []
        if isinstance(skills, list) and skills:
            cleaned = [str(s).strip() for s in skills if str(s).strip()][:24]
            if cleaned and (not merged.get("skills") or conf.get("skills") == "low"):
                merged["skills"] = cleaned
    merged["_llm_enriched"] = True
    return merged


def suggest_from_text(text: str, *, max_skills: int = 12) -> dict[str, Any]:
    """Heuristic identity + titles/skills/looking_for from document text."""
    text = (text or "").strip()
    empty = {
        "titles": [],
        "skills": [],
        "looking_for": "",
        "keywords": [],
        "name": "",
        "email": "",
        "phone": "",
        "linkedin": "",
        "github": "",
        "portfolio": "",
        "location": "",
        "headline": "",
        "industry": "",
        "confidence": {k: "low" for k in _CONFIDENCE_FIELDS},
    }
    if not text:
        return empty

    identity = _extract_identity(text)

    titles = []
    # Prefer Experience / Summary region for role titles
    exp_m = re.search(
        r"(?is)(experience|employment|work history|professional experience)\s*(.+?)(?=\n\s*(education|skills|projects|certifications)\b|$)",
        text[:8000],
    )
    title_blob = (exp_m.group(2) if exp_m else text)[:4000]
    for m in _TITLE_HINTS.finditer(title_blob):
        t = re.sub(r"\s+", " ", m.group(0)).strip()
        if t and t.casefold() not in {x.casefold() for x in titles}:
            titles.append(t)
        if len(titles) >= 6:
            break

    stop = {
        "the", "and", "for", "with", "from", "that", "this", "have", "been",
        "were", "are", "was", "will", "your", "our", "you", "all", "any", "not",
        "but", "can", "has", "had", "into", "over", "such", "than", "then",
        "also", "using", "used", "work", "working", "experience", "responsible",
        "company", "team", "years", "year", "month", "months", "present",
        "education", "university", "college", "skills", "projects", "summary",
        "profile", "objective", "references", "email", "phone", "linkedin",
        "github", "http", "https", "www", "stack", "full", "senior", "junior",
        "engineer", "developer", "manager", "specialist", "analyst", "consultant",
        "achieved", "curiosity", "across", "address", "because", "building",
        "applications", "products", "systems", "users", "personal", "residents",
    }
    name_parts = {
        p.casefold()
        for p in re.split(r"\s+", identity.get("name") or "")
        if len(p) >= 2
    }
    # Prefer Skills section tokens when present
    skills_sec = re.search(
        r"(?is)\bskills\b[:\s]*(.+?)(?=\n\s*(experience|education|projects|certifications|languages)\b|$)",
        text[:6000],
    )
    skill_src = skills_sec.group(1) if skills_sec else text[:3000]
    counts: dict[str, int] = {}
    for tok in _TOKEN_RE.findall(skill_src):
        low = tok.casefold()
        if low in stop or low in name_parts or len(low) < 2:
            continue
        if tok[0].isupper() or any(c in tok for c in "+#./"):
            counts[tok] = counts.get(tok, 0) + 1
        elif low.isalpha() and len(low) >= 4:
            counts[tok] = counts.get(tok, 0) + 1

    ranked = sorted(counts.items(), key=lambda x: (-x[1], x[0].casefold()))
    city_stop = {
        "karachi", "lahore", "islamabad", "pakistan", "india", "remote",
        "present", "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
        "sep", "oct", "nov", "dec",
    }
    skills = []
    for t, _n in ranked:
        low = t.casefold()
        if low in city_stop:
            continue
        if "@" in t or "://" in t or ".com" in low or ".app" in low or "/" in t:
            continue
        if low.isalpha() and len(low) <= 3:
            continue
        skills.append(t)
        if len(skills) >= max_skills:
            break

    # Headline like "Senior Accountant | ACCA" also names the target role
    for part in re.split(r"[|•·,/]", identity.get("headline") or ""):
        part = part.strip()
        if part and _TITLE_HINTS.search(part) and part.casefold() not in {x.casefold() for x in titles}:
            titles.insert(0, part[:80])
    # keep multi-word titles, and single-word roles like "Accountant", "Pharmacist"
    titles = [t for t in titles if len(t.split()) >= 2 or len(t) >= 6][:6]
    if not identity.get("industry"):
        role_blob = " ".join(titles + [identity.get("headline") or ""]).casefold()
        for pat, ind in (
            (r"account|bookkeep|audit|tax|cpa|acca|financ|payroll", "Accounting & Finance"),
            (r"nurse|doctor|physician|pharmac|medical|clinic|care", "Healthcare"),
            (r"software|developer|engineer|devops|full.?stack|front.?end|back.?end|programmer", "Software / IT"),
            (r"design|ux|ui|graphic|illustrat", "Design"),
            (r"teach|tutor|lecturer|professor|instructor", "Education"),
            (r"market|seo|social media|content|brand|growth", "Marketing"),
            (r"sales|business development|account executive", "Sales"),
            (r"civil|mechanical|electrical|architect|construction", "Engineering & Construction"),
            (r"writer|editor|copywrit|journalist|translat", "Writing & Media"),
            (r"lawyer|legal|paralegal|attorney", "Legal"),
            (r"hr|recruit|talent|people", "Human Resources"),
        ):
            if re.search(pat, role_blob):
                identity["industry"] = ind
                break

    from agent.profile.normalize import normalize_looking_for

    looking = normalize_looking_for(
        identity.get("headline") or "",
        titles=titles,
        skills=skills,
        headline=identity.get("headline") or "",
    )
    if not looking and skills:
        looking = " OR ".join(skills[:5])

    base = {
        **identity,
        "titles": titles,
        "skills": skills,
        "looking_for": looking,
        "keywords": skills[:12],
    }
    base = llm_enrich_suggestions(text, base)
    base["confidence"] = confidence_for_suggestions(base, text_len=len(text))
    return base


def apply_suggestions_to_profile(
    suggestions: dict[str, Any],
    *,
    overwrite_empty_only: bool = True,
) -> Any:
    """Merge extraction into active profile and save.

    If the CV name clearly differs from the saved profile name (e.g. leftover
    Resume_Template / previous user on ``default``), hunt fields are replaced
    so a new upload is not stuck behind an old CFO/tech Looking-for.
    """
    from agent.profile.loader import get_active_profile, save_profile

    prof = get_active_profile(refresh=True)
    sug_name = str(suggestions.get("name") or "").strip()
    cur_name = str(prof.name or "").strip()
    new_person = bool(
        sug_name
        and cur_name
        and sug_name.casefold() != cur_name.casefold()
        and sug_name.casefold() not in cur_name.casefold()
        and cur_name.casefold() not in sug_name.casefold()
    )
    # Template / placeholder names — always treat next real CV as replace
    if cur_name.casefold() in {
        "jackson turner",
        "john doe",
        "jane doe",
        "your name",
        "full name",
    }:
        new_person = bool(sug_name)

    replace_hunt = new_person or not overwrite_empty_only

    def _set(attr: str, value: str) -> None:
        if not value:
            return
        cur = getattr(prof, attr, "") or ""
        if overwrite_empty_only and cur.strip() and not replace_hunt:
            return
        if replace_hunt or not cur.strip():
            setattr(prof, attr, value)

    _set("name", sug_name)
    _set("email", str(suggestions.get("email") or ""))
    _set("phone", str(suggestions.get("phone") or ""))
    _set("linkedin", str(suggestions.get("linkedin") or ""))
    _set("github", str(suggestions.get("github") or ""))
    _set("portfolio", str(suggestions.get("portfolio") or ""))
    _set("location", str(suggestions.get("location") or ""))
    _set("headline", str(suggestions.get("headline") or ""))
    _set("industry", str(suggestions.get("industry") or ""))
    _set("looking_for", str(suggestions.get("looking_for") or ""))

    titles_in = [t for t in (suggestions.get("titles") or []) if str(t).strip()]
    if replace_hunt and titles_in:
        prof.target_titles = list(titles_in)[:21]
    else:
        for title in titles_in:
            if title not in prof.target_titles:
                prof.target_titles.append(title)

    # Always rewrite essay / headline Looking-for into a hunt query
    try:
        from agent.profile.normalize import prepare_profile_for_hunt

        prepare_profile_for_hunt(prof)
    except Exception:  # noqa: BLE001
        pass
    # Cap noisy CV token dumps — keep hunt queries tight
    _junk = {
        "name", "what", "both", "build", "building", "across", "address", "birth",
        "achieved", "curiosity", "skype", "because", "software", "users",
        "product", "products", "apps", "applications", "systems", "design",
        "performance", "architecture", "scalable", "scale", "startups", "agencies",
    }
    skills_in: list[str] = []
    for skill in suggestions.get("skills") or []:
        s = str(skill).strip()
        if not s or s.casefold() in _junk or len(s) < 2:
            continue
        skills_in.append(s)
        if len(skills_in) >= 24:
            break
    if replace_hunt and skills_in:
        prof.skills = skills_in
    else:
        for s in skills_in:
            if s not in prof.skills:
                prof.skills.append(s)
            if len(prof.skills) >= 24:
                break

    kws_in: list[str] = []
    for kw in suggestions.get("keywords") or []:
        s = str(kw).strip()
        if not s or s.casefold() in _junk:
            continue
        kws_in.append(s)
        if len(kws_in) >= 20:
            break
    if replace_hunt and kws_in:
        prof.keywords = kws_in
    else:
        for s in kws_in:
            if s not in prof.keywords:
                prof.keywords.append(s)
            if len(prof.keywords) >= 20:
                break

    # New CV on shared default → do not keep prior user's visa-strict finance mode
    if replace_hunt:
        prof.require_visa_sponsorship = False
        if not prof.mobility:
            prof.mobility = "flexible"

    save_profile(prof)
    return prof


def documents_root(slug: str | None = None) -> Path:
    """Per-workspace documents/ mirror of repo documents/ folders."""
    root = workspace_dir(slug) / "documents"
    for cat, _label, _help in DOC_CATEGORIES:
        (root / cat).mkdir(parents=True, exist_ok=True)
    return root


def category_dir(category: str, *, slug: str | None = None) -> Path:
    cat = (category or "").strip().lower()
    if cat not in DOC_CATEGORY_IDS:
        raise ValueError(f"unknown document category: {category}")
    path = documents_root(slug) / cat
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_category_files(category: str, *, slug: str | None = None) -> list[dict[str, Any]]:
    folder = category_dir(category, slug=slug)
    out: list[dict[str, Any]] = []
    for p in sorted(folder.rglob("*")):
        if not p.is_file() or p.name == ".gitkeep":
            continue
        rel = str(p.relative_to(workspace_dir(slug))).replace("\\", "/")
        out.append(
            {
                "name": p.name,
                "path": str(p),
                "rel": rel,
                "size": p.stat().st_size,
                "suffix": p.suffix.lower(),
            }
        )
    return out


def list_all_documents(*, slug: str | None = None) -> dict[str, list[dict[str, Any]]]:
    return {cat: list_category_files(cat, slug=slug) for cat, _a, _b in DOC_CATEGORIES}


def save_upload(
    filename: str,
    data: bytes,
    *,
    slug: str | None = None,
    category: str | None = None,
) -> Path:
    """Save one file. Prefer category folder; fall back to uploads/."""
    slug = slug or get_active_slug()
    if category:
        dest_dir = category_dir(category, slug=slug)
    else:
        dest_dir = uploads_dir(slug)
        dest_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.\-]+", "_", Path(filename).name)[:180]
    dest = dest_dir / safe
    if dest.exists():
        stem, ext = dest.stem, dest.suffix
        i = 1
        while dest.exists():
            dest = dest_dir / f"{stem}_{i}{ext}"
            i += 1
    dest.write_bytes(data)
    return dest


def remove_document(rel_or_path: str, *, slug: str | None = None) -> dict[str, Any]:
    """Delete one uploaded file and drop it from profile.documents."""
    slug = slug or get_active_slug()
    root = workspace_dir(slug)
    raw = (rel_or_path or "").strip().replace("\\", "/")
    path = Path(raw)
    if not path.is_absolute():
        path = (root / raw).resolve()
    else:
        path = path.resolve()
    # Safety: only delete inside this workspace
    try:
        path.relative_to(root.resolve())
    except ValueError:
        return {"ok": False, "error": "path outside workspace"}
    if not path.is_file():
        return {"ok": False, "error": "file not found"}
    try:
        rel = str(path.relative_to(root)).replace("\\", "/")
    except ValueError:
        rel = path.name
    path.unlink(missing_ok=True)
    prof = get_active_profile(refresh=True)
    if rel in prof.documents:
        prof.documents = [d for d in prof.documents if d != rel]
        save_profile(prof, slug=slug)
    return {"ok": True, "removed": rel}


def process_upload(
    path: Path,
    *,
    apply_to_profile: bool = True,
    category: str | None = None,
) -> dict[str, Any]:
    """Handle one uploaded file; update profile when apply_to_profile."""
    ext = path.suffix.lower()
    cat = (category or "").strip().lower() or None
    result: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "ext": ext,
        "category": cat or "",
        "ok": True,
        "kind": "attachment",
        "suggestions": {},
        "profile_imported": False,
    }

    if ext not in ALLOWED_EXT:
        result["ok"] = False
        result["error"] = f"unsupported type {ext}"
        return result

    if ext == ".json":
        result["kind"] = "profile_json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("JSON root must be an object")
            banned = {"__import__", "eval", "exec", "os", "subprocess"}
            if banned & set(data.keys()):
                raise ValueError("JSON contains disallowed keys")
            if apply_to_profile:
                import_profile_json(data, merge=True)
                result["profile_imported"] = True
            result["suggestions"] = {
                "titles": list(data.get("target_titles") or [])[:8],
                "skills": list(data.get("skills") or [])[:20],
                "looking_for": str(data.get("looking_for") or ""),
            }
        except Exception as exc:  # noqa: BLE001
            result["ok"] = False
            result["error"] = str(exc)
        # still register path
        _register_doc_path(path, apply=apply_to_profile)
        return result

    text = extract_text_from_file(path)
    result["kind"] = cat or ("cv" if ext in {".pdf", ".docx", ".txt", ".md"} else "image")
    if ext in {".png", ".jpg", ".jpeg", ".webp"} and not text.strip():
        result["ocr"] = False
        result["note"] = "Image stored only — no OCR in v1; paste text or upload PDF/DOCX for autofill."
    suggestions = suggest_from_text(text)
    result["suggestions"] = suggestions
    result["confidence"] = suggestions.get("confidence") or {}
    result["text_len"] = len(text)

    parse_ok = (cat in _PARSE_CATEGORIES) if cat else True
    has_signal = any(
        suggestions.get(k)
        for k in (
            "name",
            "email",
            "phone",
            "linkedin",
            "skills",
            "titles",
            "looking_for",
            "headline",
        )
    )
    if apply_to_profile and parse_ok and has_signal:
        # Fill Identity + Looking-for form fields (empty fields only — user can edit after)
        apply_suggestions_to_profile(suggestions, overwrite_empty_only=True)
        _register_doc_path(path, apply=True)
        result["profile_filled"] = True
    elif apply_to_profile:
        _register_doc_path(path, apply=True)

    return result


def _register_doc_path(
    path: Path,
    *,
    apply: bool,
    profile: Any | None = None,
) -> None:
    if not apply:
        return
    try:
        rel = str(path.relative_to(workspace_dir())).replace("\\", "/")
    except ValueError:
        rel = path.name
    prof = profile or get_active_profile(refresh=True)
    if rel not in prof.documents:
        prof.documents.append(rel)
        save_profile(prof)
