"""Offline behavior coverage for the staged SMTP worker boundary."""

import smtplib
import socket
import ssl
from threading import Thread, Event
import unittest
from unittest.mock import patch

import mailprobe.core as mailprobe
from mailprobe.transport import CancelToken, Transport, frame_data


SETTINGS = ("smtp.example.org", 587, "sensitive-user", "sensitive-password")
SENDER = "real-sender@example.org"
RECIPIENTS = ("one@example.org", "two@example.org")
SECRET_REPLY = b"sensitive-password CC: address@example.org /absolute/private/path"
MIME = (b"From: test@example.org\r\nTo: unused@example.org\r\n"
        b"Cc: also-unused@example.org\r\nSubject: Fixture\r\n\r\n"
        b"first\r\n.\r\n.second without final CRLF")


class FakeSocket:
    def __init__(self):
        self.shutdowns = []
        self.interrupted = Event()

    def shutdown(self, direction):
        self.shutdowns.append(direction)
        self.interrupted.set()


class FakeSMTP:
    def __init__(self, replies=None, on=None, extn=None, close_error=False):
        self.replies = {} if replies is None else replies
        self.on = {} if on is None else on
        self.extensions = ({"starttls"}, {"8bitmime"}) if extn is None else extn
        self.close_error = close_error
        self.sock = self.initial_socket = FakeSocket()
        self.tls_socket = FakeSocket()
        self.calls = []
        self.tls = False
        self.last_context = None

    def factory(self, host, port, *, timeout):
        self._run("connect", (host, port, timeout))
        return self

    def _run(self, verb, args=(), default=250):
        self.calls.append((verb, *args))
        if verb in self.on:
            self.on[verb]()
        response = self.replies.get(verb, default)
        if isinstance(response, list):
            response = response.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response, SECRET_REPLY

    def ehlo(self):
        return self._run("EHLO after TLS" if self.tls else "EHLO")

    def has_extn(self, name):
        self.calls.append(("extension", name, self.tls))
        return name in self.extensions[int(self.tls)]

    def starttls(self, *, context):
        self.last_context = context
        result = self._run("STARTTLS", default=220)
        self.tls = True
        self.sock = self.tls_socket
        return result

    def login(self, username, password):
        return self._run("AUTH", (username, password), default=235)

    def mail(self, sender, options):
        return self._run("MAIL FROM", (sender, options))

    def rcpt(self, recipient):
        return self._run("RCPT TO", (recipient,))

    def docmd(self, command):
        return self._run(command, default=354)

    def send(self, data):
        self._run("payload", (data,))

    def getreply(self):
        return self._run("final")

    def sendmail(self, sender, recipients, body):
        self._run("sendmail", (sender, recipients, body))
        return {}

    def close(self):
        self._run("close")
        if self.close_error:
            raise OSError(SECRET_REPLY)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(socket, "create_connection", side_effect=AssertionError("network denied")))
        self.events = []
        self.cancel = CancelToken()

    def send(self, fake, *, recipients=RECIPIENTS, raw=MIME, needs_8bit=False, emit=None):
        return Transport(fake.factory).send(SETTINGS, SENDER, recipients, raw, needs_8bit,
                                            self.cancel, emit if emit is not None else self.events.append)

    def check(self, fake):
        return Transport(fake.factory).check(SETTINGS, self.cancel, self.events.append)

    def verbs(self, fake):
        return [call[0] for call in fake.calls]

    def assert_secret_free(self, result):
        combined = str(result) + str(self.events)
        for secret in (*SETTINGS[2:], *RECIPIENTS, "address@example.org", "/absolute/private/path", "Subject: Fixture"):
            self.assertNotIn(secret, combined)

    def test_connection_authenticates_after_verified_starttls_and_does_not_send(self):
        smtp = FakeSMTP()
        result = self.check(smtp)
        self.assertEqual(result.status, "accepted")
        self.assertEqual(result.accepted, 0)
        self.assertIn("No email sent", result.detail)
        self.assertEqual(self.verbs(smtp), [
            "connect", "EHLO", "extension", "STARTTLS", "EHLO after TLS", "AUTH", "close",
        ])
        self.assertEqual(smtp.calls[0], ("connect", *SETTINGS[:2], mailprobe.TIMEOUT))
        self.assertTrue(smtp.last_context.check_hostname)
        self.assertEqual(smtp.last_context.verify_mode, ssl.CERT_REQUIRED)
        self.assert_secret_free(result)

    def test_missing_starttls_certificate_and_post_tls_ehlo_block_auth(self):
        for smtp in (FakeSMTP(extn=(set(), set())),
                     FakeSMTP({"STARTTLS": ssl.SSLCertVerificationError(1, "sensitive-password")}),
                     FakeSMTP({"EHLO after TLS": 530})):
            with self.subTest(smtp=smtp):
                result = self.check(smtp)
                self.assertEqual(result.status, "failed")
                self.assertTrue(result.fatal)
                self.assertNotIn("AUTH", self.verbs(smtp))
                self.assertNotIn("MAIL FROM", self.verbs(smtp))
                self.assert_secret_free(result)

    def test_auth_failure_is_fatal_and_sanitized(self):
        smtp = FakeSMTP({"AUTH": smtplib.SMTPAuthenticationError(535, SECRET_REPLY)})
        result = self.send(smtp)
        self.assertEqual(result.status, "failed")
        self.assertTrue(result.fatal)
        self.assertIn("535", result.detail)
        self.assertNotIn("MAIL FROM", self.verbs(smtp))
        self.assert_secret_free(result)

    def test_explicit_rcpt_and_data_transparency_not_header_recipients(self):
        smtp = FakeSMTP({"RCPT TO": [250, 251]})
        result = self.send(smtp)
        self.assertEqual((result.status, result.accepted), ("accepted", 2))
        self.assertEqual([c[1] for c in smtp.calls if c[0] == "RCPT TO"], list(RECIPIENTS))
        self.assertIn(("MAIL FROM", SENDER, []), smtp.calls)
        framed = dict((c[0], c[1]) for c in smtp.calls if c[0] == "payload")["payload"]
        self.assertEqual(framed, MIME.replace(b"\r\n.", b"\r\n..") + b"\r\n.\r\n")
        self.assertNotIn("QUIT", self.verbs(smtp))
        self.assertNotIn("sendmail", self.verbs(smtp))
        self.assert_secret_free(result)

    def test_framer_with_first_line_dot_and_existing_crlf(self):
        self.assertEqual(frame_data(b".a\r\n.\r\n"), b"..a\r\n..\r\n.\r\n")
        self.assertEqual(frame_data(b"a\r\n"), b"a\r\n.\r\n")
        for data in (b"", b"a\n", b"a\r", b"a\x00"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                frame_data(data)

    def test_8bit_is_required_from_post_tls_capabilities_before_mail(self):
        raw = MIME + b"\xe9"
        smtp = FakeSMTP(extn=({"starttls", "8bitmime"}, set()))
        blocked = self.send(smtp, raw=raw, needs_8bit=True)
        self.assertEqual(blocked.status, "blocked")
        self.assertFalse(blocked.fatal)
        self.assertNotIn("MAIL FROM", self.verbs(smtp))
        self.assertIn(("extension", "8bitmime", True), smtp.calls)
        capable = FakeSMTP()
        self.assertEqual(self.send(capable, raw=raw, needs_8bit=True).status, "accepted")
        self.assertIn(("MAIL FROM", SENDER, ["BODY=8BITMIME"]), capable.calls)
        no_flag = FakeSMTP()
        self.assertEqual(self.send(no_flag, raw=raw).status, "blocked")
        self.assertEqual(no_flag.calls, [])

    def test_partial_and_all_recipient_refusals(self):
        for codes, expected, attempts_data in (([250, 550], ("partial", 1, 1), True),
                                               ([452, 550], ("refused", 0, 2), False)):
            smtp = FakeSMTP({"RCPT TO": codes})
            result = self.send(smtp)
            self.assertEqual((result.status, result.accepted, result.refused), expected)
            self.assertEqual("DATA" in self.verbs(smtp), attempts_data)
            self.assertFalse(result.fatal)
            self.assert_secret_free(result)

    def test_refusal_before_payload_is_not_unknown(self):
        for replies in ({"MAIL FROM": 550}, {"DATA": 451}):
            smtp = FakeSMTP(replies)
            result = self.send(smtp)
            self.assertEqual((result.status, result.refused, result.uncertain), ("refused", 2, 0))
            self.assertNotIn("payload", self.verbs(smtp))

    def test_unusable_readiness_and_interrupted_rcpt_never_claim_unknown(self):
        for replies in ({"DATA": 250}, {"RCPT TO": TimeoutError("sensitive-password")}):
            smtp = FakeSMTP(replies)
            result = self.send(smtp)
            self.assertEqual((result.status, result.accepted, result.uncertain), ("failed", 0, 0))
            self.assertNotIn("payload", self.verbs(smtp))
            self.assert_secret_free(result)

    def test_explicit_final_negative_is_refusal_not_unknown(self):
        smtp = FakeSMTP({"RCPT TO": [250, 550], "final": 554})
        result = self.send(smtp)
        self.assertEqual((result.status, result.accepted, result.refused, result.uncertain), ("refused", 0, 2, 0))
        self.assertFalse(result.fatal)
        self.assertIn("554", result.detail)
        self.assertEqual(self.verbs(smtp).count("payload"), 1)
        self.assert_secret_free(result)

    def test_payload_or_final_error_is_unknown_preserving_prior_refusal(self):
        for replies in ({"payload": OSError(SECRET_REPLY)}, {"final": TimeoutError()},
                        {"final": smtplib.SMTPServerDisconnected()}, {"final": 354},
                        {"final": -1}):
            smtp = FakeSMTP({"RCPT TO": [250, 550], **replies})
            result = self.send(smtp)
            self.assertEqual((result.status, result.accepted, result.refused, result.uncertain),
                             ("unknown", 0, 1, 1))
            self.assertTrue(result.fatal)
            self.assertIn("Check before resending", result.detail)
            self.assertEqual(self.verbs(smtp).count("payload"), 1)
            self.assert_secret_free(result)

    def test_stop_before_connect_and_during_handshake_never_starts_mail(self):
        self.cancel.stop()
        not_started = FakeSMTP()
        self.assertEqual(self.send(not_started).status, "stopped")
        self.assertEqual(not_started.calls, [])
        for stage in ("connect", "EHLO", "STARTTLS", "AUTH"):
            self.cancel = CancelToken()
            smtp = FakeSMTP(on={stage: self.cancel.stop})
            result = self.send(smtp)
            self.assertEqual(result.status, "stopped")
            self.assertNotIn("MAIL FROM", self.verbs(smtp))
            if stage in ("EHLO", "STARTTLS"):
                self.assertEqual(smtp.initial_socket.shutdowns, [socket.SHUT_RDWR])
            if stage == "AUTH":
                self.assertEqual(smtp.tls_socket.shutdowns, [socket.SHUT_RDWR])

    def test_stop_on_rcpt_preserves_refusal_and_stops_next_command(self):
        smtp = FakeSMTP({"RCPT TO": [550, 250]}, on={"RCPT TO": self.cancel.stop})
        result = self.send(smtp)
        self.assertEqual((result.status, result.refused, result.uncertain), ("stopped", 1, 0))
        self.assertEqual(self.verbs(smtp).count("RCPT TO"), 1)
        self.assertNotIn("DATA", self.verbs(smtp))

    def test_stop_at_data_readiness_has_no_payload_ambiguity(self):
        smtp = FakeSMTP(on={"DATA": self.cancel.stop})
        result = self.send(smtp)
        self.assertEqual((result.status, result.uncertain), ("stopped", 0))
        self.assertNotIn("payload", self.verbs(smtp))
        self.assertEqual(smtp.tls_socket.shutdowns, [socket.SHUT_RDWR])

    def test_stop_during_payload_is_unknown(self):
        smtp = FakeSMTP(on={"payload": self.cancel.stop})
        result = self.send(smtp)
        self.assertEqual((result.status, result.uncertain), ("unknown", 2))
        self.assertNotIn("final", self.verbs(smtp))

    def test_stop_shuts_down_live_socket_and_worker_returns_unknown(self):
        entered = Event()
        outcome = []

        def wait_for_socket_shutdown():
            entered.set()
            self.assertTrue(smtp.tls_socket.interrupted.wait(2))
            raise smtplib.SMTPServerDisconnected()

        smtp = FakeSMTP(on={"final": wait_for_socket_shutdown})
        worker = Thread(target=lambda: outcome.append(self.send(smtp)), daemon=True)
        worker.start()
        self.assertTrue(entered.wait(2))
        self.cancel.stop()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual((outcome[0].status, outcome[0].uncertain), ("unknown", 2))
        self.assertEqual(smtp.tls_socket.shutdowns, [socket.SHUT_RDWR])

    def test_observed_250_survives_concurrent_stop_and_cleanup_failure(self):
        smtp = FakeSMTP(on={"final": self.cancel.stop}, close_error=True)
        result = self.send(smtp)
        self.assertEqual((result.status, result.accepted, result.uncertain), ("accepted", 2, 0))
        self.assertIn("SMTP socket cleanup reported an error.", self.events)
        self.assert_secret_free(result)

    def test_cli_still_uses_raw_sendmail_and_legacy_starttls(self):
        smtp = FakeSMTP()
        with patch.object(mailprobe.smtplib, "SMTP", smtp.factory):
            self.assertEqual(mailprobe.send_raw(*SETTINGS, SENDER, RECIPIENTS, MIME), 0)
        self.assertEqual(self.verbs(smtp), [
            "connect", "EHLO", "extension", "STARTTLS", "EHLO after TLS", "AUTH", "sendmail", "close",
        ])
        self.assertIn(("sendmail", SENDER, RECIPIENTS, MIME), smtp.calls)


if __name__ == "__main__":
    unittest.main()
