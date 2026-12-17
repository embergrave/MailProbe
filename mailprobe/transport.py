"""Staged, cancelable SMTP transport for the desktop worker (no Tk dependencies)."""

from dataclasses import dataclass
import smtplib
import socket
import ssl
from threading import Event, Lock

from mailprobe.core import (
    TIMEOUT, MailProbeError, SMTPHandshakeError, envelope_address, validate_smtp,
    verified_starttls_auth,
)


@dataclass(frozen=True)
class Outcome:
    """One operation's known recipient counts, never inferred inbox delivery."""

    status: str
    accepted: int = 0
    refused: int = 0
    uncertain: int = 0
    detail: str = ""
    fatal: bool = False


class _Stopped(Exception):
    pass


class CancelToken:
    """Set cancellation immediately; only the worker may send commands or close."""

    def __init__(self):
        self.event = Event()
        self._lock = Lock()
        self._socket = None

    def stop(self):
        self.event.set()
        with self._lock:
            current = self._socket
        if current is not None:
            try:
                current.shutdown(socket.SHUT_RDWR)
            except OSError:
                # A TLS replacement or the worker's cleanup can win this race.
                pass

    def _watch(self, current):
        with self._lock:
            self._socket = current
        if self.event.is_set():
            raise _Stopped

    def _clear(self):
        with self._lock:
            self._socket = None


def frame_data(raw):
    """Preserve SMTP-ready MIME bytes; apply transparency and one DATA terminator."""
    if not isinstance(raw, bytes) or not raw or b"\x00" in raw:
        raise ValueError("Expected non-empty SMTP-ready bytes without NUL.")
    bare = raw.replace(b"\r\n", b"")
    if b"\r" in bare or b"\n" in bare:
        raise ValueError("DATA requires CRLF line endings.")
    framed = raw.replace(b"\r\n.", b"\r\n..")
    if raw.startswith(b"."):
        framed = b"." + framed
    if not framed.endswith(b"\r\n"):
        framed += b"\r\n"
    return framed + b".\r\n"


def _code_suffix(code):
    return f" (SMTP {code})" if type(code) is int and 200 <= code < 600 else ""


def _is_negative(code):
    return type(code) is int and 400 <= code < 600


def _safe_failure(stage, error):
    """Use phase, known error classes and numeric codes, never raw exception text."""
    suffix = _code_suffix(getattr(error, "smtp_code", None))
    if isinstance(error, ssl.SSLCertVerificationError):
        return "TLS certificate or hostname verification failed. Check the endpoint and trusted certificates."
    if isinstance(error, ssl.SSLError):
        return f"{stage}: TLS negotiation failed. Check the endpoint and STARTTLS port."
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return f"SMTP authentication rejected{suffix}. Check the credentials and endpoint region."
    if isinstance(error, SMTPHandshakeError):
        if stage == "STARTTLS" and error.smtp_code is None:
            return "Server did not offer STARTTLS. Check the endpoint and port. No plaintext fallback."
        return f"{stage}: SMTP handshake rejected{suffix}. Check the endpoint and port."
    if isinstance(error, socket.gaierror):
        return f"{stage}: Could not resolve a hostname. Check the SMTP endpoint or network."
    if isinstance(error, TimeoutError):
        return f"{stage}: Timed out. Check the SMTP endpoint and network."
    if isinstance(error, smtplib.SMTPServerDisconnected):
        return f"{stage}: The SMTP connection closed before a usable reply."
    if isinstance(error, smtplib.SMTPResponseException):
        return f"{stage}: SMTP command failed{suffix}. Check the SMTP settings."
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return f"{stage}: The required SMTP extension was unavailable. Check the endpoint and port."
    return f"{stage}: SMTP operation failed. Check the endpoint, port, and network."


class Transport:
    """One authenticated connection per check or attempted copy."""

    def __init__(self, smtp_factory=None):
        # Keeping the hostname in SMTP's constructor also supplies the TLS SNI/check name.
        self._smtp_factory = smtp_factory if smtp_factory is not None else smtplib.SMTP

    def check(self, settings, cancel, emit):
        """Verify this connection and log in without creating a mail transaction."""
        return self._execute(settings, cancel, emit)

    def send(self, settings, sender, recipients, raw, needs_8bit, cancel, emit):
        """Submit one SMTP-ready message using only the explicit envelope."""
        if cancel.event.is_set():
            return Outcome("stopped", detail="Stopped before the SMTP attempt.")
        try:
            envelope_address(sender)
            recipients = tuple(recipients)
            if not recipients or not isinstance(raw, bytes) or (not needs_8bit and not raw.isascii()):
                raise ValueError
            for recipient in recipients:
                envelope_address(recipient)
            framed = frame_data(raw)
        except (AttributeError, MailProbeError, TypeError, ValueError):
            return Outcome("blocked", detail="Invalid SMTP envelope or DATA bytes; nothing was sent.", fatal=True)
        return self._execute(settings, cancel, emit, (sender, recipients, framed, needs_8bit))

    def _execute(self, settings, cancel, emit, delivery=None):
        stage = "SMTP connection"
        smtp = None
        eligible = refused = 0
        payload_started = False
        setup_finished = False

        def phase(name):
            nonlocal stage
            stage = name
            cancel._watch(getattr(smtp, "sock", None))
            emit(name)
            # An event handler or a concurrent Stop may have acted since the first check.
            cancel._watch(getattr(smtp, "sock", None))

        def unknown():
            return Outcome("unknown", refused=refused, uncertain=eligible, fatal=True,
                           detail="Connection ended during DATA without a final reply. "
                                  "Acceptance is unknown. Check before resending.")

        try:
            cancel._watch(None)
            try:
                host, port, username, password = validate_smtp(*settings)
            except (AttributeError, MailProbeError, TypeError, ValueError):
                return Outcome("blocked", detail="Check the SMTP endpoint, port, username and password.", fatal=True)
            context = ssl.create_default_context()
            phase("SMTP connection")
            smtp = self._smtp_factory(host, port, timeout=TIMEOUT)
            verified_starttls_auth(smtp, username, password, context, phase=phase)
            cancel._watch(getattr(smtp, "sock", None))
            setup_finished = True
            if delivery is None:
                return Outcome("accepted", detail="SMTP connection and authentication succeeded. No email sent.")

            sender, recipients, framed, needs_8bit = delivery
            if needs_8bit and not smtp.has_extn("8bitmime"):
                return Outcome("blocked", detail="Server did not offer 8BITMIME after TLS. This copy was not submitted.")
            phase("MAIL FROM")
            code, _ = smtp.mail(sender, ["BODY=8BITMIME"] if needs_8bit else [])
            if _is_negative(code):
                return Outcome("refused", refused=len(recipients),
                               detail=f"SMTP refused the envelope sender{_code_suffix(code)}. No message accepted.")
            if code != 250:
                return Outcome("failed", detail="MAIL FROM did not return SMTP 250. No message accepted.")

            last_refusal = None
            for recipient in recipients:
                phase("RCPT TO")
                code, _ = smtp.rcpt(recipient)
                if code in (250, 251):
                    eligible += 1
                elif _is_negative(code):
                    last_refusal = code
                    refused += 1
                    emit(f"SMTP refused a recipient{_code_suffix(code)}.")
                    if code == 421:
                        # The service is closing; no DATA was attempted, including for prior RCPTs.
                        return Outcome("refused", refused=refused,
                                       detail="SMTP service closed during RCPT TO (SMTP 421). No message accepted.")
                else:
                    return Outcome("failed", refused=refused,
                                   detail="RCPT TO did not return a usable reply. No message accepted.")

            if not eligible:
                return Outcome("refused", refused=refused,
                               detail=f"SMTP refused all recipients{_code_suffix(last_refusal)}. No message accepted.")
            phase("DATA readiness")
            code, _ = smtp.docmd("DATA")
            if code != 354:
                if _is_negative(code):
                    return Outcome("refused", refused=refused + eligible,
                                   detail=f"SMTP refused DATA{_code_suffix(code)}. No message accepted.")
                return Outcome("failed", refused=refused,
                               detail="DATA did not return SMTP 354. The message bytes were not sent.")

            phase("DATA payload")
            # Once writing might have begun, a network error no longer proves nonacceptance.
            payload_started = True
            smtp.send(framed)
            phase("DATA final reply")
            code, _ = smtp.getreply()
            # A Stop concurrent with a reply does not erase the evidence already received.
            if code == 250:
                return Outcome("partial" if refused else "accepted", accepted=eligible, refused=refused,
                               detail=f"SMTP accepted {eligible} recipient(s)"
                                      + (f"; {refused} refused." if refused else ".")
                                      + " Inbox delivery is not guaranteed.")
            if _is_negative(code):
                return Outcome("refused", refused=refused + eligible,
                               detail=f"SMTP refused the message after DATA{_code_suffix(code)}. No message accepted.")
            return unknown()
        except _Stopped:
            if payload_started:
                return unknown()
            return Outcome("stopped", refused=refused,
                           detail="Stopped before the message bytes were written. No message accepted.")
        except (SMTPHandshakeError, OSError, RuntimeError, ValueError) as error:
            if payload_started:
                return unknown()
            if cancel.event.is_set():
                return Outcome("stopped", refused=refused,
                               detail="Stopped before the message bytes were written. No message accepted.")
            return Outcome("failed", refused=refused, detail=_safe_failure(stage, error), fatal=not setup_finished)
        finally:
            cancel._clear()
            if smtp is not None:
                try:
                    # No QUIT round-trip: cleanup cannot undo an observed final 250.
                    smtp.close()
                except OSError:
                    emit("SMTP socket cleanup reported an error.")
