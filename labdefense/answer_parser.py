import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class ParsedAnswer:
    heard: str = ""
    say_now: str = ""
    add_more: str = ""
    reference: str = ""
    raw_body: str = ""
    is_structured: bool = False


_SECTION_PATTERNS = [
    ("heard", re.compile(r"^(?:почуто|питання)\s*:\s*(.*)$", re.IGNORECASE)),
    ("say_now", re.compile(r"^скажи\s+зараз\s*:\s*(.*)$", re.IGNORECASE)),
    ("add_more", re.compile(r"^додати(?:\s+якщо\s+продовжують)?\s*:\s*(.*)$", re.IGNORECASE)),
    ("reference", re.compile(r"^уточнення\s*:\s*(.*)$", re.IGNORECASE)),
]


def parse_answer(text: str) -> ParsedAnswer:
    """Parses streaming or completed two-tier assistant output into structured sections."""
    if not text or not text.strip():
        return ParsedAnswer()

    sections: dict[str, list[str]] = {
        "heard": [],
        "say_now": [],
        "add_more": [],
        "reference": [],
    }
    current_key: Optional[str] = None
    in_code_block = False
    found_tier_marker = False

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code_block = not in_code_block

        matched_key = None
        matched_rest = ""
        if not in_code_block:
            for key, pattern in _SECTION_PATTERNS:
                m = pattern.match(stripped)
                if m:
                    matched_key = key
                    matched_rest = m.group(1).strip()
                    if key in ("say_now", "add_more"):
                        found_tier_marker = True
                    break

        if matched_key is not None:
            current_key = matched_key
            if matched_rest:
                sections[current_key].append(matched_rest)
        elif current_key is not None:
            sections[current_key].append(line)

    if not found_tier_marker:
        return ParsedAnswer(
            heard="\n".join(sections["heard"]).strip(),
            raw_body=text,
            is_structured=False,
        )

    return ParsedAnswer(
        heard="\n".join(sections["heard"]).strip(),
        say_now="\n".join(sections["say_now"]).strip(),
        add_more="\n".join(sections["add_more"]).strip(),
        reference="\n".join(sections["reference"]).strip(),
        raw_body=text,
        is_structured=True,
    )


_REF_PATTERN = re.compile(r"([A-Za-z0-9_./\\-]+\.[A-Za-z0-9]+):(\d+)")


def verify_code_reference(reference: str, context_text: str) -> str:
    """Verifies that file:line in reference actually exists in loaded context_text."""
    clean_ref = (reference or "").strip()
    if not clean_ref or not context_text:
        return ""

    matches = _REF_PATTERN.findall(clean_ref)
    if not matches:
        return ""

    # Parse context_text into {normalized_rel_path: section_text}
    file_sections: dict[str, str] = {}
    parts = context_text.split("=== [FILE] ")
    for part in parts[1:]:
        header_end = part.find(" ===\n")
        if header_end == -1:
            continue
        rel_path = part[:header_end].strip().replace("\\", "/")
        body_end = part.find("\n=== [", header_end)
        body = part[header_end + 5:] if body_end == -1 else part[header_end + 5:body_end]
        file_sections[rel_path] = body

    if not file_sections:
        return ""

    for ref_file, line_str in matches:
        norm_ref = ref_file.replace("\\", "/").lstrip("./")
        line_prefix = f"{line_str}:"
        for rel_path, body in file_sections.items():
            if rel_path == norm_ref or rel_path.endswith("/" + norm_ref) or rel_path.rsplit("/", 1)[-1] == norm_ref:
                for body_line in body.splitlines():
                    if body_line.startswith(line_prefix):
                        return clean_ref

    return ""
