"""Resilient parser for Windows Test Log (.wtl / WTT-Logger XML) files.

Handles UTF-16LE (standard TAEF/WTTLogger output), UTF-8, invalid XML 1.0
control characters, and truncated logs where a crash/bugcheck prevented
writing the closing </WTT-Logger> tag.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from typing import Any

# XML 1.0 forbids control chars except \t (0x09), \n (0x0A), \r (0x0D)
_INVALID_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_XML_DECL_RE = re.compile(r"^\s*<\?xml[^>]*\?>\s*", re.IGNORECASE)


def decode_wtl_bytes(raw: bytes) -> str:
    """Decode raw .wtl bytes handling UTF-16LE/BE BOM, UTF-8 BOM, and plain UTF-8."""
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16-le", errors="replace").lstrip("\ufeff")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be", errors="replace").lstrip("\ufeff")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="replace")
    # Heuristic: UTF-16LE without BOM has many null bytes on odd positions
    sample = raw[:200]
    if sample and sample[1::2].count(0) > len(sample) // 4:
        return raw.decode("utf-16-le", errors="replace")
    return raw.decode("utf-8", errors="replace")


def _parse_xml_resilient(text: str) -> tuple[ET.Element | None, bool, str | None]:
    """Parse WTT-Logger XML, recovering from missing closing tags or control chars."""
    cleaned = _INVALID_XML_CHARS_RE.sub("", text)
    cleaned = _XML_DECL_RE.sub("", cleaned, count=1).strip()
    if not cleaned:
        return None, False, "Empty WTL log file."

    truncated = False
    if "<WTT-Logger" not in cleaned:
        cleaned = f"<WTT-Logger>{cleaned}</WTT-Logger>"
    elif "</WTT-Logger>" not in cleaned:
        truncated = True
        # Trim any incomplete trailing tag before closing
        last_gt = cleaned.rfind(">")
        if last_gt != -1:
            cleaned = cleaned[: last_gt + 1]
        cleaned = cleaned + "\n</WTT-Logger>"

    try:
        return ET.fromstring(cleaned), truncated, None
    except ET.ParseError as exc:
        # Second-chance recovery: drop malformed tail back to last complete top-level close tag
        for marker in ("</EndTest>", "</Error>", "</Msg>", "</PFRollup>", "/>"):
            idx = cleaned.rfind(marker)
            if idx != -1:
                candidate = cleaned[: idx + len(marker)]
                if not candidate.rstrip().endswith("</WTT-Logger>"):
                    candidate += "\n</WTT-Logger>"
                try:
                    return ET.fromstring(candidate), True, f"Recovered from XML error: {exc}"
                except ET.ParseError:
                    continue
        return None, True, f"Failed to parse WTL XML: {exc}"


def parse_wtl_text(
    text: str,
    *,
    keyword: str | None = None,
    max_errors: int = 50,
    max_warnings: int = 20,
    max_messages: int = 50,
    context_messages: int = 5,
    include_messages: bool = False,
) -> dict[str, Any]:
    """Parse WTT-Logger XML text into a compact, AI-friendly structured report."""
    root, truncated, parse_warning = _parse_xml_resilient(text)
    if root is None:
        # Plain-text fallback for non-XML logs
        lines = text.splitlines()
        kw_re = re.compile(keyword, re.IGNORECASE) if keyword else None
        matched = [ln for ln in lines if not kw_re or kw_re.search(ln)]
        return {
            "format": "plain_text_fallback",
            "truncated": truncated,
            "parse_warning": parse_warning,
            "total_lines": len(lines),
            "lines": matched[:max_messages],
        }

    kw_re = re.compile(keyword, re.IGNORECASE) if keyword else None

    metadata: dict[str, Any] = {}
    rollup: dict[str, int] = {}
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    messages: list[dict[str, Any]] = []
    failed_tests: list[dict[str, Any]] = []
    passed_count = 0
    failed_count = 0
    blocked_count = 0
    skipped_count = 0

    current_test: dict[str, Any] | None = None
    recent_msgs: deque[str] = deque(maxlen=max(context_messages, 0))

    for elem in root:
        tag = elem.tag
        attrib = elem.attrib

        if tag == "RTI" and not metadata.get("machine"):
            metadata["machine"] = attrib.get("Machine", "")
            metadata["process"] = attrib.get("ProcessName", "")
            metadata["base_time"] = attrib.get("BaseTime", "")
        elif tag == "Machine" and not metadata.get("os"):
            metadata["os"] = attrib.get("OS", "")
            metadata["build"] = attrib.get("Build", "")
            metadata["platform"] = attrib.get("Platform", "")
        elif tag == "StartTest":
            title = attrib.get("Title", "")
            current_test = {
                "title": title,
                "result": "Running",
                "errors": [],
                "warnings": [],
                "context_messages": [],
            }
            recent_msgs.clear()
        elif tag == "Msg":
            user_text = attrib.get("UserText", "").strip()
            if user_text:
                recent_msgs.append(user_text)
                if (
                    (include_messages or kw_re is not None)
                    and len(messages) < max_messages
                    and (kw_re is None or kw_re.search(user_text))
                ):
                    messages.append(
                        {
                            "test": current_test["title"] if current_test else "",
                            "text": user_text,
                        }
                    )
        elif tag in ("Error", "Assert"):
            entry: dict[str, Any] = {
                "test": current_test["title"] if current_test else "",
                "text": attrib.get("UserText", "").strip(),
            }
            if attrib.get("ErrCode"):
                entry["err_code"] = attrib["ErrCode"]
            if attrib.get("ErrType"):
                entry["err_type"] = attrib["ErrType"]
            if attrib.get("File"):
                entry["file"] = attrib["File"]
            if attrib.get("Line"):
                entry["line"] = attrib["Line"]
            if context_messages > 0 and recent_msgs:
                entry["preceding_messages"] = list(recent_msgs)

            if len(errors) < max_errors:
                errors.append(entry)
            if current_test is not None:
                if len(current_test["errors"]) < 20:
                    current_test["errors"].append(entry)
                if context_messages > 0 and not current_test["context_messages"] and recent_msgs:
                    current_test["context_messages"] = list(recent_msgs)
        elif tag == "Warn":
            warn_entry = {
                "test": current_test["title"] if current_test else "",
                "text": attrib.get("UserText", "").strip(),
            }
            if len(warnings) < max_warnings:
                warnings.append(warn_entry)
            if current_test is not None and len(current_test["warnings"]) < 10:
                current_test["warnings"].append(warn_entry["text"])
        elif tag == "EndTest":
            res = attrib.get("Result", "")
            title = attrib.get("Title") or (current_test["title"] if current_test else "")
            lower_res = res.lower()
            if lower_res == "pass":
                passed_count += 1
            elif lower_res == "fail":
                failed_count += 1
            elif lower_res == "blocked":
                blocked_count += 1
            elif lower_res == "skip":
                skipped_count += 1

            if lower_res in ("fail", "blocked"):
                block = current_test or {
                    "title": title,
                    "errors": [],
                    "warnings": [],
                    "context_messages": list(recent_msgs),
                }
                block["title"] = title
                block["result"] = res
                if len(failed_tests) < max_errors:
                    failed_tests.append(block)
            current_test = None
            recent_msgs.clear()
        elif tag == "PFRollup":
            for k in ("Total", "Passed", "Failed", "Blocked", "Warned", "Skipped"):
                if k in attrib:
                    try:
                        rollup[k.lower()] = int(attrib[k])
                    except ValueError:
                        pass

    # If the log was truncated mid-test with errors, still surface it
    if current_test is not None and current_test["errors"]:
        current_test["result"] = "Truncated/Crashed"
        if len(failed_tests) < max_errors:
            failed_tests.append(current_test)

    if not rollup:
        total = passed_count + failed_count + blocked_count + skipped_count
        rollup = {
            "total": total,
            "passed": passed_count,
            "failed": failed_count,
            "blocked": blocked_count,
            "warned": len(warnings),
            "skipped": skipped_count,
        }

    result: dict[str, Any] = {
        "format": "wtt_logger_xml",
        "truncated": truncated,
        "metadata": metadata,
        "rollup": rollup,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "failed_tests": failed_tests,
        "errors": errors,
        "warnings": warnings,
    }
    if parse_warning:
        result["parse_warning"] = parse_warning
    if include_messages or kw_re is not None:
        result["messages"] = messages
    return result


def parse_wtl_file(
    path: str | Path,
    *,
    keyword: str | None = None,
    max_errors: int = 50,
    max_warnings: int = 20,
    max_messages: int = 50,
    context_messages: int = 5,
    include_messages: bool = False,
) -> dict[str, Any]:
    """Read and parse a local .wtl file."""
    file_path = Path(path).expanduser().resolve()
    raw = file_path.read_bytes()
    text = decode_wtl_bytes(raw)
    parsed = parse_wtl_text(
        text,
        keyword=keyword,
        max_errors=max_errors,
        max_warnings=max_warnings,
        max_messages=max_messages,
        context_messages=context_messages,
        include_messages=include_messages,
    )
    parsed["file_size_bytes"] = len(raw)
    return parsed
