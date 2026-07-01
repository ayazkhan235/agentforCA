from gst_agent.ingestion.client_matcher import ClientMatcher, extract_gstins
from gst_agent.models import Client, EmailMessage

CLIENTS = [
    Client(
        code="ABC",
        name="ABC Pvt Ltd",
        gstin="27ABCDE1234F1Z5",
        email_addresses=["accounts@abc.co.in"],
        subject_keywords=["ABC monthly"],
    ),
    Client(
        code="XYZ",
        name="XYZ Industries",
        gstin="29XYZAB5678G1Z2",
        email_addresses=["finance@xyz.com"],
    ),
]


def _email(**kw) -> EmailMessage:
    base = dict(message_id="m1", sender="", subject="", body="")
    base.update(kw)
    return EmailMessage(**base)


def test_extract_gstins():
    assert extract_gstins("party 27ABCDE1234F1Z5 here") == ["27ABCDE1234F1Z5"]
    assert extract_gstins("no gstin") == []


def test_match_by_sender_address():
    m = ClientMatcher(CLIENTS).match(_email(sender="Accounts <accounts@abc.co.in>"))
    assert m.client_code == "ABC" and m.method == "sender" and m.confidence >= 0.95


def test_match_by_gstin_in_body():
    m = ClientMatcher(CLIENTS).match(
        _email(sender="someone@else.com", body="Please file GSTIN 29XYZAB5678G1Z2")
    )
    assert m.client_code == "XYZ" and m.method == "gstin"


def test_match_by_subject_keyword():
    m = ClientMatcher(CLIENTS).match(
        _email(sender="x@else.com", subject="ABC monthly GST data")
    )
    assert m.client_code == "ABC" and m.method == "subject"


def test_learned_sender_wins():
    m = ClientMatcher(CLIENTS, learned_lookup=lambda s: "XYZ").match(
        _email(sender="new-forwarder@gmail.com")
    )
    assert m.client_code == "XYZ" and m.confidence == 1.0


def test_unmatched_is_quarantined_not_guessed():
    m = ClientMatcher(CLIENTS).match(_email(sender="stranger@nowhere.com"))
    assert not m.matched and m.method == "unmatched"


def test_ai_low_confidence_is_quarantined():
    def ai(_email, _clients):
        return "ABC", 0.4  # a guess, but below threshold

    m = ClientMatcher(CLIENTS, threshold=0.8, ai_classify=ai).match(
        _email(sender="ambiguous@shared.com")
    )
    assert not m.matched, "low-confidence AI guess must be quarantined, not filed"


def test_ai_high_confidence_matches():
    def ai(_email, _clients):
        return "ABC", 0.92

    m = ClientMatcher(CLIENTS, threshold=0.8, ai_classify=ai).match(
        _email(sender="ambiguous@shared.com")
    )
    assert m.client_code == "ABC" and m.method == "ai"
