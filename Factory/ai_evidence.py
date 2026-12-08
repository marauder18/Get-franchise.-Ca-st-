"""Shared, dependency-free safeguards for the local-AI evidence pipeline.

This module deliberately does not decide that a franchise claim is true.  It
only makes source capture, local-model calls, provenance checks, and deterministic
normalisation repeatable for the two command-line scripts beside it.
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser


ROOT = Path(__file__).resolve().parent
USER_AGENT = "GetFranchiseEvidenceResearch/1.0 (+public-source-research)"
MAX_DOWNLOAD_BYTES = 1_500_000
# Qwen runs locally with a 4k context window on this machine.  Keep the
# complete prompt comfortably inside that limit so evidence extraction cannot
# stall a large batch.
MAX_MODEL_SOURCE_CHARS = 1_800
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
# The research pipeline must remain local and no-key by default.  Keep this
# model name aligned with the model installed for the GetFranchise workspace.
DEFAULT_OLLAMA_MODEL = "qwen3.5:9b"
SOURCE_TYPES = {"official", "disclosure", "government", "legal", "directory", "news", "other"}
CANADIAN_SCOPES = {"yes", "no", "unknown"}
CRITICAL_FIELDS = {
    "financials.initial_investment",
    "financials.franchise_fee",
    "financials.royalty",
    "financials.marketing_fee",
    "financials.auv",
}
MONEY_FIELDS = {
    "financials.initial_investment",
    "financials.franchise_fee",
    "financials.auv",
    "financials.liquid_capital",
    "financials.net_worth",
    "financials.systemwide_revenue",
    "financials.item19_avg_revenue",
    "financials.item19_gross_profit",
    "financials.item19_net_profit",
}


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower().replace("&", " and ")).strip("-")


def atomic_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def safe_public_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("only public http(s) URLs are allowed")
    if parsed.username or parsed.password:
        raise ValueError("URLs containing credentials are not allowed")
    host = parsed.hostname.lower()
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise ValueError("local network URLs are not allowed")
    try:
        address = ip_address(host)
    except ValueError:
        return url
    if address.is_private or address.is_loopback or address.is_link_local or address.is_reserved:
        raise ValueError("private-network URLs are not allowed")
    return url


def robots_allowed(url: str, *, timeout: int = 8) -> bool:
    parsed = urlparse(url)
    robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
    try:
        request = Request(robots_url, headers={"User-Agent": USER_AGENT, "Accept": "text/plain,text/html;q=0.9"})
        with urlopen(request, timeout=timeout) as response:
            lines = response.read(250_000).decode(response.headers.get_content_charset() or "utf-8", errors="replace").splitlines()
    except HTTPError as error:
        # A missing robots file is not a disallow rule; an access denial is.
        return error.code in {404, 410}
    except (URLError, OSError):
        # An unavailable robots file is not a robots denial. The fetch itself
        # remains rate-limited and identifies this research user agent.
        return True
    robot = RobotFileParser()
    robot.parse(lines)
    return robot.can_fetch(USER_AGENT, url)


class PageText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._in_title = False
        self._anchor: str | None = None
        self._anchor_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag in {"script", "style", "noscript", "svg"}:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "a" and values.get("href"):
            self._anchor = values["href"]
            self._anchor_parts = []
        if tag in {"p", "br", "li", "h1", "h2", "h3", "h4", "tr", "div", "section"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript", "svg"} and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._anchor:
            label = " ".join("".join(self._anchor_parts).split())
            if label:
                self.links.append((self._anchor, label))
            self._anchor = None
            self._anchor_parts = []

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        clean = " ".join(data.split())
        if not clean:
            return
        self.parts.append(clean)
        if self._in_title:
            self.title_parts.append(clean)
        if self._anchor is not None:
            self._anchor_parts.append(clean)

    @property
    def text(self) -> str:
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()

    @property
    def title(self) -> str:
        return " ".join(self.title_parts).strip()


def fetch_public_html(url: str, *, timeout: int = 12) -> dict[str, Any]:
    safe_public_url(url)
    if not robots_allowed(url, timeout=min(timeout, 8)):
        raise ValueError("source robots.txt disallows this research fetch")
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain;q=0.9"})
    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read(MAX_DOWNLOAD_BYTES + 1)
            if len(body) > MAX_DOWNLOAD_BYTES:
                raise ValueError(f"source exceeds {MAX_DOWNLOAD_BYTES} byte limit")
            content_type = response.headers.get_content_type()
            charset = response.headers.get_content_charset() or "utf-8"
            final_url = response.geturl()
            status = int(getattr(response, "status", 200))
    except HTTPError as error:
        raise ValueError(f"source fetch failed with HTTP {error.code}") from error
    except URLError as error:
        raise ValueError(f"source fetch failed: {error.reason}") from error
    safe_public_url(final_url)
    if content_type not in {"text/html", "text/plain"}:
        raise ValueError(f"unsupported source content type: {content_type}")
    decoded = body.decode(charset, errors="replace")
    if content_type == "text/plain":
        return {"url": final_url, "title": "", "status": status, "text": decoded, "links": []}
    parser = PageText()
    parser.feed(decoded)
    return {"url": final_url, "title": parser.title, "status": status, "text": parser.text, "links": parser.links}


def discover(query: str, *, limit: int = 8, pause_seconds: float = 0.0) -> list[dict[str, str]]:
    """Return public-web leads only; callers must fetch before treating a lead as evidence."""
    search_url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    page = fetch_public_html(search_url)
    leads: list[dict[str, str]] = []
    seen: set[str] = set()
    for href, label in page["links"]:
        parsed = urlparse(href)
        target = unquote(parse_qs(parsed.query).get("uddg", [href])[0])
        if not target.startswith(("http://", "https://")):
            continue
        try:
            safe_public_url(target)
        except ValueError:
            continue
        if target in seen:
            continue
        seen.add(target)
        leads.append({"title": label, "url": target})
        if len(leads) >= limit:
            break
    if pause_seconds:
        time.sleep(pause_seconds)
    return leads


def source_domain(url: str) -> str:
    return urlparse(url).hostname.lower().removeprefix("www.") if urlparse(url).hostname else ""


def extract_json_object(text: str) -> dict[str, Any]:
    """Accept a JSON object, optionally wrapped in a Markdown code fence."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL | re.IGNORECASE)
    payload = fenced.group(1) if fenced else text.strip()
    start, end = payload.find("{"), payload.rfind("}")
    if start < 0 or end < start:
        raise ValueError("local model response did not contain a JSON object")
    document = json.loads(payload[start : end + 1])
    if not isinstance(document, dict):
        raise ValueError("local model response must be a JSON object")
    return document


def ollama_json(system: str, prompt: str, *, model: str, base_url: str = DEFAULT_OLLAMA_URL, timeout: int = 90) -> dict[str, Any]:
    """Call a locally running Ollama server. No key or cloud request is used."""
    endpoint = base_url.rstrip("/") + "/api/chat"
    payload = json.dumps({
        "model": model,
        "stream": False,
        "format": "json",
        "think": False,
        "options": {"temperature": 0, "num_predict": 650},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
    }).encode("utf-8")
    request = Request(endpoint, data=payload, headers={"Content-Type": "application/json", "User-Agent": USER_AGENT}, method="POST")
    try:
        with urlopen(request, timeout=timeout) as response:
            decoded = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"local Ollama request failed with HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"could not reach local Ollama at {base_url}: {error.reason}") from error
    try:
        content = decoded["message"]["content"]
    except (KeyError, TypeError) as error:
        raise RuntimeError("local Ollama response did not contain a message") from error
    return extract_json_object(str(content))


def ensure_ollama_model(model: str, *, base_url: str = DEFAULT_OLLAMA_URL, timeout: int = 10) -> None:
    """Fail before a batch starts if its required local model is unavailable.

    This calls only the loopback Ollama service and does not invoke a cloud API
    or generate tokens.  A missing model must stop the batch rather than leave
    a misleading, empty "successful" extraction artifact behind.
    """
    endpoint = base_url.rstrip("/") + "/api/tags"
    request = Request(endpoint, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"local Ollama model check failed with HTTP {error.code}: {detail}") from error
    except URLError as error:
        raise RuntimeError(f"could not reach local Ollama at {base_url}: {error.reason}") from error
    models = {str(item.get("name", "")).strip() for item in payload.get("models", []) if isinstance(item, dict)}
    if model not in models:
        available = ", ".join(sorted(models)) or "none"
        raise RuntimeError(f"required local Ollama model {model!r} is not installed; available models: {available}")


def normalise_text(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.%$-]+", " ", value.lower())).strip()


def quote_supported(quote: str, source_text: str) -> bool:
    """Require a substantive normalized quote to be present in the archived source."""
    normalized_quote = normalise_text(quote)
    return len(normalized_quote) >= 12 and normalized_quote in normalise_text(source_text)


def claim_supported(value: str, quote: str, source_text: str) -> bool:
    """Require the exact claimed value to be in the cited passage and archive.

    A quote merely being present is not enough: otherwise an extractor could
    cite a page's generic franchise paragraph while inventing a more specific
    dollar amount, percentage, currency, or year.  Normalisation makes harmless
    presentation changes (such as "$25,000" versus "$25 000") comparable
    without treating a different value as supported.
    """
    normalized_value = normalise_text(value)
    return (
        len(normalized_value) >= 1
        and normalized_value in normalise_text(quote)
        and quote_supported(quote, source_text)
    )


def canadian_money_supported(field_id: str, value: str, quote: str) -> bool:
    """Return whether an exact monetary claim explicitly establishes CAD.

    Canadian scope of a website does not establish the currency of an amount.
    Values in USD (or values with no stated currency) stay unverified rather
    than being silently interpreted as Canadian dollars.
    """
    if field_id not in MONEY_FIELDS:
        return True
    text = f"{value} {quote}".lower()
    if re.search(r"\b(?:usd|us\s*\$|u\.s\.\s*dollars?)\b", text):
        return False
    return bool(re.search(r"\b(?:cad|c\s*\$|canadian\s+dollars?)\b", text))


def canonical_value(field_id: str, value: str) -> str:
    """Conservative comparison key; it never converts a currency or time period."""
    text = normalise_text(value)
    if field_id in {"financials.royalty", "financials.marketing_fee"}:
        percent = re.fullmatch(r"(?:cad |usd )?(\d+(?:\.\d+)?) ?%?", text)
        if percent:
            return f"percent:{float(percent.group(1)):g}"
    if field_id in {"financials.initial_investment", "financials.franchise_fee", "financials.auv", "financials.liquid_capital"}:
        currency = "cad" if "cad" in text or "c$" in value.lower() else "usd" if "usd" in text or "us$" in value.lower() else "unknown"
        numbers = re.findall(r"\d+(?:\.\d+)?", value.lower().replace(",", ""))
        if numbers:
            return f"money:{currency}:{'-'.join(numbers)}"
    return text
