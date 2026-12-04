import json
import unittest
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

from sequencer import providers
from sequencer.store import Refused

ROW = {"sender": "sender@fixture.invalid", "recipient": "person@fixture.invalid", "subject": "Fixture résumé",
       "internet_id": "<exact@fixture.invalid>", "body": "Line 1\nRésumé with a space \n\n",
       "parent": "<parent@fixture.invalid>", "thread_id": "thread", "provider_id": None,
       "expected_thread": "thread"}


class ProviderTest(unittest.TestCase):
    def test_gmail_refresh_identity_submit_and_exact_sent_readback(self):
        requests = []

        def request(url, data=None, headers=None):
            requests.append((url, data, headers))
            path = urlsplit(url).path
            if path == "/token":
                self.assertEqual(parse_qs(data.decode())["grant_type"], ["refresh_token"])
                return {"scope": f"{providers.GMAIL_SEND} {providers.GMAIL_READ}", "access_token": "fake-token"}
            if path.endswith("/profile"):
                return {"emailAddress": ROW["sender"], "historyId": "101"}
            if path.endswith("/messages/send"):
                body = json.loads(data)
                self.assertEqual(body["threadId"], "thread")
                self.assertTrue(providers.matches_sent(providers.unb64(body["raw"]), ROW))
                return {"id": "result", "threadId": "thread"}
            if path.endswith("/messages"):
                self.assertEqual(parse_qs(urlsplit(url).query)["labelIds"], ["SENT"])
                return {"messages": [{"id": "result"}]}
            return {"id": "result", "threadId": "thread", "labelIds": ["SENT"], "internalDate": "10000000",
                    "raw": providers.b64(providers.mime(ROW))}

        with patch("sequencer.providers.request_json", side_effect=request):
            gmail = providers.Gmail({"sender": ROW["sender"]},
                                    {"client_id": "c", "client_secret": "s", "refresh_token": "r"})
            self.assertEqual(gmail.submit(ROW).provider_id, "result")
            self.assertEqual(gmail.sent(ROW).at, 10000)
            self.assertIsNone(gmail.sent(ROW | {"expected_thread": "other"}))
            self.assertIsNone(gmail.sent(ROW | {"body": "different"}))
            with self.assertRaises(Refused):
                providers.Gmail({"sender": "wrong@fixture.invalid"},
                                {"client_id": "c", "client_secret": "s", "refresh_token": "r"})
        self.assertEqual(sum(url.endswith("/messages/send") for url, *_ in requests), 1)

    def test_gmail_history_uses_pages_and_ignores_sent(self):
        gmail = object.__new__(providers.Gmail)
        gmail.sender = ROW["sender"]
        gmail.identity = {"historyId": "3"}
        gmail.get = MagicMock(side_effect=[
            {"history": [{"messagesAdded": [{"message": {"id": "in"}}]}], "nextPageToken": "next"},
            {"history": [{"messagesAdded": [{"message": {"id": "out"}}, {"message": {"id": "in"}}]}],
             "historyId": "10"},
        ])
        reply = providers.mime(ROW | {"internet_id": "<reply@fixture.invalid>", "sender": ROW["recipient"],
                                      "recipient": ROW["sender"], "body": "Unsubscribe"})
        gmail.get_message = MagicMock(side_effect=[
            ({"id": "in", "threadId": "thread", "internalDate": "123000"}, reply),
            ({"id": "out", "labelIds": ["SENT"]}, providers.mime(ROW)),
        ])
        self.assertEqual(gmail.scan(None), ("3", []))
        cursor, events = gmail.scan("3")
        self.assertEqual(cursor, "10")
        self.assertEqual(events[0], providers.Inbound("<reply@fixture.invalid>", ROW["recipient"],
                                                     (ROW["parent"], ROW["parent"]), "opt_out", 123, "thread", "in"))
        self.assertEqual(gmail.get_message.call_count, 2)

    def test_zoho_tls_submission_selects_exact_envelope(self):
        zoho = providers.Zoho({"settings": '{"smtp_host":"smtppro.zoho.eu"}', "sender": ROW["sender"]},
                             {"app_password": "fixture-not-a-password"})
        with patch("sequencer.providers.smtplib.SMTP_SSL") as open_smtp:
            smtp = open_smtp.return_value.__enter__.return_value
            smtp.sendmail.return_value = {}
            self.assertEqual(zoho.submit(ROW).provider_id, ROW["internet_id"])
            self.assertEqual(open_smtp.call_args.args, ("smtppro.zoho.eu", 465))
            self.assertTrue(open_smtp.call_args.kwargs["context"].check_hostname)
            self.assertEqual(smtp.login.call_args.args[0], ROW["sender"])
            sender, recipients, raw = smtp.sendmail.call_args.args
            self.assertEqual((sender, recipients), (ROW["sender"], [ROW["recipient"]]))
            self.assertTrue(providers.matches_sent(raw, ROW))

    def test_zoho_uidvalidity_and_exact_sent_lookup(self):
        settings = {"imap_host": "imappro.zoho.eu", "folders": ["INBOX"], "sent_folder": "Sent"}
        zoho = providers.Zoho({"settings": json.dumps(settings), "sender": ROW["sender"]},
                             {"app_password": "fixture-not-a-password"})
        raw = providers.mime(ROW)
        with patch("sequencer.providers.imaplib.IMAP4_SSL") as open_imap:
            imap = open_imap.return_value.__enter__.return_value
            imap.select.return_value = ("OK", [b"2"])
            imap.response.side_effect = lambda key: (key, [b"62" if key == "UIDVALIDITY" else b"4"])
            imap.uid.side_effect = [
                ("OK", [b"3"]),
                ("OK", [(b'1 (UID 3 INTERNALDATE "27-Nov-2026 12:00:00 +0000" BODY[] {0}', raw)]),
            ]
            self.assertEqual(zoho.scan(None), ({"INBOX": [62, 3]}, []))
            with self.assertRaises(Refused):
                zoho.scan({"INBOX": [61, 2]})
            self.assertEqual(zoho.sent(ROW).provider_id, "Sent:62:3")
            self.assertTrue(all(call.kwargs["readonly"] for call in imap.select.call_args_list))
            self.assertEqual(open_imap.call_args.args, ("imappro.zoho.eu", 993))

    def test_readback_refuses_extra_recipients(self):
        raw = providers.mime(ROW).replace(b"Subject:", b"Cc: extra@fixture.invalid\r\nSubject:", 1)
        self.assertFalse(providers.matches_sent(raw, ROW))

    def test_opt_out_uses_authored_text_and_ignores_automatic_or_quoted_requests(self):
        from email.message import EmailMessage
        cases = [
            ("plain", "Hi,\nPlease unsubscribe me.\n> earlier text", "opt_out"),
            ("plain", "Hi\nplease remove me from your mailing list", "opt_out"),
            ("plain", "No me envíen más correos", "opt_out"),
            ("plain", "> STOP\nThanks for your note", "reply"),
            ("plain", "Do not unsubscribe me", "reply"),
            ("html", "<p>Please <b>unsubscribe</b> me.</p>", "opt_out"),
            ("html", '<p>Interested</p><a href="/preferences">Unsubscribe</a>', "reply"),
            ("html", '<p>Thanks</p><div class="gmail_quote"><div>STOP</div></div>', "reply"),
            ("html", "<p>Thanks</p><blockquote><div>STOP</div></blockquote>", "reply"),
        ]
        for subtype, body, expected in cases:
            with self.subTest(body=body):
                msg = EmailMessage()
                msg["From"] = ROW["recipient"]
                msg.set_content(body, subtype=subtype)
                proof = providers.Proof("fixture", at=5)
                self.assertEqual(providers.inbound(msg.as_bytes(), proof, ROW["sender"]).kind, expected)
                msg["Auto-Submitted"] = "auto-replied"
                self.assertEqual(providers.inbound(msg.as_bytes(), proof, ROW["sender"]).kind, "auto_reply")

    def test_auto_reply_and_dsn_are_stops(self):
        auto = providers.mime(ROW | {"sender": ROW["recipient"], "recipient": ROW["sender"]})
        auto = b"Auto-Submitted: auto-replied\r\n" + auto
        self.assertEqual(providers.inbound(auto, providers.Proof("auto", at=5), ROW["sender"]).kind,
                         "auto_reply")
        dsn = b"""From: postmaster@fixture.invalid
Content-Type: multipart/report; report-type=delivery-status; boundary=dsn

--dsn
Content-Type: message/delivery-status

Reporting-MTA: dns; fixture.invalid
Original-Message-ID: <exact@fixture.invalid>

Final-Recipient: rfc822; person@fixture.invalid
Action: failed
Status: 5.1.1

--dsn--
"""
        notice = providers.inbound(dsn, providers.Proof("dsn", at=5), ROW["sender"])
        self.assertEqual((notice.kind, notice.sender, notice.references),
                         ("bounce", ROW["recipient"], (ROW["internet_id"],)))
