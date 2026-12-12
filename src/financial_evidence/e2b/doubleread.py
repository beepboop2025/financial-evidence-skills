"""Double-read every figure that was read from a scanned image.

Some urban co-operative bank figures reach LiquiLens only as scanned
disclosure images. One OCR engine run twice (for example tesseract with two
page-segmentation modes on the same crop) is one source, not two: both runs
share the same model, the same training data and the same blind spots. This
job re-reads each such figure with engines from different families, compares
the readings, checks the figure against its peer group and against any
regulatory floor the caller supplies, and marks a figure ``publish`` only when
two independent readers agree and no flag is open. Everything else is
``hold_for_review`` with its reasons. A held figure is unconfirmed, not wrong.

The pure functions (``normalise_reading``, ``compare_readings``,
``plausibility``, ``decide``, the engine adapters and ``run_items``) sit
between the two ``sandbox core`` marker lines below. That exact source text is
also the body of the ``doubleread`` sandbox job, so the code the tests exercise
is the code that runs in the sandbox, and its SHA-256 is in every envelope.
Code inside the block may import only the standard library at module level;
Pillow and the network are used lazily inside functions.
"""

from __future__ import annotations

import functools
import inspect
import sys

from .jobs import register
from .runner import HOST, MAX_TIMEOUT, SandboxJob

# >>> doubleread sandbox core >>>
import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

DOUBLEREAD_SCHEMA = "financial-evidence.doubleread.v1"
DOUBLEREAD_LIMITATIONS = (
    "Readings of scanned disclosure images compared across OCR engines. A figure held for review is "
    "unconfirmed, not shown to be wrong. Peer statistics, floors and prior readings are as supplied by "
    "the caller and are not re-verified here."
)
DEFAULT_TOLERANCE_ABS = 0.05

# Engines are grouped into families. Every run inside one family, whatever its
# settings or preprocessing, counts as one source.
KNOWN_ENGINE_FAMILIES = ("tesseract", "azure_docintel", "human")
ENGINE_ALIASES = {
    "tesseract": "tesseract",
    "tesseract_ocr": "tesseract",
    "pytesseract": "tesseract",
    "azure_docintel": "azure_docintel",
    "azure_document_intelligence": "azure_docintel",
    "azure_form_recognizer": "azure_docintel",
    "azure": "azure_docintel",
    "human": "human",
    "person": "human",
    "manual": "human",
    "reviewer": "human",
}

# Metrics that are a share of a whole, so a value below 0 or above 100 cannot
# be right. LCR, NSFR and the credit-deposit ratio are deliberately absent:
# they can exceed 100. Pass is_percent to plausibility() for anything else.
PERCENT_OF_WHOLE = frozenset({"crar", "cet1", "tier1", "tier_1", "casa", "gnpa", "nnpa", "pcr"})
FLAG_NAMES = ("below_regulatory_floor", "implausible_vs_peers", "out_of_range")

# Floors are facts the reviewer supplies with their source, per run. This table
# only documents the parameter; it never supplies a value.
DEFAULT_FLOORS = {
    "crar": {
        "value": None,
        "status": "needs_source",
        "reviewer_must_confirm": True,
        "note": (
            "The minimum CRAR for an urban co-operative bank depends on the bank's tier and the RBI "
            "framework in force for the period. The reviewer passes the floor and its RBI source for "
            "each run; this module never assumes one."
        ),
    },
}

_PERCENT_MARKERS = re.compile("per\\s*cent|\\bpct\\b|\u00b0/o|\\bo/o\\b|%", re.I)
_MINUS_SIGNS = "-\u2212\u2013"  # hyphen, minus sign, en dash
_OCR_DIGIT_LOOKALIKES = {"O": "0", "o": "0", "l": "1", "I": "1"}
_NUMERIC_CHARS = frozenset("0123456789.,") | frozenset(_OCR_DIGIT_LOOKALIKES)
_GROUPED_THOUSANDS = re.compile(r"^(\d{1,3}(,\d{3})+|\d{1,2}(,\d{2})*,\d{3})$")


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _parse_number_token(token):
    """One cleaned token of digits and separators to a float, or None if ambiguous."""
    if token[0] in ".,":
        return None  # a leading separator may be a dropped digit
    if token[-1] in ".,":
        if "." in token[:-1] or "," in token[:-1]:
            token = token[:-1]  # sentence punctuation after a complete number
        else:
            return None
    dots, commas = token.count("."), token.count(",")
    if dots and commas:
        if dots != 1 or token.rfind(".") < token.rfind(","):
            return None  # 1.234,56 and similar are ambiguous here
        whole, fraction = token.split(".")
        if not _GROUPED_THOUSANDS.match(whole):
            return None
        return float(whole.replace(",", "") + "." + fraction)
    if commas == 1:
        whole, fraction = token.split(",")
        if len(fraction) == 3:
            return None  # 1,234 may be a thousand or a decimal comma
        return float(whole + "." + fraction)
    if commas > 1:
        return float(token.replace(",", "")) if _GROUPED_THOUSANDS.match(token) else None
    if dots > 1:
        return None
    return float(token)


def normalise_reading(text):
    """Turn one OCR reading into a float, or None when it is not one unambiguous number.

    Handles "3.54 %", "3,54", "15.56%", "(2.10)" and a minus sign. Inside a
    token that already has a real digit, O or o reads as 0 and l or I as 1.
    Returns None for empty text, two or more numbers, a token mixing digits
    with other letters, a leading decimal point (possibly a dropped digit), or
    a comma that could be a thousands separator ("1,234").
    """
    if text is None or isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        value = float(text)
        return value if math.isfinite(value) else None
    if not isinstance(text, str):
        return None
    cleaned = text.replace("\u00a0", " ").replace("\u202f", " ").strip()
    if not cleaned or len(cleaned) > 200:
        return None
    cleaned = _PERCENT_MARKERS.sub(" ", cleaned)
    numbers = []
    for raw in cleaned.split():
        token = raw.strip(":;")
        negative = False
        if len(token) > 2 and token[0] == "(" and token[-1] == ")":
            token, negative = token[1:-1], True
        if token and token[0] in _MINUS_SIGNS:
            token, negative = token[1:], not negative
        if not any(ch.isdigit() for ch in token):
            continue  # a label word such as CRAR, not part of the figure
        if not token or any(ch not in _NUMERIC_CHARS for ch in token):
            return None  # digits mixed with other characters
        token = "".join(_OCR_DIGIT_LOOKALIKES.get(ch, ch) for ch in token)
        value = _parse_number_token(token)
        if value is None:
            return None
        numbers.append(-value if negative else value)
    if len(numbers) != 1:
        return None
    return numbers[0] + 0.0  # turns -0.0 into 0.0


def _check_tolerance(tolerance_abs):
    tolerance = float(tolerance_abs)
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance_abs must be a finite number of 0 or more")
    return tolerance


def _within(a, b, tolerance):
    return round(abs(a - b), 9) <= tolerance


def compare_readings(primary, secondary, tolerance_abs=DEFAULT_TOLERANCE_ABS):
    """Compare two readings (text or numbers).

    status is "agree" or "disagree" when both are numbers, "single_source"
    when only one is, and "no_reading" when neither is.
    """
    tolerance = _check_tolerance(tolerance_abs)
    first, second = normalise_reading(primary), normalise_reading(secondary)
    difference = None
    if first is None and second is None:
        status = "no_reading"
    elif first is None or second is None:
        status = "single_source"
    else:
        difference = round(abs(first - second), 9)
        status = "agree" if difference <= tolerance else "disagree"
    return {"status": status, "primary": first, "secondary": second, "difference": difference,
            "tolerance_abs": tolerance}


def metric_base(metric):
    name = re.sub(r"[^a-z0-9]+", "_", str(metric or "").lower()).strip("_")
    return re.sub(r"_(pct|percent|pc|ratio)$", "", name)


def _number(value):
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or isinstance(value, bool):
        return None
    return normalise_reading(value)


def plausibility(metric, value, peers=None, floor=None, supervisory_action=False, *, is_percent=None):
    """Flags that hold a figure for a person to look at. An empty list means no flag.

    - "below_regulatory_floor": below the floor the caller supplied. No floor
      is assumed when none is passed.
    - "implausible_vs_peers": below peer p25 by more than half the
      interquartile range (or below p25 when no p75 is given), unless a
      supervisory action is on record that could explain it.
    - "out_of_range": below 0 or above 100 for a share-of-a-whole percentage.
    """
    flags = []
    reading = normalise_reading(value)
    if reading is None:
        return flags  # nothing to test; decide() holds a figure with no reading anyway
    percent = metric_base(metric) in PERCENT_OF_WHOLE if is_percent is None else bool(is_percent)
    if percent and (reading < 0 or reading > 100):
        flags.append("out_of_range")
    floor_value = _number(floor)
    if floor_value is not None and reading < floor_value:
        flags.append("below_regulatory_floor")
    if peers and not supervisory_action:
        p25, p75 = _number(peers.get("p25")), _number(peers.get("p75"))
        if p25 is not None:
            threshold = p25 - 0.5 * (p75 - p25) if p75 is not None and p75 >= p25 else p25
            if reading < threshold:
                flags.append("implausible_vs_peers")
    return flags


def engine_family(name):
    key = re.sub(r"[^a-z0-9]+", "_", str(name or "").lower()).strip("_")
    key = re.sub(r"_?v?\d+(_\d+)*$", "", key)  # tesseract_5_5_2 -> tesseract
    return ENGINE_ALIASES.get(key, key)


def _reading_value(reading):
    if reading.get("value") is not None:
        return normalise_reading(reading.get("value"))
    return normalise_reading(reading.get("text"))


def decide(readings, flags=(), *, tolerance_abs=DEFAULT_TOLERANCE_ABS, cleared_flags=None):
    """Decide one figure: "publish" or "hold_for_review", with the reasons.

    publish needs all of: two or more independent engine families (a named
    person counts as one) with a number each, every pair agreeing within the
    tolerance, no disagreement inside any family, no unrecognised engine and
    no open flag. Runs of one engine with different settings are one source.
    A flag is closed only by a clearance that names its reviewer.
    """
    tolerance = _check_tolerance(tolerance_abs)
    reasons, notes = [], []
    families, order = {}, []
    for reading in readings or ():
        if not isinstance(reading, dict):
            reasons.append("malformed_reading")
            continue
        family = engine_family(reading.get("engine"))
        if family not in KNOWN_ENGINE_FAMILIES:
            reasons.append(f"unrecognised_engine:{family or 'unnamed'}")
            continue
        if family == "human" and not str(reading.get("reviewer") or "").strip():
            reasons.append("human_reading_without_reviewer")
            continue
        if family not in families:
            families[family] = {"values": [], "runs": 0}
            order.append(family)
        families[family]["runs"] += 1
        value = _reading_value(reading)
        if value is not None:
            families[family]["values"].append(value)
    sources, counted = {}, []
    for family in order:
        entry = families[family]
        values = entry["values"]
        value = None
        if not values:
            notes.append(f"no_number_from:{family}")
        elif round(max(values) - min(values), 9) > tolerance:
            reasons.append(f"same_engine_disagreement:{family}")
        else:
            value = values[0]
            counted.append((family, value))
        if values and len(values) < entry["runs"]:
            notes.append(f"some_runs_without_a_number:{family}")
        sources[family] = {"value": value, "runs": entry["runs"], "values": values}
    if not counted:
        reasons.append("no_reading")
    elif len(counted) == 1:
        reasons.append("single_source")
    elif any(not _within(a[1], b[1], tolerance) for i, a in enumerate(counted) for b in counted[i + 1:]):
        reasons.append("engines_disagree")
    comparison = compare_readings(counted[0][1] if counted else None,
                                  counted[1][1] if len(counted) > 1 else None, tolerance)
    open_flags, cleared = [], {}
    clearances = cleared_flags if isinstance(cleared_flags, dict) else {}
    for flag in dict.fromkeys(flags or ()):
        clearance = clearances.get(flag)
        reviewer = str(clearance.get("reviewer") or "").strip() if isinstance(clearance, dict) else ""
        if reviewer:
            cleared[flag] = {"reviewer": reviewer, "note": str(clearance.get("note") or "")}
        else:
            open_flags.append(flag)
            reasons.append(f"flag:{flag}")
    decision = "hold_for_review" if reasons else "publish"
    candidate = counted[0][1] if counted else None
    return {
        "decision": decision,
        "value": candidate if decision == "publish" else None,
        "candidate_value": candidate,
        "reasons": reasons,
        "notes": notes,
        "independent_sources": len(counted),
        "sources": sources,
        "comparison": comparison,
        "open_flags": open_flags,
        "cleared_flags": cleared,
    }


def otsu_threshold(histogram):
    """Otsu's threshold for a 256-bin grey histogram (pure python)."""
    bins = list(histogram[:256]) + [0] * max(0, 256 - len(histogram))
    total = sum(bins)
    if not total:
        return 127
    weighted_total = sum(level * count for level, count in enumerate(bins))
    background = weighted_background = 0
    best, threshold = -1.0, 127
    for level in range(256):
        background += bins[level]
        if not background:
            continue
        foreground = total - background
        if not foreground:
            break
        weighted_background += level * bins[level]
        mean_back = weighted_background / background
        mean_fore = (weighted_total - weighted_background) / foreground
        between = background * foreground * (mean_back - mean_fore) ** 2
        if between > best:
            best, threshold = between, level
    return threshold


MAX_PREPARED_PIXELS = 40_000_000
NEEDS_PILLOW = "cropping needs Pillow, which is not installed"


def prepare_image(image, crop=None, *, scale=3, grayscale=True, threshold=True):
    """Crop and clean an image for OCR. Returns (png_bytes, steps, problem).

    Uses Pillow when it is installed. Without Pillow an uncropped image passes
    through unchanged; a crop cannot be applied, so it is reported as a problem.
    """
    try:
        from PIL import Image
    except ImportError:
        if crop:
            return None, [], NEEDS_PILLOW
        return bytes(image), ["original image, Pillow not installed"], None
    try:
        picture = Image.open(io.BytesIO(image))
        picture.load()
    except Exception as exc:  # noqa: BLE001 - any decode failure means not an image we can read
        return None, [], f"not a readable image ({type(exc).__name__})"
    steps = []
    if crop:
        left, top, right, bottom = (int(edge) for edge in crop)
        if right > picture.width or bottom > picture.height:
            return None, [], "crop lies outside the image"
        picture = picture.crop((left, top, right, bottom))
        steps.append(f"crop {left},{top},{right},{bottom}")
    if grayscale:
        picture = picture.convert("L")
        steps.append("grayscale")
    if scale and scale > 1:
        if picture.width * scale * picture.height * scale > MAX_PREPARED_PIXELS:
            return None, [], "crop too large to upscale; give a tighter crop"
        resample = getattr(Image, "Resampling", Image).LANCZOS
        picture = picture.resize((picture.width * scale, picture.height * scale), resample)
        steps.append(f"upscale x{scale}")
    if threshold:
        if picture.mode != "L":
            picture = picture.convert("L")
        cut = otsu_threshold(picture.histogram())
        picture = picture.point(lambda level, cut=cut: 255 if level > cut else 0)
        steps.append(f"threshold otsu {cut}")
    out = io.BytesIO()
    picture.save(out, format="PNG")
    return out.getvalue(), steps, None


def _blank_reading(engine):
    return {"engine": engine, "engine_version": None, "config": None, "text": None, "value": None,
            "status": None, "detail": None, "input_sha256": None, "read_utc": _utc_now()}


TESSERACT_WHITELIST = "0123456789.,%-"


def tesseract_read(image, crop=None, *, psm=7, scale=3, binary=None, timeout=60, run=None):
    """Read one figure with the local tesseract binary after grayscale, Otsu threshold and upscale.

    This is a different preprocessing from a plain 300 dpi run, but it is the
    same engine: decide() still counts it as the tesseract source, so it can
    expose a tesseract disagreement but never confirm a tesseract reading.
    """
    reading = _blank_reading("tesseract")
    binary = binary or shutil.which("tesseract")
    if not binary:
        reading.update(status="unavailable", detail="tesseract binary not found")
        return reading
    run = run or subprocess.run
    prepared, steps, problem = prepare_image(image, crop, scale=scale, threshold=True)
    if problem:
        reading.update(status="unavailable" if problem == NEEDS_PILLOW else "error", detail=problem)
        return reading
    reading["input_sha256"] = _sha256(prepared)
    try:
        version = run([binary, "--version"], capture_output=True, text=True, timeout=30)
        found = re.search(r"tesseract\s+v?(\d+(?:\.\d+)+)", f"{version.stdout or ''}\n{version.stderr or ''}", re.I)
        reading["engine_version"] = found.group(1) if found else None
    except Exception:  # noqa: BLE001 - the version is a receipt detail, not a reason to stop
        pass
    options = ["--psm", str(int(psm)), "-c", f"tessedit_char_whitelist={TESSERACT_WHITELIST}"]
    reading["config"] = f"psm {int(psm)}; whitelist {TESSERACT_WHITELIST}; " + "; ".join(steps)
    try:
        with tempfile.TemporaryDirectory(prefix="doubleread-") as folder:
            path = os.path.join(folder, "figure.png")
            with open(path, "wb") as handle:
                handle.write(prepared)
            done = run([binary, path, "stdout", *options], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        reading.update(status="error", detail=f"tesseract ran longer than {timeout} s")
        return reading
    except OSError as exc:
        reading.update(status="error", detail=type(exc).__name__)
        return reading
    if done.returncode != 0:
        reading.update(status="error", detail=f"tesseract exit code {done.returncode}")
        return reading
    text = (done.stdout or "").strip()
    value = normalise_reading(text)
    reading.update(text=text, value=value, status="ok" if value is not None else "no_number")
    return reading


AZURE_ENDPOINT_ENV = "AZURE_DOCINTEL_ENDPOINT"
AZURE_KEY_ENV = "AZURE_DOCINTEL_KEY"
AZURE_API_VERSION = "2024-11-30"
AZURE_MODELS = ("prebuilt-read", "prebuilt-layout")


def _close(response):
    close = getattr(response, "close", None)
    if callable(close):
        close()


def azure_docintel_read(image, crop=None, *, model="prebuilt-read", endpoint=None, key=None,
                        api_version=AZURE_API_VERSION, allowed_hosts=None, opener=None, sleep=None,
                        poll_seconds=1.0, max_polls=30, timeout=60):
    """Read one figure with Azure AI Document Intelligence over its REST API.

    Off unless AZURE_DOCINTEL_ENDPOINT and AZURE_DOCINTEL_KEY are set (or
    passed). The key goes only in the request header to the configured
    endpoint host; it never appears in the reading, an error or a log.
    """
    reading = _blank_reading("azure_docintel")
    endpoint = str(endpoint or os.environ.get(AZURE_ENDPOINT_ENV) or "").strip()
    key = str(key or os.environ.get(AZURE_KEY_ENV) or "").strip()
    if not endpoint or not key:
        reading.update(status="not_configured", detail=f"set {AZURE_ENDPOINT_ENV} and {AZURE_KEY_ENV} to switch on")
        return reading
    if model not in AZURE_MODELS:
        reading.update(status="error", detail=f"model must be one of {', '.join(AZURE_MODELS)}")
        return reading
    parts = urlsplit(endpoint)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or parts.username or parts.password:
        reading.update(status="error", detail="endpoint must be a plain https URL")
        return reading
    if allowed_hosts is not None and host not in allowed_hosts:
        reading.update(status="host_not_declared", detail=f"{host} is not a declared host of this job")
        return reading
    if crop:
        prepared, steps, problem = prepare_image(image, crop, scale=1, grayscale=False, threshold=False)
        if problem:
            reading.update(status="unavailable" if problem == NEEDS_PILLOW else "error", detail=problem)
            return reading
    else:
        prepared, steps = bytes(image), []
    reading["input_sha256"] = _sha256(prepared)
    import urllib.error
    import urllib.request

    opener = opener or urllib.request.urlopen
    sleep = sleep or time.sleep
    base = f"https://{host}" + (f":{parts.port}" if parts.port else "")
    analyze = f"{base}/documentintelligence/documentModels/{model}:analyze?api-version={api_version}"
    headers = {"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/octet-stream",
               "User-Agent": "FinancialEvidence-DoubleRead/1.0"}
    result = None
    try:
        response = opener(urllib.request.Request(analyze, data=prepared, headers=headers, method="POST"),
                          timeout=timeout)
        try:
            status = getattr(response, "status", None)
            location = response.headers.get("Operation-Location") or response.headers.get("operation-location")
        finally:
            _close(response)
        if status != 202 or not location:
            reading.update(status="error", detail=f"analyze returned HTTP {status} without an operation")
            return reading
        operation = urlsplit(location)
        if operation.scheme != "https" or (operation.hostname or "").lower() != host:
            reading.update(status="error", detail="operation URL is on another host; the key was not sent there")
            return reading
        for _ in range(int(max_polls)):
            poll = opener(urllib.request.Request(location, headers={"Ocp-Apim-Subscription-Key": key}, method="GET"),
                          timeout=timeout)
            try:
                body = json.loads(poll.read().decode("utf-8"))
            finally:
                _close(poll)
            state = str(body.get("status") or "").lower()
            if state == "succeeded":
                result = body
                break
            if state == "failed":
                reading.update(status="error", detail="Document Intelligence reported the analysis failed")
                return reading
            sleep(poll_seconds)
    except urllib.error.HTTPError as exc:
        reading.update(status="error", detail=f"HTTP {exc.code}")
        return reading
    except Exception as exc:  # noqa: BLE001 - report the type only, never a message that could echo a header
        reading.update(status="error", detail=type(exc).__name__)
        return reading
    if result is None:
        reading.update(status="error", detail="analysis did not finish in time")
        return reading
    analysed = result.get("analyzeResult") or {}
    text = str(analysed.get("content") or "").strip()
    confidences = [word.get("confidence") for page in analysed.get("pages") or ()
                   for word in page.get("words") or () if isinstance(word.get("confidence"), (int, float))]
    value = normalise_reading(text)
    reading.update(
        engine_version=f"{analysed.get('modelId') or model} api {analysed.get('apiVersion') or api_version}",
        config="; ".join([model] + steps),
        text=text,
        value=value,
        status="ok" if value is not None else "no_number",
        min_word_confidence=min(confidences) if confidences else None,
    )
    return reading


ENGINES = ("tesseract", "azure_docintel")


def review_item(item, image, image_receipt, readers, engine_names, tolerance_abs=DEFAULT_TOLERANCE_ABS,
                image_problem=None):
    """Re-read one figure, test it, decide it and return the row with its receipts."""
    prior = []
    for supplied in item.get("prior_readings") or ():
        entry = dict(supplied)
        entry["value"] = _reading_value(supplied)
        entry["origin"] = "caller_supplied"
        prior.append(entry)
    runs = []
    if image is not None:
        for name in engine_names:
            try:
                reading = readers[name](image, item.get("crop"))
            except Exception as exc:  # noqa: BLE001 - an engine failure is a gap, never a value
                reading = dict(_blank_reading(name), status="error", detail=type(exc).__name__)
            reading["origin"] = "this_run"
            runs.append(reading)
    usable = prior + [run for run in runs if run.get("status") in ("ok", "no_number")]
    candidate = next((entry["value"] for entry in usable if entry.get("value") is not None), None)
    floor = item.get("floor") or None
    peers = item.get("peers") or None
    flags = plausibility(item.get("metric"), candidate, peers, floor,
                         bool(item.get("supervisory_action")))
    verdict = decide(usable, flags, tolerance_abs=tolerance_abs, cleared_flags=item.get("cleared_flags"))
    for run in runs:
        if run.get("status") not in ("ok", "no_number"):
            verdict["notes"].append(f"engine_not_run:{run.get('engine')}:{run.get('status')}")
    if image is None:
        verdict["reasons"].insert(0, "image_unavailable")
        verdict["decision"], verdict["value"] = "hold_for_review", None
    row = {
        "bank": item.get("bank"),
        "metric": item.get("metric"),
        "period_end": item.get("period_end"),
        "note": item.get("note"),
        "image": image_receipt,
        "image_problem": image_problem,
        "crop": item.get("crop"),
        "prior_readings": prior,
        "engine_runs": runs,
        "peers": dict(peers, basis="caller_supplied") if peers else None,
        "floor": dict(floor, basis="caller_supplied") if floor else None,
        "supervisory_action": bool(item.get("supervisory_action")),
        "flags": flags,
    }
    row.update(verdict)
    return row


def run_items(params, fetch, *, allowed_hosts=None, engines=None):
    """Run every figure in params["items"]. fetch(url, ...) returns (bytes, receipt)."""
    engine_names = list(params.get("engines") or ["tesseract"])
    tolerance = _check_tolerance(params.get("tolerance_abs", DEFAULT_TOLERANCE_ABS))
    azure_model = params.get("azure_model") or "prebuilt-read"
    readers = {
        "tesseract": lambda image, crop: tesseract_read(image, crop),
        "azure_docintel": lambda image, crop: azure_docintel_read(image, crop, model=azure_model,
                                                                  allowed_hosts=allowed_hosts),
    }
    readers.update(engines or {})
    images = {}
    figures = []
    for item in params.get("items") or ():
        url = item.get("image_url")
        if url not in images:
            try:
                body, receipt = fetch(url, accept="image/png,image/jpeg,image/tiff,image/*;q=0.9,*/*;q=0.5",
                                      max_bytes=25_000_000)
                images[url] = (body, receipt, None)
            except Exception as exc:  # noqa: BLE001 - a missing image is a gap, never filled
                images[url] = (None, {"url": url}, type(exc).__name__)
        image, receipt, problem = images[url]
        figures.append(review_item(item, image, receipt, readers, engine_names, tolerance, problem))
    summary = {"publish": 0, "hold_for_review": 0}
    for figure in figures:
        summary[figure["decision"]] += 1
    return {
        "schema": DOUBLEREAD_SCHEMA,
        "engines_requested": engine_names,
        "tolerance_abs": tolerance,
        "figures": figures,
        "summary": summary,
        "finished_utc": _utc_now(),
        "limitations": DOUBLEREAD_LIMITATIONS,
    }
# <<< doubleread sandbox core <<<

_CORE_BEGIN = "# >>> doubleread sandbox core >>>"
_CORE_END = "# <<< doubleread sandbox core <<<"


@functools.lru_cache(maxsize=1)
def sandbox_core_source() -> str:
    """The exact source between the core markers: the code shipped into the sandbox."""
    source = inspect.getsource(sys.modules[__name__])
    start = source.index("\n" + _CORE_BEGIN + "\n") + 1
    end = source.index("\n" + _CORE_END + "\n", start) + 1
    return source[start:end] + _CORE_END + "\n"


# ---- caller-side validation: nothing reaches a sandbox until this passes ----

METRIC = re.compile(r"^[a-z][a-z0-9_]{0,47}$")
MAX_ITEMS = 50
MAX_TEXT = 300
ITEM_KEYS = frozenset({"bank", "metric", "image_url", "crop", "prior_readings", "peers", "floor",
                       "supervisory_action", "cleared_flags", "note", "period_end"})
READING_KEYS = frozenset({"engine", "engine_version", "config", "text", "value", "reviewer", "read_utc", "note"})
PEER_KEYS = frozenset({"n", "p25", "median", "p75", "as_of", "source"})
FLOOR_KEYS = frozenset({"value", "source", "confirmed_by", "as_of"})


def _text(value, name, *, limit=MAX_TEXT, required=False):
    if value is None:
        if required:
            raise ValueError(f"{name} is required")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    value = value.strip()
    if required and not value:
        raise ValueError(f"{name} is required")
    if len(value) > limit or any(ord(ch) < 32 for ch in value):
        raise ValueError(f"{name} must be one line of at most {limit} characters")
    return value or None


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} must be a finite number")
    return float(value)


def _unknown(mapping, allowed, name):
    if not isinstance(mapping, dict):
        raise ValueError(f"{name} must be an object")
    extra = set(mapping) - allowed
    if extra:
        raise ValueError(f"{name} does not take {sorted(extra)}")


def clean_image_url(url) -> tuple[str, str]:
    """A plain https URL on a named host. Returns (url, host)."""
    url = _text(url, "image_url", limit=2000, required=True)
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not HOST.match(host):
        raise ValueError(f"image_url must be https on a plain host name: {url!r}")
    if parts.username or parts.password or parts.port or parts.fragment:
        raise ValueError("image_url may not carry a user, password, port or fragment")
    return url, host


def clean_crop(crop):
    if crop is None:
        return None
    if isinstance(crop, dict):
        crop = [crop.get(edge) for edge in ("left", "top", "right", "bottom")]
    if not isinstance(crop, (list, tuple)) or len(crop) != 4:
        raise ValueError("crop must be [left, top, right, bottom] in pixels")
    if any(isinstance(edge, bool) or not isinstance(edge, int) or edge < 0 for edge in crop):
        raise ValueError("crop edges must be whole pixels of 0 or more")
    left, top, right, bottom = crop
    if right <= left or bottom <= top or right - left > 20_000 or bottom - top > 20_000:
        raise ValueError("crop must have right > left and bottom > top")
    return [left, top, right, bottom]


def clean_readings(readings):
    if readings is None:
        return []
    if not isinstance(readings, list) or len(readings) > 10:
        raise ValueError("prior_readings must be a list of at most 10 readings")
    cleaned = []
    for index, reading in enumerate(readings):
        name = f"prior_readings[{index}]"
        _unknown(reading, READING_KEYS, name)
        entry = {"engine": _text(reading.get("engine"), f"{name}.engine", limit=60, required=True)}
        for field in ("engine_version", "config", "text", "reviewer", "read_utc", "note"):
            value = _text(reading.get(field), f"{name}.{field}")
            if value is not None:
                entry[field] = value
        if reading.get("value") is not None:
            entry["value"] = _finite(reading["value"], f"{name}.value")
        if "text" not in entry and "value" not in entry:
            raise ValueError(f"{name} needs text or value")
        cleaned.append(entry)
    return cleaned


def clean_peers(peers):
    if peers is None:
        return None
    _unknown(peers, PEER_KEYS, "peers")
    cleaned = {"p25": _finite(peers.get("p25"), "peers.p25")}
    for field in ("median", "p75"):
        if peers.get(field) is not None:
            cleaned[field] = _finite(peers[field], f"peers.{field}")
    ordered = [cleaned[f] for f in ("p25", "median", "p75") if f in cleaned]
    if ordered != sorted(ordered):
        raise ValueError("peers must satisfy p25 <= median <= p75")
    if peers.get("n") is not None:
        n = peers["n"]
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise ValueError("peers.n must be a whole number of 1 or more")
        cleaned["n"] = n
    for field in ("as_of", "source"):
        value = _text(peers.get(field), f"peers.{field}")
        if value is not None:
            cleaned[field] = value
    return cleaned


def clean_floor(floor):
    """A floor is a regulatory fact, so it travels with its source."""
    if floor is None:
        return None
    _unknown(floor, FLOOR_KEYS, "floor")
    cleaned = {"value": _finite(floor.get("value"), "floor.value"),
               "source": _text(floor.get("source"), "floor.source", required=True)}
    for field in ("confirmed_by", "as_of"):
        value = _text(floor.get(field), f"floor.{field}")
        if value is not None:
            cleaned[field] = value
    return cleaned


def clean_clearances(cleared):
    if cleared is None:
        return None
    if not isinstance(cleared, dict):
        raise ValueError("cleared_flags must map a flag to {reviewer, note}")
    cleaned = {}
    for flag, clearance in cleared.items():
        if flag not in FLAG_NAMES:
            raise ValueError(f"cleared_flags: unknown flag {flag!r}")
        _unknown(clearance, {"reviewer", "note"}, f"cleared_flags.{flag}")
        cleaned[flag] = {"reviewer": _text(clearance.get("reviewer"), f"cleared_flags.{flag}.reviewer",
                                           limit=120, required=True),
                         "note": _text(clearance.get("note"), f"cleared_flags.{flag}.note") or ""}
    return cleaned


def clean_metric(metric) -> str:
    name = re.sub(r"[\s-]+", "_", _text(metric, "metric", limit=48, required=True).lower())
    if not METRIC.match(name):
        raise ValueError(f"metric must be a short name like crar_pct: {metric!r}")
    return name


def clean_item(item, peers_by_metric=None, floors_by_metric=None) -> tuple[dict, str]:
    _unknown(item, ITEM_KEYS, "item")
    url, host = clean_image_url(item.get("image_url"))
    metric = clean_metric(item.get("metric"))
    supervisory = item.get("supervisory_action", False)
    if not isinstance(supervisory, bool):
        raise ValueError("supervisory_action must be true or false")
    peers = item.get("peers")
    if peers is None:
        peers = (peers_by_metric or {}).get(metric)
    floor = item.get("floor")
    if floor is None:
        floor = (floors_by_metric or {}).get(metric)
    cleaned = {
        "bank": _text(item.get("bank"), "bank", limit=120, required=True),
        "metric": metric,
        "image_url": url,
        "crop": clean_crop(item.get("crop")),
        "prior_readings": clean_readings(item.get("prior_readings")),
        "peers": clean_peers(peers),
        "floor": clean_floor(floor),
        "supervisory_action": supervisory,
        "cleared_flags": clean_clearances(item.get("cleared_flags")),
        "note": _text(item.get("note"), "note", limit=500),
        "period_end": _text(item.get("period_end"), "period_end", limit=20),
    }
    return cleaned, host


def _by_metric(mapping, name):
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise ValueError(f"{name} must map a metric name to its values")
    return {clean_metric(metric): value for metric, value in mapping.items()}


def clean_engines(engines) -> list[str]:
    if engines is None:
        return ["tesseract"]
    if isinstance(engines, str):
        engines = [part for part in engines.split(",") if part.strip()]
    cleaned = list(dict.fromkeys(str(name).strip().lower() for name in engines))
    unknown = [name for name in cleaned if name not in ENGINES]
    if not cleaned or unknown:
        raise ValueError(f"engines must be one or more of {', '.join(ENGINES)}")
    return cleaned


PARAM_TYPES = {
    "items": "json",
    "image_url": "str",
    "bank": "str",
    "metric": "str",
    "crop": "json",
    "prior_readings": "json",
    "peers": "json",
    "floor": "json",
    "floors": "json",
    "supervisory_action": "bool",
    "cleared_flags": "json",
    "engines": "list",
    "tolerance_abs": "float",
    "azure_endpoint_host": "str",
    "azure_model": "str",
}


@register(
    "doubleread",
    "Re-read image-read figures with a second OCR engine, check them against peers and a caller-supplied "
    "floor, and hold any figure two independent engines have not confirmed.",
    PARAM_TYPES,
)
def doubleread_job(items=None, image_url=None, bank=None, metric=None, crop=None, prior_readings=None,
                   peers=None, floor=None, floors=None, supervisory_action=False, cleared_flags=None,
                   engines=None, tolerance_abs=DEFAULT_TOLERANCE_ABS, azure_endpoint_host=None,
                   azure_model="prebuilt-read") -> SandboxJob:
    """Build the doubleread job.

    Give either ``items`` (a list of {bank, metric, image_url, crop,
    prior_readings, peers, floor, supervisory_action, cleared_flags, note,
    period_end}) or one figure through image_url, bank and metric. ``peers``
    and ``floors`` at the top level map a metric to its peer statistics or
    floor and fill items that carry none; with a single figure ``peers`` may
    also be the statistics themselves. Hosts are taken from the image URLs and
    from azure_endpoint_host; nothing is hard-coded.
    """
    single = {"image_url": image_url, "bank": bank, "metric": metric, "crop": crop,
              "prior_readings": prior_readings, "floor": floor, "cleared_flags": cleared_flags}
    if items is not None:
        if any(value is not None for value in single.values()) or supervisory_action:
            raise ValueError("give items, or one figure through image_url, bank and metric, not both")
        if not isinstance(items, list) or not items:
            raise ValueError("items must be a non-empty list")
        if len(items) > MAX_ITEMS:
            raise ValueError(f"at most {MAX_ITEMS} figures per run")
        peers_by_metric = _by_metric(peers, "peers")
    else:
        if image_url is None:
            raise ValueError("give items, or one figure through image_url, bank and metric")
        item = {key: value for key, value in single.items() if value is not None}
        item["supervisory_action"] = supervisory_action
        if isinstance(peers, dict) and "p25" in peers:
            item["peers"] = peers
            peers_by_metric = {}
        else:
            peers_by_metric = _by_metric(peers, "peers")
        items = [item]
    floors_by_metric = _by_metric(floors, "floors")
    cleaned, hosts = [], set()
    for index, item in enumerate(items):
        try:
            entry, host = clean_item(item, peers_by_metric, floors_by_metric)
        except ValueError as exc:
            raise ValueError(f"item {index}: {exc}") from None
        cleaned.append(entry)
        hosts.add(host)
    engine_names = clean_engines(engines)
    tolerance = _finite(tolerance_abs, "tolerance_abs")
    if not 0 <= tolerance <= 1:
        raise ValueError("tolerance_abs must be between 0 and 1")
    if azure_model not in AZURE_MODELS:
        raise ValueError(f"azure_model must be one of {', '.join(AZURE_MODELS)}")
    if "azure_docintel" in engine_names:
        azure_host = str(azure_endpoint_host or "").strip().lower()
        if not HOST.match(azure_host):
            raise ValueError("the azure_docintel engine needs azure_endpoint_host, the plain host of "
                             f"{AZURE_ENDPOINT_ENV} (for example yourname.cognitiveservices.azure.com)")
        hosts.add(azure_host)
    elif azure_endpoint_host:
        raise ValueError("azure_endpoint_host is only used with the azure_docintel engine")
    body = sandbox_core_source() + "\nemit(run_items(PARAMS, fetch, allowed_hosts=_HOSTS))\n"
    return SandboxJob(
        name="doubleread",
        body=body,
        params={"schema": DOUBLEREAD_SCHEMA, "items": cleaned, "engines": engine_names,
                "tolerance_abs": tolerance, "azure_model": azure_model},
        hosts=tuple(sorted(hosts)),
        timeout=min(MAX_TIMEOUT, 120 + 60 * len(cleaned)),
        description="Double-read image-read figures and hold anything two independent engines have not confirmed.",
    )


__all__ = [
    "AZURE_ENDPOINT_ENV", "AZURE_KEY_ENV", "DEFAULT_FLOORS", "DEFAULT_TOLERANCE_ABS", "DOUBLEREAD_SCHEMA",
    "ENGINES", "KNOWN_ENGINE_FAMILIES", "azure_docintel_read", "compare_readings", "decide", "doubleread_job",
    "engine_family", "normalise_reading", "otsu_threshold", "plausibility", "prepare_image", "review_item",
    "run_items", "sandbox_core_source", "tesseract_read",
]
