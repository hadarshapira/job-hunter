"""Recognise jobs posted by recruitment / staffing agencies (חברות השמה), which the user can skip.

Three signals, any one is enough:
- the company is a known agency (KNOWN, compared without case, spaces or punctuation),
- the company name says so ("... גיוס והשמה", "XYZ Recruitment", "Staffing"),
- the description opens by hiding the employer, the way agency ads do: "A global high-tech company in
  Ness Ziona is looking for...", "for a large, well-established organization", "לארגון ממשלתי גדול...",
  "לחברת הייטק מובילה דרוש/ה...". Only the opening is read, so a company describing its own customers
  later in the text doesn't count.
"""

import re

# Known agencies in Israel. Their names alone don't say "agency" ("קבוצת יעל תוכנה", "Gotfriends").
KNOWN = [
    "Experis",
    "Manpower",
    "ManpowerGroup",
    "מנפאואר",
    "Adecco",
    "Randstad",
    "Hays",
    "Michael Page",
    "Robert Half",
    "Gotfriends",
    "גוטפרנדס",
    "Ethosia",
    "אתוסיה",
    "Nisha",
    "נישה",
    "Adam Total",
    "Adamtotal",
    "אדם טוטל",
    "Yael Group",
    "Yael Software",
    "Yael Korentec",
    "קבוצת יעל",
    "יעל תוכנה",
    "comblack",
    "קומבלק",
    "SQLink",
    "Allstars",
    "Allstars-IT",
    "Recruitx",
    "Horizon Technologies",
]

_NAME = re.compile(
    r"השמה|גיוס|כו?ח[ -]אדם|פלי?סמנט|אגנסי|\brecruit|\bstaffing\b|\bplacements?\b|head ?hunt|\bhuman capital\b|\bpersonnel\b|"
    r"\btalent (acquisition|solutions|partners)\b|\bhr (solutions|services)\b|"
    # A hidden employer (JobNet: "חברה דיסקרטית", "שם חברה חסוי"): how agencies post
    r"דיסקרטי|חסוי|\bconfidential\b",
    re.I,
)

_OPENING = re.compile(
    r"\b(for|on behalf of) (our|a|an) (client|customer)\b|\bour client\b|\bclient company\b|"
    r"\b(for|on behalf of) (a|an) (leading|large|global|well[- ]established|international|fast[- ]growing|successful|"
    r"innovative)\b[^.!\n]{0,60}\b(company|organi[sz]ation|startup|firm|enterprise)\b|"
    r"^\W*(a|an|we are looking for a|we're looking for a) (global|leading|large|well[- ]established|fast[- ]growing|"
    r"successful|innovative|international|israeli|top|growing)\b[^.!\n]{0,80}\b(company|organi[sz]ation|startup|"
    r"leader|firm|enterprise)\b|"
    r"חברת השמה|משרד השמה|לקוח(ה)? שלנו|ללקוח(ה)? (שלנו|מוביל)|לחברת לקוח|עבור לקוח|"
    r"(^|\s)(ל|עבור )(חברת|חברה|ארגון) (הייטק |היי-טק |תוכנה |טכנולוגיה |טכנולוגית |סטארט-?אפ |פינטק |ביטחוני(ת)? |ממשלתי |"
    r"פיננסי |בינלאומי(ת)? )?"
    r"(גדול(ה)?|מוביל(ה)?|ותיק(ה)?|בינלאומי(ת)?|ממשלתי|ביטחוני(ת)?|פיננסי|גלובלי(ת)?)",
    re.I,
)


def _key(name: str) -> str:
    return re.sub(r"[^\w]+", "", (name or "").lower())


_KNOWN_KEYS = [_key(k) for k in KNOWN]


def agency_reason(company: str, description: str = "", title: str = "") -> str:
    """Why this looks like a recruitment agency's posting, or "" when it doesn't. The title counts too:
    "Data Engineer עבור חברה ביטחונית מובילה" hides the employer just like the description's opening."""
    key = _key(company)
    if key and any(k and (key == k or key.startswith(k)) for k in _KNOWN_KEYS):
        return "known recruitment agency"
    if _NAME.search(company or ""):
        return "company name says it's an agency"
    opening = re.sub(r"\s+", " ", (description or "")[:300])
    if _OPENING.search(opening) or _OPENING.search(re.sub(r"\s+", " ", title or "")):
        return "ad hides the employer's name"
    return ""


def is_agency(company: str, description: str = "", title: str = "") -> bool:
    return bool(agency_reason(company, description, title))
