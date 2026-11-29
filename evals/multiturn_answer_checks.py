"""Narrow final-answer coverage checks, independent of tool execution and calculations.

Recognizes labelled service blocks/list items and simple Markdown tables.
Unrecognized wording requires review; parsed contradictory facts fail verification.
These checks never assign manual factual-accuracy, grounding or relevance scores.
"""

from datetime import datetime
import re
from zoneinfo import ZoneInfo


_CLOCK = r"(?<![\d:])(?:[01]?\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:\s*[ap]m)?(?![\d:])"
_LABELS = {"estimated": r"(?:estimated|estimate|est\.?)", "scheduled": r"(?:scheduled|sched\.?)"}
_ZONE = r"(?:(?:UTC|GMT)?[+-]\d{2}:?\d{2}|(?-i:[A-Z]{1,5})\b)"
_MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
_DAY = r"(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?\d{1,2}\s+(?:" + '|'.join(_MONTHS) + r")(?:\s+\d{4})?"
_STAMP = r"(?:\b(?:\d{4}-\d{2}-\d{2}[ T]|" + _DAY + r",?\s+))?" + _CLOCK + r"(?:\s*" + _ZONE + ")?"
_LIST_ITEM = re.compile(r"^(\s*)(?:\d+[.)]|[-+])\s+")
_NOTICE_HEADING = re.compile(r"^(?:#{1,6}\s*)?(?:(?:directly associated|broader contextual|contextual|route|general|service)\s+)?(?:disruption\s+)?notices?:\s*$", re.I)
_DESTINATION_DETAIL = re.compile(
    r"^(?:stops? at|confirmed (?:to stop|stop) at|PTV (?:service )?destination|train listed by PTV as bound for|"
    r"train(?:'s)? destination|destination/terminus|terminus)\b", re.I)


def _parts(text):
    values = []
    for stamp in re.finditer(_STAMP, text, re.I):
        match = re.search(_CLOCK, stamp.group(), re.I)
        value = re.sub(r"\s+", "", match.group()).lower()
        period = value[-2:] if value.endswith(("am", "pm")) else None
        if period:
            value = value[:-2]
        parts = [int(part) for part in value.split(":")]
        hour, minute = parts[:2]
        if period:
            if not 1 <= hour <= 12:
                continue
            hour = hour % 12 + (12 if period == "pm" else 0)
        date = re.match(r"\d{4}-\d{2}-\d{2}", stamp.group())
        human = re.match(r"(?:(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+)?(\d{1,2})\s+(" + '|'.join(_MONTHS) + r")(?:\s+(\d{4}))?", stamp.group(), re.I)
        if human:
            month = next(index for index, name in enumerate(_MONTHS, 1) if name.lower() == human[3].lower())
            date_text = f"{human[4] or '--'}-{month:02}-{int(human[2]):02}"
        else:
            date_text = date.group() if date else None
        zone = stamp.group()[match.end():].strip()
        values.append({"time": f"{hour:02}:{minute:02}:{parts[2] if len(parts) == 3 else 0:02}",
                       "precision": "second" if len(parts) == 3 else "minute",
                       "date": date_text, "weekday": human[1] if human else None, "zone": zone or None})
    return values


def _times(text):
    return [value["time"] for value in _parts(text)]


def _labelled_parts(text, label):
    shared = re.search(r"\b(?:estimated\s+and\s+scheduled|scheduled\s+and\s+estimated)\s*(?:(?:at|:)\s*)?(" + _STAMP + ")", text, re.I)
    if shared:
        return _parts(shared.group(1))
    name = _LABELS[label]
    suffix = r"(?:\s+(?:at|time|departure|is)){0,2}\s*[:=\u2013\u2014-]?\s*"
    forward = re.findall(r"\b" + name + suffix + "(" + _STAMP + ")", text, re.I)
    # In "estimated 10:00 (scheduled 09:59)", scheduled labels 09:59, not 10:00.
    backward = re.findall("(" + _STAMP + r")\s*[([]?\s*" + name
                          + r"\b(?!" + suffix + _STAMP + ")", text, re.I)
    values = []
    for match in forward + backward:
        for value in _parts(match):
            if value not in values:
                values.append(value)
    return values


def _mentions(text, name):
    return isinstance(name, str) and bool(name) and bool(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I))


def _records(answer, destinations, *, destination_roles=False):
    from evals.destination_checks import _service_heading_labels

    records = []
    headers = None
    block = []
    indent = 0
    notice_section = False
    can_join = False

    def emit(record, kind):
        """Join adjacent complementary fragments using answer evidence only.

        A new timing block, repeated field, two named identities, numbered item
        or table row is a service boundary. Ambiguous fragments stay separate.
        """
        nonlocal can_join
        record["_kind"] = kind
        record["_service_block"] = bool(_service_heading_labels(record["destination"]))
        record["_names"] = {name for name in destinations if _mentions(record["destination"], name)}
        identity = _LIST_ITEM.sub("", record["destination"]).strip()
        first_field = re.search(r"\b(?:estimated|estimate|scheduled|platform|plat)\b", identity, re.I)
        prefix = identity[:first_field.start()].strip(" -,:\u2013\u2014") if first_field else ""
        # Boundaries must also recognise names absent from the golden expectations.
        # A leading "1:19 pm (estimated)" is timing, not a named service.
        record["_identified"] = bool(record["_names"] or re.search(r"[A-Za-z]", re.sub(_STAMP, "", prefix, flags=re.I))
            or re.search(r"\b(?:towards|terminates at|for|to)\s+[A-Za-z]", identity, re.I))
        record["estimate_unavailable"] = record.get("estimate_unavailable", False) or bool(re.search(
            r"(?:estimate.*(?:unavailable|not available)|no (?:real.time )?estimate)", record["text"], re.I))
        if (records and records[-1]["_kind"] == "journey_heading" and kind in {"service_heading", "table"}
                and not any(records[-1][field] for field in ("scheduled", "estimated", "platform"))):
            records.pop()  # A journey heading is not an additional train.
        if can_join and records and kind not in {"table", "service_heading"}:
            previous = records[-1]
            fields = lambda row: {field for field in ("scheduled", "estimated", "platform")
                                  if row[field] or field == "estimated" and row.get("estimate_unavailable")}
            left, right = fields(previous), fields(record)
            both_timed = bool(left & {"scheduled", "estimated"}) and bool(right & {"scheduled", "estimated"})
            separate_items = kind == "numbered"
            new_service = re.search(r"\b(?:another|second|third|next)\s+(?:train|service|departure)\b", record["text"], re.I)
            heading_continuation = (previous["_kind"] == "journey_heading" and not left
                                    and right and not record["_identified"])
            role_detail = kind == "destination_detail" and bool(left & {"scheduled", "estimated"})
            explicit_service_continuation = previous["_service_block"] and not record["_identified"]
            complementary = (left and right and not left & right and (not both_timed or explicit_service_continuation)
                             and not (previous["_identified"] and record["_identified"]))
            service_continuation = previous["_service_block"] and not left and right and not record["_identified"]
            if ((complementary or heading_continuation or role_detail or service_continuation)
                    and not separate_items and not new_service):
                for field in right:
                    previous[field] = record[field]
                previous["estimate_unavailable"] |= record["estimate_unavailable"]
                if record["_identified"] and not role_detail:
                    previous["destination"] = record["destination"]
                    previous["_names"] = record["_names"]
                    previous["_identified"] = True
                previous["text"] += " " + record["text"]
                return
        records.append(record)
        can_join = kind != "table"

    def flush():
        nonlocal can_join
        if not block:
            return
        text = " ".join(part.strip() for part in block)
        # List identities come from the heading, never from a notice in its body.
        identity = block[0].strip()
        if (re.search(r"\bplatform\b", text, re.I)
                or any(_mentions(identity, name) for name in destinations)
                or _times(text)):
            emit({"text": text, "destination": identity,
                            "estimated": _labelled_parts(text, "estimated"),
                            "scheduled": _labelled_parts(text, "scheduled"),
                            "platform": re.findall(r"\b(?:platform|plat\.?)\s*[:#]?\s*(\w+)", text, re.I)},
                 "numbered" if re.match(r"\s*\d+[.)]\s", block[0]) else "bullet")
        else:
            can_join = False
        block.clear()

    # Preserve star list markers while removing emphasis and inline-code marks.
    plain = "\n".join(re.sub(r"^(\s*)\* ", r"\1- ", line) for line in answer.splitlines())
    for raw in plain.translate(str.maketrans("", "", "*_`")).splitlines():
        line = raw.strip()
        if _NOTICE_HEADING.match(line):
            flush()
            can_join = False
            notice_section = True
            continue
        if notice_section:
            if re.match(r"^(?:#{1,6}\s*)?(?:(?:next|upcoming|train)\s+)?departures\b.*:", line, re.I):
                notice_section = False
            else:
                continue
        item = _LIST_ITEM.match(raw)
        if block and raw[:1].isspace() and len(raw) - len(raw.lstrip()) > indent:
            block.append(raw)
            continue
        flush()
        if not line:
            continue
        if item:
            block.append(raw)
            indent = len(item.group(1))
            continue
        if "|" in line:
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            mapping = {}
            for index, cell in enumerate(cells):
                for field, pattern in {"destination": r"destination|^to$|route|^service$", "estimated": r"estim|^est\.?$",
                                       "scheduled": r"sched", "platform": r"platform|^plat\.?$"}.items():
                    if re.search(pattern, cell, re.I):
                        mapping[field] = index
            if "destination" in mapping and ("estimated" in mapping or "scheduled" in mapping):
                can_join = False
                headers = mapping
                continue
            if headers is not None and _times(line) and max(headers.values()) < len(cells):
                emit({"text": line, "destination": cells[headers["destination"]],
                                "estimated": _parts(cells[headers["estimated"]]) if "estimated" in headers else [],
                                "scheduled": _parts(cells[headers["scheduled"]]) if "scheduled" in headers else [],
                                "estimate_unavailable": "estimated" in headers and bool(re.fullmatch(
                                    r"(?:unavailable|not available)", cells[headers["estimated"]], re.I)),
                                "platform": [cells[headers["platform"]]] if "platform" in headers else []}, "table")
                continue
        if _service_heading_labels(line):
            emit({"text": line, "destination": line,
                  "estimated": _labelled_parts(line, "estimated"), "scheduled": _labelled_parts(line, "scheduled"),
                  "platform": re.findall(r"\b(?:platform|plat\.?)\s*[:#]?\s*(\w+)", line, re.I)}, "service_heading")
            continue
        if destination_roles and _DESTINATION_DETAIL.match(line):
            emit({"text": line, "destination": line, "estimated": [], "scheduled": [], "platform": []},
                 "destination_detail")
            continue
        if (destination_roles and re.search(r"→|->|\bfrom\b.+\bto\b", line, re.I)
                and not _times(line) and any(_mentions(line, name) for name in destinations)):
            emit({"text": line, "destination": line, "estimated": [], "scheduled": [], "platform": []},
                 "journey_heading")
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            estimated, scheduled = _labelled_parts(sentence, "estimated"), _labelled_parts(sentence, "scheduled")
            platform = re.findall(r"\b(?:platform|plat\.?)\s*[:#]?\s*(\w+)", sentence, re.I)
            named = any(_mentions(sentence, name) for name in destinations)
            platform_only = re.fullmatch(r"(?:platform|plat\.?)\s*[:#]?\s*\w+[.!]?", sentence, re.I)
            if (estimated or scheduled or _times(sentence) and (named or platform)
                    or platform and (named or platform_only)):
                emit({"text": sentence, "destination": sentence, "estimated": estimated,
                      "scheduled": scheduled, "platform": platform}, "prose")
            elif (destination_roles and can_join and records and re.match(
                    r"^(?:about \d+ minutes? (?:late|early)|slightly early|(?:the )?estimate (?:is close|matches))\b", sentence, re.I)):
                records[-1]["text"] += " " + sentence
            else:
                # Do not attach facts across unrelated prose or notice explanations.
                can_join = False
    flush()
    # Keep unsupported time-bearing list items: an extra service must not vanish
    # just because its time labels/platform syntax were not understood.
    for record in records:
        for key in ("_kind", "_names", "_identified", "_service_block"):
            del record[key]
    return records


def _local(timestamp):
    return datetime.fromisoformat(timestamp).astimezone(ZoneInfo("Australia/Melbourne"))


def _zone_minutes(zone):
    if zone in {"AEDT", "AEST", "UTC", "GMT", "Z"}:
        return {"AEDT": 660, "AEST": 600, "UTC": 0, "GMT": 0, "Z": 0}[zone]
    offset = re.fullmatch(r"(?:UTC|GMT)?([+-])(\d{2}):?(\d{2})", zone)
    if offset and int(offset[2]) < 24 and int(offset[3]) < 60:
        return (1 if offset[1] == "+" else -1) * (int(offset[2]) * 60 + int(offset[3]))
    return zone  # Unknown timezone syntax is reviewable, not silently discarded.


def _clock_matches(part, local):
    """Compare only precision actually stated; explicit seconds remain exact."""
    width = 8 if part["precision"] == "second" else 5
    return part["time"][:width] == local.strftime("%H:%M:%S")[:width]


def check_answer(spec, answer, *, known_destinations=()):
    """Compare independently authored public facts in the final answer, not the trace."""
    checks = []

    def add(name, expected, actual, evidence=None, *, understood=True):
        status = "verified" if expected == actual else ("factual_mismatch" if understood else "unrecognized_format")
        checks.append({"id": name, "expected": expected, "actual": actual,
                       "passed": status == "verified", "status": status, "evidence": evidence})

    answer = answer if isinstance(answer, str) else ""
    service_matches = []
    expected = spec["expected_facts"].get("departures", [])
    if "expected_answer" in spec:
        add("clarification_contract", spec["expected_answer"], answer, understood=False)
    elif expected:
        station = spec["expected_state_after"]["station_name"]
        add("boarding_station_mentioned", True, _mentions(answer, station), understood=False)
        use_time_identity = spec.get("answer_service_identity") == "destination_and_scheduled_time"
        aliases_by_run = spec.get("destination_expectations", {}).get("answer_destination_aliases", {}) if use_time_identity else {}
        aliases = {name for names in aliases_by_run.values() for name in names}
        destinations = set(known_destinations) | {row["destination_name"] for row in expected} | aliases
        records = _records(answer, destinations, destination_roles=spec.get("destination_presentation", False))
        complete = bool(records) and all(record["estimated"] and record["scheduled"] and record["platform"] for record in records)
        if use_time_identity:
            complete = bool(records) and all(record["scheduled"] and record["platform"] and (
                record["estimated"] or record.get("estimate_unavailable")
                or re.search(r"(?:estimate.*(?:unavailable|not available)|no (?:real.time )?estimate)", record["text"], re.I))
                for record in records)
        add("recognized_service_count", len(expected), len(records), understood=complete)
        for row in expected:
            prefix = f"answer.{row['run_ref']}"
            names = [row["destination_name"], *aliases_by_run.get(row["run_ref"], [])]
            matches = [record for record in records if any(_mentions(record["destination"], name) for name in names)]
            if use_time_identity and len(matches) > 1:
                scheduled = _local(row["scheduled_departure_utc"])
                matches = [record for record in matches if len(record["scheduled"]) == 1
                           and _clock_matches(record["scheduled"][0], scheduled)]
            add(prefix + ".unique_service_row", 1, len(matches), understood=complete)
            record = matches[0] if len(matches) == 1 else {}
            service_matches.append((row, record))
            evidence = record.get("text")
            for field in ("scheduled", "estimated"):
                timestamp = row[field + "_departure_utc"]
                if timestamp is not None:
                    local = _local(timestamp)
                    parts = record.get(field, [])
                    minute_only = len(parts) == 1 and parts[0]["precision"] == "minute"
                    width = 5 if minute_only else 8
                    add(prefix + "." + field + "_local", [local.strftime("%H:%M:%S")[:width]],
                        [part["time"][:width] for part in parts], evidence, understood=bool(parts) or (
                            use_time_identity and field == "estimated" and record.get("estimate_unavailable", False)))
                    for index, part in enumerate(parts):
                        if part["date"] is not None:
                            expected_date = local.strftime("%Y-%m-%d")
                            if part["date"].startswith('--'):
                                expected_date = '--' + local.strftime('-%m-%d')
                            add(prefix + f".{field}_date.{index}", expected_date, part["date"], evidence)
                        if part["weekday"] is not None:
                            add(prefix + f".{field}_weekday.{index}", local.strftime('%a').lower(), part["weekday"].lower(), evidence)
                        if part["zone"] is not None:
                            zone = _zone_minutes(part["zone"].upper())
                            add(prefix + f".{field}_timezone.{index}", int(local.utcoffset().total_seconds() / 60),
                                zone, evidence, understood=isinstance(zone, int))
                else:
                    add(prefix + ".no_invented_" + field, [], record.get(field, []), evidence)
                    add(prefix + ".estimate_unavailable_acknowledged", True,
                        bool(re.search(r"(?:estimate.*(?:unavailable|not available)|no (?:real.time )?estimate)", evidence or "", re.I)
                             or use_time_identity and record.get("estimate_unavailable")), evidence,
                        understood=bool(record) if use_time_identity else True)
            if row.get("platform_number") is not None:
                add(prefix + ".platform", [row["platform_number"]], record.get("platform", []), evidence,
                    understood=bool(record.get("platform")))
    else:
        add("nonempty_answer", True, bool(answer.strip()))
    if "destination_expectations" in spec:
        from evals.destination_checks import check_destination_wording
        checks.extend(check_destination_wording(spec, answer, service_matches=service_matches))
    status = ("factual_mismatch" if any(item["status"] == "factual_mismatch" for item in checks)
              else "unrecognized_format" if any(not item["passed"] for item in checks) else "verified")
    return {"passed": status == "verified", "status": status, "checks": checks,
            "scope": "Recognized final-answer facts at the precision actually stated (minute or second); unrecognized formats require review. This is not complete factual accuracy or grounding.",
            "manual_review_required": True}
