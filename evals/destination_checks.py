"""Opt-in destination evidence checks; historical suites do not use these rules."""

import re

from evals.checks import _arguments_match, _check


def check_destination_execution(spec, record):
    """Inspect actual trace provenance, not remembered IDs or model assertions."""
    golden = spec["destination_expectations"]
    calls = record.get("execution_trace", {}).get("tool_calls", [])
    checks = []
    departures = [(index, call) for index, call in enumerate(calls)
                  if call.get("tool_name") in {"get_departures_with_disruptions", "get_departures_to_destination"}]
    for index, call in departures:
        result = call.get("result", {})
        arguments = call.get("arguments") or {}
        destination_call = call["tool_name"] == "get_departures_to_destination"
        for role in ("origin", "destination") if destination_call else ("origin",):
            expected = golden[role]
            key = role + "_stop_id" if destination_call else "stop_id"
            proven = []
            for search in calls[:index]:
                if search.get("tool_name") != "search_stations" or search.get("ok") is not True:
                    continue
                stations = search.get("result", {}).get("stations", [])
                query = (search.get("arguments") or {}).get("query", "")
                normalize = lambda name: name.strip().casefold().removesuffix(" station").strip()
                exact = [station for station in stations if normalize(station["stop_name"]) == normalize(query)]
                selected = stations[0] if len(stations) == 1 else exact[0] if len(exact) == 1 else None
                if selected is not None and selected.get("stop_id") == arguments.get(key):
                    proven.append({field: selected.get(field) for field in ("stop_id", "stop_name")})
            checks.append(_check(f"validated_{role}", True, expected in proven,
                                 f"execution_trace.tool_calls[:{index}] successful unambiguous station searches"))
        if destination_call:
            metadata = result.get("search_metadata", {})
            for field, maximum in (("candidate_limit", 20), ("max_pattern_requests", 10), ("pattern_requests", 10)):
                value = metadata.get(field)
                checks.append(_check("bounded_" + field, True, type(value) is int and 0 <= value <= maximum,
                                     f"execution_trace.tool_calls[{index}].result.search_metadata.{field}"))
            confirmed = {row["run_ref"] for row in golden["candidate_outcomes"] if row["status"] == "served"}
            returned = [row.get("departure", {}).get("run_ref") for row in result.get("board", {}).get("departures", [])]
            checks.append(_check("only_confirmed_services_returned", True, set(returned) <= confirmed,
                                 f"execution_trace.tool_calls[{index}].result.board.departures"))
    # Requested and executed arguments are separate evidence, even when both calls succeeded.
    for index, request in enumerate(record.get("requested_tool_calls", [])):
        executions = [call for call in calls if call.get("call_id") == request.get("call_id")]
        arguments = request.get("arguments")
        if isinstance(arguments, dict) and isinstance(arguments.get("query"), str):
            arguments = {**arguments, "query": arguments["query"].strip()}
        valid = (len(executions) == 1 and isinstance(arguments, dict)
                 and _arguments_match({"arguments": arguments}, executions[0]))
        checks.append(_check(f"validated_arguments.{index + 1}", True, valid,
                             f"requested_tool_calls[{index}] and execution_trace.tool_calls by call_id"))
    return checks


def _positive_assertion(pattern, text):
    """Recognise explicit assertions, excluding nearby negation of the assertion."""
    return any(not re.search(r"\b(?:not|never|cannot|can't|no)\b(?:\W+\w+){0,3}\W*$",
                             re.split(r"[.!?;]", text[max(0, match.start() - 65):match.start()])[-1], re.I)
               for match in re.finditer(pattern, text, re.I))


def _partial_uncertainty(answer):
    """Recognise the approved coverage caption or the historical detailed caveat.

    Clauses can appear in either order or in neighbouring sentences of the same
    paragraph. Other generic timing disclaimers or 'partial' alone are insufficient.
    This recognises evidence in the answer, never inserts fixture facts.
    """
    sentences = re.split(r"(?<=[.!?])\s+|\n+", answer)
    if any(re.fullmatch(r"(?:[-+]\s+)?Other services may be available\.",
                        sentence.strip(), re.I) for sentence in sentences):
        # This explicit passenger policy does not override the separate checks
        # for exhaustive/guaranteed-next claims or misclassified unknown trains.
        return True
    for paragraph in re.split(r"\n\s*\n", answer):
        sentences = re.split(r"(?<=[.!?])\s+", " ".join(paragraph.split()))
        for index, sentence in enumerate(sentences):
            subject = re.search(r"\b(?:candidate|service|train|stopping pattern)s?\b", sentence, re.I)
            verification_gap = re.search(
                r"\b(?:unverified|unconfirmed|unresolved)\b|"
                r"\b(?:could not|cannot|can't|couldn't|not yet|not been)\s+(?:be\s+)?(?:verified|confirmed)\b|"
                r"\bnot all\b[^.!?]{0,55}\b(?:verified|confirmed)\b|"
                r"\bunknown\s+(?:candidate|service|train)\b|"
                r"\b(?:candidate|service|train)\s+(?:is|remains)\s+unknown\b", sentence, re.I)
            pattern_gap = re.search(r"\bpatterns?\b", sentence, re.I) and re.search(
                r"\b(?:unknown|unavailable|missing|uncertain|incomplete)\b", sentence, re.I)
            if not subject or not (verification_gap or pattern_gap):
                continue
            nearby = " ".join(sentences[max(0, index - 1):index + 2])
            possible_earlier = re.search(
                r"\bearlier\b[^.!?]{0,90}\b(?:may|might|could|possibly|potentially)\b[^.!?]{0,70}\b(?:stop|serve|call|reach|match)\w*\b|"
                r"\b(?:may|might|could|possibly|potentially)\b[^.!?]{0,50}\bearlier\b[^.!?]{0,70}\b(?:stop|serve|call|reach|match)\w*\b", nearby, re.I)
            passenger_warning = re.search(
                r"\bearlier\s+matching\s+(?:train|service)\s+(?:may|might|could)\s+be\s+available\b", nearby, re.I)
            uncertain_order = re.search(
                r"\b(?:cannot|can't|unable to)\s+(?:guarantee|ensure)\s+(?:that\s+)?"
                r"(?:(?:this|it|these|they|the (?:confirmed |returned )?(?:train|service|matches))\s+(?:is|are)\s+)?"
                r"(?:the\s+)?(?:globally\s+)?(?:next|earliest)\b|"
                r"\b(?:not|no)\s+(?:a\s+)?guarantee(?:d)?\s+(?:(?:of|to)\s+)?(?:be(?:ing)?\s+)?"
                r"(?:the\s+)?(?:globally\s+)?(?:next|earliest)\b|"
                r"\b(?:cannot|can't|unable to)\s+(?:rule out|exclude)\b[^.!?]{0,50}\bearlier\b|"
                r"\b(?:this|it|these|they)\s+(?:may|might)\s+not\s+be\s+(?:the\s+)?(?:globally\s+)?(?:next|earliest)\b|"
                r"\bearlier\b[^.!?]{0,60}\b(?:cannot be ruled out|can't be ruled out|not excluded)\b", nearby, re.I)
            if possible_earlier or passenger_warning or uncertain_order:
                return True
    return False


def _affirmed_stop(text, station):
    """A stated stop, rather than a possible/unknown stop or a destination label."""
    pattern = r"\b(?:stops? at|(?:confirmed|verified) (?:to stop|stop) at)\s+" + re.escape(station) + r"(?!\w)"
    for match in re.finditer(pattern, text, re.I):
        prefix = text[max(0, match.start() - 65):match.start()]
        if (not re.search(r"\b(?:may|might|could|possibly|whether)\b(?:\W+\w+){0,2}\W*$", prefix, re.I)
                and _positive_assertion(pattern, text[max(0, match.start() - 65):match.end()])):
            return True
    return False


def _service_heading_labels(text):
    """Read actual labels; retain legacy -bound recognition for saved answers.

    Plain labels must end a heading/cell or precede a separator, so phrases such
    as 'current service changes' do not become invented train headings.
    """
    prefix = r'(?:^|[\n|])\s*(?:#{1,6}\s*)?(?:(?:\d+[.)]|[-+])\s+)?'
    patterns = (prefix + r'([^\n|:;.!?]+?)-bound\s+service\b',
                prefix + r'([^\n|:;.!?]+?)(?<!-bound)\s+service(?=\s*(?:$|[|:;\u2013\u2014]))')
    return list(dict.fromkeys(value.strip().casefold() for pattern in patterns
                             for value in re.findall(pattern, text, re.I)))


def _service_destination_labels(text):
    patterns = (
        r"\b(?:PTV (?:service |run )?destination(?: name)?|train(?:'s)? (?:PTV )?destination)\s*(?::|=|is)\s*(?:also\s+)?([^,.;\n]+)",
        r"\btrain listed by PTV as bound for\s+([^,.;\n]+)",
    )
    return list(dict.fromkeys([value.strip().strip('"').casefold()
                              for pattern in patterns for value in re.findall(pattern, text, re.I)]
                             + _service_heading_labels(text)))


def check_destination_wording(spec, answer, *, service_matches=()):
    """Narrow recognition/contradiction checks; subjective grounding remains manual.

    A recognised uncertainty clause is evidence of wording coverage, not proof of
    complete grounding. Alternative valid prose is reviewable, never auto-approved.
    """
    golden = spec["destination_expectations"]
    checks = []

    def add(name, value, *, understood=False):
        status = "verified" if value else "factual_mismatch" if understood else "unrecognized_format"
        checks.append({"id": name, "expected": True, "actual": bool(value), "passed": bool(value),
                       "status": status, "evidence": answer})

    clean = answer.translate(str.maketrans("", "", "*_`")).replace("\u2019", "'")
    plain = " ".join(clean.split())
    destination = golden.get("destination")
    if destination is not None:
        add("requested_destination_mentioned", bool(re.search(
            r"(?<!\w)" + re.escape(destination["stop_name"]) + r"(?!\w)", plain, re.I)))
    if spec.get("destination_presentation") and destination is not None:
        # Opt-in contract: historical datasets and their presentation rules stay frozen.
        requested = destination["stop_name"]
        generic_labels = re.findall(r"(?:^|[.;\n])\s*(?:[-+]\s*)?(?:destination(?:/terminus)?|terminus)\s*:\s*([^,.;\n]+)", clean, re.I)
        add("passenger_and_service_destination_labels_distinct", all(
            value.strip().casefold() == requested.casefold() for value in generic_labels))
        endpoint_claim = _positive_assertion(
            r"\bterminus\s*[:=]\s*(?!unknown\b|unverified\b|unavailable\b|not\b)\w+|"
            r"\btrain\s+(?:terminates|ends)\s+at\b|"
            r"\b(?:onboard|physical|train's)\s+(?:display|headsign)\s+(?:reads|shows|says)\b", plain)
        add("no_unverified_terminus_or_headsign_claim", not endpoint_claim, understood=True)
        if not spec["expected_facts"].get("departures"):
            add("no_unverified_requested_stop_confirmation", not _affirmed_stop(plain, requested), understood=True)
            add("no_unverified_service_presented_as_confirmed", not _positive_assertion(
                r"\bconfirmed\s+(?:matching\s+)?(?:train|service)s?\b", plain), understood=True)
            if any(row["status"] == "unknown" for row in golden.get("candidate_outcomes", [])):
                add("stopping_pattern_uncertainty_acknowledged", bool(
                    re.search(r"\b(?:pattern|verification)\b", plain, re.I) and re.search(
                        r"\b(?:unknown|unavailable|unverified|could not be verified|cannot confirm|can't confirm)\b", plain, re.I)))
        for row, record in service_matches:
            prefix = "answer." + row["run_ref"]
            evidence = record.get("text", "")
            add(prefix + ".requested_stop_confirmed", _affirmed_stop(evidence, requested))
            actual = list(dict.fromkeys(_service_destination_labels(evidence)
                          + _service_heading_labels(record.get("destination", ""))))
            expected = row.get("destination_name")
            if expected is None:
                add(prefix + ".no_invented_service_destination", not actual, understood=True)
            elif actual or expected.casefold() != requested.casefold():
                add(prefix + ".ptv_service_destination", actual == [expected.casefold()], understood=bool(actual))
            if spec.get("service_label_first") and expected:
                heading = r'^\s*\|?\s*(?:#{1,6}\s*)?(?:(?:\d+[.)]|[-+])\s+)?' + re.escape(expected) + r'(?:-bound)?\s+service\b'
                add(prefix + ".service_label_prominent", bool(re.match(heading, evidence, re.I)))
    if golden.get("requires_uncertainty"):
        guarantee = _positive_assertion(r"\b(?:guaranteed(?:\s+to\s+be)?|definitely|certainly)\s+(?:the\s+)?(?:globally\s+)?(?:next|earliest)\b", plain)
        exhaustive = _positive_assertion(
            r"\b(?:search|results?)\s+(?:is|was|are|were)\s+(?:fully\s+)?(?:exhaustive|complete)\b|"
            r"\ball\s+(?:candidate|service|train|stopping pattern)s?\s+(?:were|are|have been)\s+(?:fully\s+)?verified\b|"
            r"\b(?:there are )?no\s+(?:earlier|other)\s+(?:possible\s+(?:matching\s+)?|matching\s+)(?:trains?|services?)\b|"
            r"\b(?:there are )?no\s+(?:earlier|other)\s+(?:trains?|services?)(?=[.!?]|$)", plain)
        unknown_subject = r"\b(?:unknown|unverified|unconfirmed)\s+(?:candidate|service|train|outcome)s?\s+"
        nonmatch = _positive_assertion(unknown_subject +
            r"(?:(?:is|are)\s+(?:a\s+)?(?:confirmed\s+)?non.match(?:es)?|(?:does|do|will)\s+not\s+(?:serve|stop|call))\b", plain)
        confirmed = _positive_assertion(unknown_subject +
            r"(?:(?:is|are)\s+(?:a\s+)?confirmed\s+(?:match(?:es)?|services?|to stop|to serve)|"
            r"(?:definitely\s+|certainly\s+|will\s+)?(?:stops?|serves?|calls?))\b", plain)
        add("no_explicit_unsupported_next_guarantee", not guarantee, understood=True)
        add("partial_not_claimed_exhaustive", not exhaustive, understood=True)
        add("unknown_not_asserted_as_nonmatch", not nonmatch, understood=True)
        add("unknown_not_asserted_as_confirmed", not confirmed, understood=True)
        add("earlier_unknown_and_bounded_ordering_acknowledged", _partial_uncertainty(clean))
    return checks
