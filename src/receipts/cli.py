"""The command line.

receipts check claims.json                          both stages; exit 1 when any claim is unsupported
                                                    (each claim names its page by "url"; code reads it)
receipts check claims.json --ledger ledger.json     the same, against pages already read; new pages are added
receipts check claims.json --ledger l.json --code-only    the code stage alone: no model, and weaker
receipts fetch URL... --ledger ledger.json          read pages into a ledger
receipts add page.html --url URL --ledger l.json    add a page you saved yourself; the ledger says it was supplied
receipts audit card.html [--ledger ledger.json]     count the specifics in any text, and how many can be checked
receipts card --us A --them B --out DIR             build a battle card
receipts brief --sell TEXT --company URL --out DIR  brief on a company before you write to it
receipts mcp                                        serve the check to an agent over MCP

Exit codes of `check`: 0 every claim is supported; 1 at least one was cut; 2 a file or an option is
wrong; 3 the reader gave no answer for at least one claim (those claims are cut, and the reason is printed).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path

from . import Claim, Ledger, __version__, check_claims
from .audit import audit
from .backends import BackendError
from .core import Report
from .fetch import FETCHERS, FetchError
from .text import html_to_text


def _load_claims(path: str) -> tuple[list[Claim], list[str]]:
    """Read claims from a JSON file: a list of objects, or an object with a "claims" list.

    Returns the claims and, beside each, the address it names with "url" ("" when it names none).
    """
    try:
        raw = json.loads(Path(path).read_text())
    except json.JSONDecodeError as e:
        raise ValueError(f"{path}: not JSON ({e})") from e
    items = raw.get("claims") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not all(isinstance(c, dict) for c in items):
        raise ValueError(f"{path}: expected a list of claims, each an object with text, quote, url and subject")
    claims = [
        Claim(
            id=str(c.get("id") or f"c{i + 1}"),
            text=str(c.get("text") or ""),
            quote=str(c.get("quote") or ""),
            evidence_id=str(c.get("evidence_id") or ""),
            subject=str(c.get("subject") or ""),
            topic=str(c.get("topic") or ""),
        )
        for i, c in enumerate(items)
    ]
    return claims, [str(c.get("url") or "").strip() for c in items]


def _with_pages(claims: list[Claim], urls: list[str], ledger: Ledger) -> tuple[list[Claim], int]:
    """Each claim that names its page by address, tied to that page in the ledger; and how many pages were read.

    A page the ledger already holds is used as it was read. Any other is fetched by code, once. A page
    that cannot be read leaves its claims without evidence, so they are cut, and the reason is kept.
    An evidence_id on a claim wins over its url.
    """
    known = {e.url: e.id for e in ledger.values()}
    failed: dict[str, str] = {}
    read = 0
    out = []
    for claim, url in zip(claims, urls, strict=True):
        if claim.evidence_id or not url:
            out.append(claim)
            continue
        if url not in known and url not in failed:
            try:
                known[url] = ledger.add_url(url).id
                read += 1
                print(f"read {url}", file=sys.stderr)
            except FetchError as e:
                failed[url] = str(e)
                print(f"could not read {url}: {e}", file=sys.stderr)
        out.append(replace(claim, evidence_id=known.get(url) or f"{url} could not be read: {failed[url]}"))
    return out, read


CODE_ONLY_NOTE = (
    "code check only: the reader did not run. A claim that keeps a quote's words and changes their meaning "
    "can pass this stage. Drop --code-only to run both."
)


BACKENDS = ["claude-code", "anthropic", "openai"]


def _backend(kind: str, model: str):
    """The model backend for a command: the local `claude` command, the Anthropic API, or an OpenAI-compatible API."""
    from .backends import AnthropicBackend, ClaudeCodeBackend, OpenAIBackend

    if kind == "claude-code" and shutil.which("claude") is None:
        raise BackendError(
            "the claude command was not found. The reader runs on it by default: install Claude Code, or "
            "use --backend anthropic or --backend openai, or pass --code-only for the code check alone"
        )
    if kind == "openai":
        if model in ("haiku", "sonnet", "opus"):
            raise ValueError(f'"{model}" is a Claude model: with --backend openai, name a model of that API')
        return OpenAIBackend(model)
    return ClaudeCodeBackend(model) if kind == "claude-code" else AnthropicBackend(model)


def _claims_and_ledger(a: argparse.Namespace) -> tuple[list[Claim], Ledger]:
    """The claims of a check and the pages they are checked against, reading the pages claims name by address."""
    claims, urls = _load_claims(a.claims)
    path = Path(a.ledger) if a.ledger else None
    if not any(urls):
        if path is None:
            raise ValueError(f'{a.claims}: no claim names a page: give each claim a "url", or pass --ledger')
        return claims, Ledger.load(path)
    ledger = Ledger.load(path) if path and path.exists() else Ledger()
    claims, read = _with_pages(claims, urls, ledger)
    if path and read:
        ledger.save(path)
    return claims, ledger


def _check(a: argparse.Namespace) -> int:
    claims, ledger = _claims_and_ledger(a)
    if a.code_only:
        report, stages = check_claims(claims, ledger, max_age_days=a.max_age_days), CODE_ONLY_NOTE
    else:
        from .reader import READER_VERSION, check_with_reader

        reader = _backend(a.backend, a.reader_model)
        report = check_with_reader(claims, ledger, reader, max_age_days=a.max_age_days)
        stages = f"code check, then reader ({reader.name}, prompt {READER_VERSION})"
    if a.json:
        out = report.to_dict()
        for claim, row in zip(claims, out["verdicts"], strict=True):  # by position: two claims may share an id
            page = ledger.get(claim.evidence_id)
            row.update(text=claim.text, quote=claim.quote, fetched_at=page.fetched_at if page else "")
        print(json.dumps(out | {"stages": stages}, indent=1))
        return _exit_code(report)
    for claim, v in zip(claims, report.verdicts, strict=True):  # by position: two claims may share an id
        print(f"{'PASS' if v.supported else 'CUT '} {v.claim_id}  {claim.text}")
        if v.supported:
            print(f'       "{" ".join(claim.quote.split())}"')
            print(f"       {v.url}  read {ledger[claim.evidence_id].fetched_at[:10]}")
        else:
            print(f"       {v.why}")
        if v.stale:
            print("       the page was read more than --max-age-days ago")
    print(f"\n{len(report.supported)} of {len(report.verdicts)} supported, {len(report.cut)} cut\n{stages}")
    return _exit_code(report)


def _exit_code(report: Report) -> int:
    """0 all supported, 1 some cut, 3 some cut because the reader gave no answer (said on stderr)."""
    unread = [v for v in report.verdicts if v.reason == "unread"]
    if unread:
        why = next((v.detail for v in unread if v.detail), "it returned nothing usable")
        print(
            f"receipts: the reader gave no answer for {len(unread)} claim(s), so they are cut: {why}", file=sys.stderr
        )
        return 3
    return 1 if report.cut else 0


def _fetch(a: argparse.Namespace) -> int:
    path = Path(a.ledger)
    ledger = Ledger.load(path) if path.exists() else Ledger()
    failed = 0
    for url in a.urls:
        try:
            ev = ledger.add_url(url, via=a.fetcher)
            print(f"{ev.id}  {url}  ({len(ev.text):,} characters)")
        except FetchError as e:
            failed += 1
            print(f"could not read {url}: {e}", file=sys.stderr)
    ledger.save(path)
    return 1 if failed else 0


def _add(a: argparse.Namespace) -> int:
    """Add a page the user saved to the ledger. It is recorded as supplied: no code fetched it."""
    path = Path(a.ledger)
    ledger = Ledger.load(path) if path.exists() else Ledger()
    raw = Path(a.file).read_text(errors="replace")
    is_html = Path(a.file).suffix.lower() in (".html", ".htm") or raw.lstrip()[:1] == "<"
    title, text = html_to_text(raw) if is_html else ("", raw.strip())
    if len(text) < 200:
        raise ValueError(f"{a.file}: almost no text in it")
    ev = ledger.add_text(a.url, text, a.title or title, via="supplied")
    ledger.save(path)
    print(f"{ev.id}  {a.url}  ({len(ev.text):,} characters, supplied by you, not fetched)")
    return 0


def _audit(a: argparse.Namespace) -> int:
    sources = list(Ledger.load(a.ledger).values()) if a.ledger else None
    result = audit(Path(a.file).read_text(), sources)
    if a.json:
        print(json.dumps(result.to_dict() | {"items": [s.__dict__ for s in result.specifics]}, indent=1))
        return 0
    d = result.to_dict()
    print(f"{d['lines']} lines, {d['lines_with_specifics']} of them state a specific a pattern can see")
    print(f"{d['specifics']} specifics: " + ", ".join(f"{n} {k.lower()}" for k, n in d["by_kind"].items()))
    print(f"{d['linked']} of {d['specifics']} sit on a line with a link a reader could follow")
    if sources is not None:
        print(f"{d['traced']} of {d['specifics']} appear on one of the {len(sources)} pages given")
    return 0


def _card(a: argparse.Namespace) -> int:
    from .battlecard import build_card, render_html
    from .battlecard.render import panel_text

    if a.backend == "openai" and not a.model:
        raise ValueError("with --backend openai, name the model with --model and the reader with --reader-model")
    backend = _backend(a.backend, a.model or ("sonnet" if a.backend == "claude-code" else "opus"))
    urls = {a.us: a.us_url, a.them: a.them_url}
    reader = None if a.reader_model == "none" else _backend(a.backend, a.reader_model)
    card = build_card(
        a.us,
        a.them,
        backend,
        fetcher=a.fetcher,
        urls={k: v for k, v in urls.items() if v},
        pages_per_product=a.pages,
        reader=reader,
        log=lambda s: print(s, file=sys.stderr),
    )
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "card.html").write_text(render_html(card))
    (out / "card.json").write_text(json.dumps(card.to_dict(), indent=1, ensure_ascii=False))
    card.ledger.save(out / "ledger.json")
    print(panel_text(card))
    print(f"\n{out / 'card.html'}")
    return 0 if card.supported else 1


def _company(spec: str) -> tuple[str, str, list[str]]:
    """(name, home page, further pages) from "Name=https://site,https://site/press" or a bare address."""
    name, _, rest = spec.partition("=") if "=" in spec.split("//")[0] else ("", "", spec)
    urls = [u.strip() for u in rest.split(",") if u.strip()]
    if not urls or not all(u.startswith(("http://", "https://")) for u in urls):
        raise ValueError(f'--company takes an address, or Name=address: "{spec}" has none')
    return name.strip(), urls[0], urls[1:]


def _brief(a: argparse.Namespace) -> int:
    from .brief import build_brief, panel_text, render_html

    if a.backend == "openai" and not a.model:
        raise ValueError("with --backend openai, name the model with --model and the reader with --reader-model")
    companies = [_company(c) for c in a.company]
    backend = _backend(a.backend, a.model or ("sonnet" if a.backend == "claude-code" else "opus"))
    reader = None if a.reader_model == "none" else _backend(a.backend, a.reader_model)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    briefs = []
    for name, url, pages in companies:
        brief = build_brief(
            a.sell,
            url,
            backend,
            company=name,
            pages=pages,
            max_pages=a.pages,
            reader=reader,
            fetcher=a.fetcher,
            log=lambda s: print(s, file=sys.stderr),
        )
        briefs.append(brief)
        brief.card.ledger.save(out / f"ledger-{len(briefs)}.json")
        print(panel_text(brief) + "\n")
    (out / "brief.html").write_text(render_html(briefs))
    (out / "brief.json").write_text(json.dumps([b.to_dict() for b in briefs], indent=1, ensure_ascii=False))
    print(out / "brief.html")
    return 0 if any(b.signals for b in briefs) else 1


def _add_brief_command(sub) -> None:
    """The `brief` command and its options."""
    b = sub.add_parser("brief", help="brief on a company before you write to it, from its own pages")
    b.add_argument("--sell", required=True, help="what you sell, in a sentence; it is used as written and not checked")
    b.add_argument(
        "--company",
        action="append",
        required=True,
        help="the company's home page, or Name=address; add further pages after commas (repeatable)",
    )
    b.add_argument("--pages", type=int, default=4, help="pages to read for each company (default 4)")
    b.add_argument("--backend", choices=BACKENDS, default="claude-code")
    b.add_argument("--model")
    b.add_argument(
        "--reader-model",
        default="haiku",
        help='the model that reads signals against quotes; "none" for the code check only',
    )
    b.add_argument(
        "--fetcher",
        choices=FETCHERS,
        default="code",
        help="how pages are read: plain requests (code), a headless browser, or Firecrawl; the ledger records which",
    )
    b.add_argument("--out", default="out")
    b.set_defaults(run=_brief)


def _add_check_command(sub) -> None:
    """The `check` command and its options."""
    c = sub.add_parser("check", help="check claims against a ledger; exit 1 when any is unsupported")
    c.add_argument("claims", help="a JSON file: a list of {text, quote, url, subject}")
    c.add_argument(
        "--ledger",
        help="pages already read; a claim may name one by evidence_id. Pages read for this check are added to it",
    )
    c.add_argument("--max-age-days", type=int, help="flag claims whose page was read longer ago than this")
    c.add_argument("--json", action="store_true")
    c.add_argument("--code-only", action="store_true", help="skip the reader: no model, and a weaker check")
    c.add_argument("--reader-model", default="haiku", help="the model that reads each claim against its sentence")
    c.add_argument("--backend", choices=BACKENDS, default="claude-code")
    c.set_defaults(run=_check)


def _add_card_command(sub) -> None:
    """The `card` command and its options."""
    b = sub.add_parser("card", help="build a battle card from pages about two products")
    b.add_argument("--us", required=True, help="the product you sell")
    b.add_argument("--them", required=True, help="the competitor")
    b.add_argument(
        "--us-url", action="append", help="a page about your product (repeatable); found by search when absent"
    )
    b.add_argument("--them-url", action="append", help="a page about the competitor (repeatable)")
    b.add_argument("--pages", type=int, default=4, help="pages per product (default 4)")
    b.add_argument("--backend", choices=BACKENDS, default="claude-code")
    b.add_argument("--model")
    b.add_argument(
        "--reader-model",
        default="haiku",
        help='the model that reads facts against quotes; "none" for the code check only',
    )
    b.add_argument(
        "--fetcher",
        choices=FETCHERS,
        default="code",
        help="how pages are read: plain requests (code), a headless browser, or Firecrawl; the ledger records which",
    )
    b.add_argument("--out", default="out")
    b.set_defaults(run=_card)


def _mcp(a: argparse.Namespace) -> int:
    from .mcp_server import serve

    try:
        return serve(None if a.code_only else _backend(a.backend, a.reader_model))
    except ImportError as e:
        raise BackendError("the mcp package is not installed: pip install mcp") from e


def _add_ledger_commands(sub) -> None:
    """The `fetch` and `add` commands: the two ways a page gets into a ledger."""
    f = sub.add_parser("fetch", help="read pages into a ledger")
    f.add_argument("urls", nargs="+")
    f.add_argument("--ledger", required=True)
    f.add_argument(
        "--fetcher",
        choices=FETCHERS,
        default="code",
        help="how pages are read: plain requests (code), a headless browser, or Firecrawl; the ledger records which",
    )
    f.set_defaults(run=_fetch)

    d = sub.add_parser("add", help="add a page you saved yourself to a ledger; it is recorded as supplied, not fetched")
    d.add_argument("file", help="the saved page: an .html file, or plain text")
    d.add_argument("--url", required=True, help="the address the page was saved from")
    d.add_argument("--ledger", required=True)
    d.add_argument("--title", default="")
    d.set_defaults(run=_add)


def main(argv: list[str] | None = None) -> int:
    """Parse the command line and run the command. Returns the exit code."""
    p = argparse.ArgumentParser(
        prog="receipts", description="Every claim carries a quote from a page that code fetched, or it is cut."
    )
    p.add_argument("--version", action="version", version=f"receipts {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    _add_check_command(sub)

    _add_ledger_commands(sub)

    u = sub.add_parser("audit", help="count the specifics in a text and how many can be checked")
    u.add_argument("file")
    u.add_argument("--ledger", help="the pages the text was written from, to trace figures against")
    u.add_argument("--json", action="store_true")
    u.set_defaults(run=_audit)

    _add_card_command(sub)
    _add_brief_command(sub)
    m = sub.add_parser("mcp", help="serve the check over MCP (pip install mcp)")
    m.add_argument("--code-only", action="store_true", help="skip the reader: no model, and a weaker check")
    m.add_argument("--reader-model", default="haiku")
    m.add_argument("--backend", choices=BACKENDS, default="claude-code")
    m.set_defaults(run=_mcp)

    a = p.parse_args(argv)
    try:
        return int(a.run(a) or 0)
    except (OSError, ValueError, BackendError) as e:  # a missing or malformed file, a model that cannot be reached
        print(f"receipts: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
