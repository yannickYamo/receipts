"""What a first run on a live pricing page found: two cuts of true claims, and a front door that explains itself."""

import json

import pytest

from receipts import Claim, Ledger, check_claims
from receipts.cli import main
from receipts.fetch import FetchError
from receipts.text import figures_in, html_to_text, quote_passage

TILE = (
    "<div><span><span><span>$19</span><span>/agent/month, billed annually</span></span>"
    "<span>Launch AI-powered service over email</span></span></div>"
    "<div><span>Pro</span><span>Most popular</span></div><p>Pay with PayPal or card. Save 20%<b>Annually</b></p>"
)


def test_text_of_two_elements_that_touch_is_not_one_word():
    text = html_to_text(TILE)[1]
    assert "annuallyLaunch" not in text and "ProMost" not in text and "20%Annually" not in text
    assert quote_passage("$19/agent/month, billed annually", text) is not None
    assert "$19/agent/month" in text  # a sign, its number and its unit in three elements stay one figure
    assert "PayPal" in text  # inside one element nothing is split
    code = "<pre><span>json</span><span>.</span><span>JSONEncoder</span>()</pre>"
    assert "json.JSONEncoder()" in html_to_text(code)[1]  # highlighted code is left as it is


def test_a_true_price_on_a_tile_is_kept():
    ledger = Ledger()
    page = ledger.add_text("https://acme.example/pricing", html_to_text(TILE)[1] + "\n" + "Acme plans. " * 20, "Acme")
    claim = Claim("a", "Acme costs $19 per agent per month.", "$19/agent/month, billed annually", page.id, "Acme")
    assert check_claims([claim], ledger).verdicts[0].supported


@pytest.mark.parametrize(
    ("html", "text", "quote"),
    [
        # a scale in the next element still belongs to its number
        ("<p>Acme raised <b>$425</b><span>Million</span> in funding.</p>", "Acme raised $425.", "Acme raised $425"),
        (
            "<div><span>Acme revenue </span><span>$2.5</span><span>B</span></div>",
            "Acme revenue is $2.5.",
            "Acme revenue $2.5",
        ),
        (
            "<div><span>Trusted by </span><b>40</b><span>K+ customers</span></div>",
            "Acme is trusted by 40 customers.",
            "Trusted by 40",
        ),
        ("<div>Acme serves <strong>10</strong><span>M users</span></div>", "Acme serves 10 users.", "Acme serves 10"),
        # a "not" in the element before still reaches the check
        (
            "<ul><li><b>Not available:</b><span>Single sign-on for all users</span></li></ul>",
            "Acme has single sign-on for all users.",
            "Single sign-on for all users",
        ),
        (
            "<p>Acme does not offer<a>SSO on the Starter plan</a></p>",
            "Acme offers SSO on the Starter plan.",
            "SSO on the Starter plan",
        ),
        # a row written in one line is not four lines a quote may join
        (
            "<div><span>Starter</span><span>$19</span><span>Pro</span><span>$49</span></div>",
            "Acme Starter costs $49.",
            "Starter ... $49",
        ),
        ("<p>Acme Pro costs A<b>$49</b> per user</p>", "Acme Pro costs $49 per user.", "Acme Pro costs A $49 per user"),
    ],
)
def test_a_seam_never_lets_a_false_claim_through(html, text, quote):
    ledger = Ledger()
    page = ledger.add_text("https://acme.example/pricing", html_to_text(html)[1], "Acme")
    assert not check_claims([Claim("a", text, quote, page.id, "Acme")], ledger).verdicts[0].supported


@pytest.mark.parametrize(
    ("text", "figures"),
    [
        ("rose 12% to $4.5 billion", [("12", "%"), ("4500000000", "$")]),
        ("grew 25% in 2025 to $1.2 billion", [("25", "%"), ("2025", ""), ("1200000000", "$")]),
        ("from 2019 to 2024", [("2019", ""), ("2024", "")]),
        # a range shares its kind and its scale, as before
        ("5-15%", [("5", "%"), ("15", "%")]),
        ("$5 to 15", [("5", "$"), ("15", "$")]),
        ("5 to $15", [("5", "$"), ("15", "$")]),
        ("5 dollars to 10", [("5", "$"), ("10", "$")]),
        ("10% to 15", [("10", "%"), ("15", "%")]),
        ("3 to $5 million", [("3000000", "$"), ("5000000", "$")]),
        ("3 to 5 million", [("3000000", ""), ("5000000", "")]),
        ("1.5 to 2 billion euros", [("1500000000", "€"), ("2000000000", "€")]),
    ],
)
def test_a_share_and_a_total_or_a_year_and_an_amount_are_not_a_range(text, figures):
    assert figures_in(text) == figures


def test_a_growth_figure_and_its_total_are_two_figures_in_a_claim():
    ledger = Ledger()
    page = ledger.add_text("https://acme.example/news", "Acme revenue grew 25% in 2025 to $1.2 billion.", "Acme")
    quote = "Acme revenue grew 25% in 2025 to $1.2 billion"
    kept = Claim("a", "Acme revenue grew 25% to $1.2 billion in 2025.", quote, page.id, "Acme")
    wrong = Claim("b", "Acme revenue grew 25% to $2.1 billion in 2025.", quote, page.id, "Acme")
    report = check_claims([kept, wrong], ledger)
    assert [v.supported for v in report.verdicts] == [True, False]
    assert report.verdicts[1].reason == "figure_not_in_quote"


@pytest.fixture
def files(tmp_path):
    ledger = Ledger()
    page = ledger.add_text("https://acme.example/pricing", "Acme Pro costs $49 per user per month.", "Acme")
    ledger.save(tmp_path / "l.json")
    claims = [
        {
            "id": "a",
            "text": "Acme Pro costs $49 per user.",
            "quote": "Acme Pro costs $49 per user per month",
            "subject": "Acme",
        },
        {
            "id": "b",
            "text": "Acme Pro costs $59 per user.",
            "quote": "Acme Pro costs $49 per user per month",
            "subject": "Acme",
        },
    ]
    (tmp_path / "c.json").write_text(json.dumps([c | {"evidence_id": page.id} for c in claims]))
    return tmp_path


def test_a_claim_that_stands_is_printed_with_its_quote_its_page_and_the_date(files, capsys):
    assert main(["check", str(files / "c.json"), "--ledger", str(files / "l.json"), "--code-only"]) == 1
    out = capsys.readouterr().out
    assert '"Acme Pro costs $49 per user per month"' in out
    assert "https://acme.example/pricing  read 20" in out
    assert main(["check", str(files / "c.json"), "--ledger", str(files / "l.json"), "--code-only", "--json"]) == 1
    first = json.loads(capsys.readouterr().out)["verdicts"][0]
    assert first["quote"] == "Acme Pro costs $49 per user per month" and first["fetched_at"] and first["text"]


def test_without_the_claude_command_the_check_stops_and_says_what_to_do(files, capsys, monkeypatch):
    monkeypatch.setattr("receipts.cli.shutil.which", lambda name: None)
    assert main(["check", str(files / "c.json"), "--ledger", str(files / "l.json")]) == 2
    captured = capsys.readouterr()
    assert "--code-only" in captured.err and "--backend anthropic" in captured.err
    assert "PASS" not in captured.out and "CUT" not in captured.out


def test_a_claims_file_that_is_not_json_is_named(files, capsys):
    (files / "bad.json").write_text("{bad")
    assert main(["check", str(files / "bad.json"), "--ledger", str(files / "l.json"), "--code-only"]) == 2
    assert "bad.json: not JSON" in capsys.readouterr().err


def test_the_version_is_printed(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--version"])
    assert stop.value.code == 0 and capsys.readouterr().out.startswith("receipts ")


PAGE = "Acme Pro costs $49 per user per month. " + "Acme is a help desk for support teams. " * 8


@pytest.fixture
def web(monkeypatch):
    asked: list[str] = []

    def fake_fetch(url, **kw):
        asked.append(url)
        if "refused" in url:
            raise FetchError("the site answered 403")
        return "Acme pricing", PAGE

    monkeypatch.setattr("receipts.ledger.fetch", fake_fetch)
    return asked


def by_url(tmp_path, *urls):
    claims = [
        {
            "text": "Acme Pro costs $49 per user.",
            "quote": "Acme Pro costs $49 per user per month",
            "url": u,
            "subject": "Acme",
        }
        for u in urls
    ]
    (tmp_path / "c.json").write_text(json.dumps(claims))
    return str(tmp_path / "c.json")


def test_a_claim_names_its_page_by_address_and_the_check_reads_it_once(web, tmp_path, capsys):
    url = "https://acme.example/pricing"
    assert main(["check", by_url(tmp_path, url, url), "--code-only"]) == 0
    assert web == [url]  # two claims, one page, one fetch
    out = capsys.readouterr().out
    assert out.count("PASS") == 2 and f"{url}  read 20" in out


def test_a_page_that_cannot_be_read_cuts_its_claims_and_says_why(web, tmp_path, capsys):
    assert (
        main(["check", by_url(tmp_path, "https://acme.example/pricing", "https://refused.example/"), "--code-only"])
        == 1
    )
    captured = capsys.readouterr()
    assert "could not read https://refused.example/: the site answered 403" in captured.err
    assert "PASS c1" in captured.out and "CUT  c2" in captured.out
    assert "https://refused.example/ could not be read: the site answered 403" in captured.out


def test_pages_read_for_a_check_are_kept_in_the_ledger_and_not_read_again(web, tmp_path):
    url, ledger = "https://acme.example/pricing", str(tmp_path / "l.json")
    assert main(["check", by_url(tmp_path, url), "--ledger", ledger, "--code-only"]) == 0
    assert main(["check", by_url(tmp_path, url), "--ledger", ledger, "--code-only"]) == 0
    assert web == [url] and [e.url for e in Ledger.load(ledger).values()] == [url]


def test_claims_that_name_no_page_need_a_ledger(web, files, tmp_path, capsys):
    assert main(["check", str(files / "c.json"), "--code-only"]) == 2
    assert 'give each claim a "url"' in capsys.readouterr().err
    assert main(["check", str(files / "c.json"), "--ledger", str(tmp_path / "none.json"), "--code-only"]) == 2
    assert web == []
