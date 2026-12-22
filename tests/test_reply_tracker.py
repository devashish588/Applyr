"""Follow-up tracker matching (PRD phase 3): pure functions, no Gmail or database."""
from datetime import datetime, timedelta, timezone

from core.services.reply_tracker import Header, header_from_gmail, match, summarise

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


def _o(oid, email, state="draft", created=T0, sent=None, **kw):
    return {"id": oid, "to_email": email, "state": state, "created_at": created, "sent_at": sent, **kw}


def test_header_from_gmail_reads_addresses_and_failures():
    msg = {"id": "m1", "internalDate": str(int(T0.timestamp() * 1000)),
           "payload": {"headers": [{"name": "From", "value": "Asha Rao <Asha@Acme.com>"},
                                   {"name": "To", "value": "me@gmail.com, b@x.io"},
                                   {"name": "Subject", "value": "Re: Backend role"},
                                   {"name": "X-Failed-Recipients", "value": "Gone@Old.com"}]}}
    h = header_from_gmail(msg)
    assert (h.sender, h.recipients, h.subject, h.failed, h.date) == (
        "asha@acme.com", ("me@gmail.com", "b@x.io"), "Re: Backend role", ("gone@old.com",), T0)


def test_draft_becomes_sent_then_replied_by_exact_address_only():
    rows = [_o(1, "asha@acme.com"), _o(2, "ravi@beta.in"), _o(3, "old@gone.com", state="sent", sent=T0)]
    sent = [Header("s1", T0 + timedelta(hours=1), recipients=("asha@acme.com",)),
            Header("s0", T0 - timedelta(days=3), recipients=("ravi@beta.in",))]          # before the draft: not it
    inbox = [Header("i1", T0 + timedelta(days=2), sender="asha@acme.com", subject="Re: Backend role"),
             Header("i2", T0 + timedelta(days=2), sender="hr@beta.in"),                    # same company, other person
             Header("i3", T0 + timedelta(hours=2), sender="mailer-daemon@googlemail.com", failed=("old@gone.com",))]
    changes = {c["id"]: c for c in match(rows, sent, inbox)}
    assert changes[1]["state"] == "replied" and changes[1]["sent_at"] == T0 + timedelta(hours=1)
    assert changes[1]["reply_subject"] == "Re: Backend role"
    assert 2 not in changes                                   # never sent; hr@ is not a reply
    assert changes[3] == {"id": 3, "state": "bounced"}


def test_summary_lists_replies_due_follow_ups_and_unsent_drafts():
    now = T0 + timedelta(days=8)
    rows = [_o(1, "a@x.com", state="replied", sent=T0, replied_at=T0 + timedelta(days=1)),
            _o(2, "b@x.com", state="sent", sent=T0),                                         # 8 days, no reply: due
            _o(3, "c@x.com", state="sent", sent=T0),
            _o(4, "c@x.com", state="draft", created=T0 + timedelta(days=6)),                 # follow-up drafted
            _o(5, "d@x.com", state="sent", sent=now - timedelta(days=2)),                    # too soon
            _o(6, "e@x.com", state="opened", created=now - timedelta(days=3))]               # never sent
    s = summarise(rows, now)
    assert [o["id"] for o in s["replies"]] == [1]
    assert [(o["id"], o["days_waiting"]) for o in s["follow_ups_due"]] == [(2, 8)]
    assert [o["id"] for o in s["not_sent"]] == [6, 4]                                       # oldest first
