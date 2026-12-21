"""Conservative classification of Atmos attempts and their combined outcome."""

import re


_EXPLICIT_UNAVAILABLE = frozenset({"atmos_unavailable", "no_atmos_stream"})


def classify(reason):
    message = str(reason or "")[:4096].strip()
    statuses = [int(value) for value in re.findall(r"\bHTTP\s+([45][0-9]{2})\b", message, re.I)]
    status = 429 if 429 in statuses else statuses[-1] if statuses else None
    if status in {502, 503}:
        code = "temporary_gateway"
    elif status == 429:
        code = "rate_limited"
    elif status == 428 or re.search(r"\bVERIFY_REQUIRED\b", message, re.I):
        code = "verification"
    elif status == 404:
        code = "media_not_found" if re.search(r"\b(?:media|manifest|audio source)\b|/dl/", message, re.I) else "not_found"
    elif message.casefold() in _EXPLICIT_UNAVAILABLE:
        code = "confirmed_unavailable"
    else:
        code = "unknown"
        for pattern, category in (
            (r"supporter_required|supporter.*required|entitlement|subscription required|access_required", "access_required"),
            (r"verification paused|backoff|provider suspended", "suspended"),
            (r"verification|turnstile|cloudflare|captcha", "verification"),
            (r"authenticat|no session_handler|signed requests? (are )?unavailable|login required|session expired", "authentication"),
            (r"timeout|timed out", "timeout"),
            (r"download_failed|transfer failed|expired stream|APPLE_STILL_PREPARING", "delivery_failed"),
            (r"quality_unavailable|codec_unavailable|quality below requested|returned lower tier|did not report EAC3_JOC", "quality_unknown"),
            (r"no verified .*match|track not available|checkAvailability|invalid.url|url not recognized|publication.*match|riferimento individuale", "resolution"),
        ):
            if re.search(pattern, message, re.I):
                code = category
                break
        if code == "unknown" and status in {401, 403}:
            code = "authentication" if status == 401 else "access_required"
    return {"code": code, "http": status}


def aggregate(attempts, providers, *, single):
    by_provider = {attempt["provider"]: attempt for attempt in attempts}
    if single and providers and all(by_provider.get(provider, {}).get("confirmed") for provider in providers):
        code = "confirmed_unavailable"
    else:
        codes = {issue["code"] for attempt in attempts for issue in attempt["issues"]}
        # An explicit denial on just one provider is not a global denial.
        codes.discard("confirmed_unavailable")
        apple = by_provider.get("ext:apple-music", {})
        if single and apple.get("confirmed") and codes <= {"unknown", "not_found", "resolution"}:
            code = "apple_unavailable"
        else:
            code = next(iter(codes)) if len(codes) == 1 else "mixed" if codes else "unknown"
    return {"code": code, "attempts": attempts}
