"""Remove personal contact details from notice text.

Government bid notices name the contracting officer or buyer and give their
email address and phone number. That is fine on SAM.gov, but a lead workbook
gets forwarded, and a committed sample should not carry a list of named
federal and city staff. So every bid and grant source passes its text through
``scrub_contacts`` before anything else sees it, and the workbook writer runs
it again over the cells it writes.

What goes:

* email addresses (``[email removed]``)
* US phone and fax numbers (``[phone removed]``)
* a person's name where the notice marks it as a contact: after "Contracting
  Officer:", "POC:", "Contact:", "addressed to:", before ", Contracting
  Officer", or right before a removed email address

What stays: agency names, office names, street addresses of government
buildings, solicitation numbers, dates and dollar amounts. Names in other
places (a building named after someone, a quoted official) are left alone;
this is a filter for contact details, not a general name detector.
"""

from __future__ import annotations

import re

EMAIL = "[email removed]"
PHONE = "[phone removed]"
NAME = "[name removed]"

_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# 555-123-4567, (555) 123-4567, 555.123.4567, +1 555 123 4567, with an optional extension.
_PHONE = re.compile(
    r"(?<![\w-])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}"
    r"(?:\s*(?:x|ext\.?|extension)\s*\d{1,6})?(?![\w-])",
    re.I,
)
_HONORIFIC = r"(?:(?:Mr|Ms|Mrs|Dr|Miss)\.?\s+)?"
# Capitalized words that start a role or an office, not a person's name.
_NOT_NAME = (
    r"(?!(?:Contracting|Contract|Contracts|Procurement|Purchasing|Program|Project|Grants?"
    r"|Federal|Service|Services|Point|E-?mail|Phone|Fax|Contact|Questions?|Primary"
    r"|Alternate|Secondary|Department|Office|Division|Branch|United|National|The|All"
    r"|Please|Responses?|Offerors?|Vendors?|Agency|City|County|State|Bureau|Officers?"
    r"|Specialists?|Representatives?|Manager|Analyst|Administrator|Desk|Team)\b)"
)
_WORD = rf"{_NOT_NAME}[A-Z][a-zA-Z'\-]+"
# Two or three capitalized words, allowing initials and hyphens: "Joshua D. Mahon".
_PERSON = rf"{_HONORIFIC}{_WORD}(?:\s+[A-Z]\.)?(?:\s+{_WORD}){{1,2}}"
# Right before an email address a lone surname counts too ("Joshua Mahon Mahon: ...").
_PERSON_NEAR_EMAIL = rf"{_HONORIFIC}{_WORD}(?:\s+[A-Z]\.)?(?:\s+{_WORD}){{0,2}}"
_ROLE = (
    r"(?:Contracting Officer(?:'?s)? Representative|Contracting Officer"
    r"|Contract(?:ing)? Specialist|Procurement Analyst|Buyer"
    r"|Purchasing Agent|Grants? (?:Management )?(?:Officer|Specialist)|Program Officer"
    r"|Contract Administrator|Contract Analyst|Project Manager|COR)"
)
_LABEL = (
    r"(?:Point of Contact|P\.?O\.?C\.?|Contact(?: Person| Name)?|Attn\.?|Attention"
    r"|addressed to|Primary|Alternate|Secondary|Questions? (?:to|for)|Contracting Officer"
    r"|Contract(?:ing)? Specialist|Buyer|Agency Contact)"
)
# "POC: Erick Plamann" / "Contracting Officer: Mr. Darrell Hutchens" / "P.O.C. Dan Smith"
_AFTER_LABEL = re.compile(
    rf"((?:\b{_LABEL}\s*[:\-]|\bP\.O\.C\.|\bPOC\b)\s*(?:{_ROLE}\s*[:\-]?\s*)?){_PERSON}"
)
# "submitted to the Contracting Officer Tanya Torres"
_AFTER_ROLE = re.compile(rf"(\b{_ROLE}\s*[:\-]?\s*){_PERSON}")
# "Tabitha Rambert, Contracting Officer" / "Kat Smith, Senior Project Manager"
_BEFORE_ROLE = re.compile(
    rf"{_PERSON}(?=\s*,\s*(?:(?:Senior|Lead|Chief|Principal|Supervising)\s+)?{_ROLE}\b)"
)
# "contact Jane Smith by email" / "should be e-mailed to Jane Smith, ..."
_AFTER_VERB = re.compile(
    rf"(\b(?:[Cc]ontact(?:ing)?|e-?mailed to|directed to|submitted to|sent to|[Cc]all)\s+)"
    rf"{_PERSON}(?=\s*(?:,|:|\(|\[|by\s+(?:e-?mail|phone)|at\s))"
)
# "to Patrick Ford email: [email removed]" / "Joshua Mahon: [email removed]"
_BEFORE_EMAIL = re.compile(
    rf"(?<![\w.]){_PERSON_NEAR_EMAIL}"
    rf"(?=\s*(?:,|:|\(|-)?\s*(?i:e-?mail(?: address)?\s*[:\-]?\s*|at\s+)?\(?{re.escape(EMAIL)})"
)


def scrub_contacts(text: str | None) -> str:
    """Return ``text`` with emails, phone numbers and marked contact names removed."""
    if not text:
        return text or ""
    out = _EMAIL.sub(EMAIL, text)
    out = _PHONE.sub(PHONE, out)
    out = _AFTER_LABEL.sub(lambda m: m.group(1) + NAME, out)
    out = _AFTER_ROLE.sub(lambda m: m.group(1) + NAME, out)
    out = _BEFORE_ROLE.sub(NAME, out)
    out = _AFTER_VERB.sub(lambda m: m.group(1) + NAME, out)
    out = _BEFORE_EMAIL.sub(NAME, out)
    return out


def has_contacts(text: str | None) -> bool:
    """True if an email address or phone number is still in ``text``."""
    return bool(text) and bool(_EMAIL.search(text or "") or _PHONE.search(text or ""))
