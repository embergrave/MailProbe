"""Header editor and MIME construction. No filesystem or SMTP operations."""
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.headerregistry import Address
from email.parser import BytesParser
from email.utils import formatdate, make_msgid, parsedate_to_datetime
import base64
import binascii
import mimetypes
import re
import uuid

from mailprobe import core

CRLF = b"\r\n"
SEP = CRLF * 2
WIRE = policy.SMTP.clone(refold_source="none")
STANDARD = ("Reply-To", "Cc", "Bcc", "Message-ID", "MIME-Version", "Content-Type",
            "Content-Transfer-Encoding", "In-Reply-To", "References", "Sender",
            "Comments", "Keywords", "Content-Language")
PINNED = ("to", "from", "subject", "date")
STRUCTURE = {"content-type", "content-transfer-encoding", "mime-version"}
SINGLETON = {*PINNED, *STRUCTURE, "message-id", "cc", "sender", "reply-to",
             "in-reply-to", "references", "content-id", "content-disposition"}
_FIELD = re.compile(r"^[!-9;-~]+$")
_TOKEN = r"[-A-Za-z0-9!#$%&'*+.^_|~]+" 
_CONTAINER = {"mixed", "related"}


@dataclass(frozen=True)
class Header:
    key: str
    name: str
    value: str
    origin: str = "Imported"


@dataclass(frozen=True)
class Prepared:
    sender: str
    recipients: tuple
    raw: bytes
    needs_8bit: bool
    warnings: tuple = ()


def value_line(value):
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise core.MailProbeError("Header values must be single lines without control characters.")
    return value


def field_name(name):
    if not isinstance(name, str) or not _FIELD.fullmatch(name):
        raise core.MailProbeError("Enter a valid header name (no spaces, colons, or controls).")
    return name


class CustomHeaderError(core.MailProbeError):
    def __init__(self, index, field, reason):
        self.index = index
        self.field = field
        super().__init__(f"Custom header {index + 1}: {reason}")


def custom_header_errors(drafts, occupied):
    """Check incomplete/renamed rows without altering the draft or any wire headers."""
    occupied = {name.casefold() for name in (*PINNED, *occupied)}
    counts = {}
    for name, _ in drafts:
        key = name.casefold()
        counts[key] = counts.get(key, 0) + 1
    errors = {}
    for index, (name, value) in enumerate(drafts):
        if not name and not value:
            continue
        if len(name) > 998 or not _FIELD.fullmatch(name):
            errors[index] = ("name", "Enter a valid name, such as Thread-ID.")
        elif name.casefold() in occupied or counts[name.casefold()] > 1:
            errors[index] = ("name", "That name is already used by another header.")
        elif len(value) > 16384 or not value.strip():
            errors[index] = ("value", "Enter a nonempty header value (at most 16,384 characters).")
        else:
            try:
                value_line(value)
            except core.MailProbeError as error:
                errors[index] = ("value", str(error))
    return errors


def custom_header_edits(drafts, occupied):
    errors = custom_header_errors(drafts, occupied)
    if errors:
        index, (field, reason) = next(iter(errors.items()))
        raise CustomHeaderError(index, field, reason)
    # Rebuild from the current names; deleted rows and past names have no wire keys.
    return {f"{name.lower()}:0": [name, value] for name, value in drafts if name or value}


def _read(name, raw):
    if name.lower().endswith((".html", ".htm")):
        try:
            html = raw.decode("utf-8-sig")
        except UnicodeError:
            raise core.MailProbeError("Standalone HTML must be UTF-8.") from None
        msg = EmailMessage(policy=WIRE)
        msg.set_content(html, subtype="html", cte="quoted-printable")
        raw = msg.as_bytes()
    elif b"\r" not in raw:
        raw = raw.replace(b"\n", CRLF)
    return core.validate_message(raw)


def _blocks(raw):
    head, _, body = raw.partition(SEP)
    blocks = []
    for line in head.split(CRLF):
        if line.startswith((b" ", b"\t")) and blocks:
            name, block = blocks[-1]
            blocks[-1] = (name, block + CRLF + line)
        else:
            name = line.partition(b":")[0].decode("ascii", errors="replace")
            field_name(name)
            blocks.append((name, line))
    return blocks, body


def _parse(raw):
    return BytesParser(policy=WIRE).parsebytes(raw)


def _assemble(blocks, body):
    return CRLF.join(block for _, block in blocks) + SEP + body


def _header(name, value):
    field_name(name)
    value_line(value)
    try:
        return name, policy.SMTP.fold_binary(name, policy.default.header_factory(name, value)).rstrip(CRLF)
    except (ValueError, TypeError, IndexError):
        raise core.MailProbeError(f"{name}: invalid header value.") from None


def _source(name, raw):
    from pathlib import Path
    raw = _read(name, raw)
    blocks, body = _blocks(raw)
    msg = _parse(raw)
    items = []
    seen = {}
    for (header_name, block), (_, value) in zip(blocks, msg.raw_items()):
        key = header_name.lower()
        n = seen.get(key, 0)
        seen[key] = n + 1
        display = str(policy.default.header_factory(header_name, re.sub(r"\r?\n[ \t]+", " ", value)))
        items.append((Header(f"{key}:{n}", header_name, display), block))
    if name.lower().endswith((".html", ".htm")):
        items = [(Header(h.key, h.name, h.value, "Default"), b) for h, b in items]
    defaults = {"to": ("To", ""), "from": ("From", ""), "subject": ("Subject", Path(name).stem),
                "date": ("Date", "Auto"), "message-id": ("Message-ID", "Auto")}
    for key, (header_name, value) in defaults.items():
        if key not in seen:
            items.append((Header(f"{key}:0", header_name, value, "Default"), None))
    items = sorted(items, key=lambda pair: PINNED.index(pair[0].key.split(":")[0])
                   if pair[0].key.split(":")[0] in PINNED else len(PINNED))
    return raw, items


def headers_for(name, raw):
    return tuple(Header(h.key, h.name, "", "Default") if h.key == "to:0" else h
                 for h, _ in _source(name, raw)[1])


def template_sender(name, raw):
    _, _, outgoing = core.prepare_gui_message(_read(name, raw), "preview@example.invalid")
    return str(_parse(outgoing)["From"])


def attachment_defaults(filename):
    guess = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if guess.split("/", 1)[0] in ("multipart", "message"):
        guess = "application/octet-stream"
    return {"disposition": "attachment", "group": "mixed", "type": guess,
            "encoding": "base64", "filename": filename, "cid": ""}


def _part_headers(filename, options):
    opts = attachment_defaults(filename) | options
    disposition, group = opts["disposition"], opts["group"]
    if disposition not in ("attachment", "inline", "") or group not in _CONTAINER:
        raise core.MailProbeError("Invalid attachment disposition or MIME group.")
    encoding = opts["encoding"].lower()
    if encoding not in ("base64", "quoted-printable", "7bit", "8bit", ""):
        raise core.MailProbeError("Unsupported transfer encoding. Use Base64 for binary files.")
    kind = opts["type"].strip() or attachment_defaults(filename)["type"]
    value_line(kind)
    mime = _parse(_assemble([_header("Content-Type", kind)], b""))
    ct = mime["Content-Type"]
    if (not re.fullmatch(rf"{_TOKEN}/{_TOKEN}(?:\s*;.*)?", kind) or ct.defects
            or ct.maintype in ("multipart", "message")):
        raise core.MailProbeError("Enter a valid attachment Content-Type for one file.")
    display = value_line(opts["filename"])
    cid = value_line(opts["cid"]).strip()
    if cid:
        if not re.fullmatch(r"<?[^\s<>@]+@[^\s<>@]+>?", cid) or cid.startswith("<") != cid.endswith(">"):
            raise core.MailProbeError("Content-ID must look like image@example.com or <image@example.com>.")
        cid = f"<{cid.strip('<>')}>"
    msg = EmailMessage(policy=policy.SMTP)
    msg["Content-Type"] = ct
    if disposition:
        msg.add_header("Content-Disposition", disposition, **({"filename": display} if display else {}))
    if cid:
        msg["Content-ID"] = cid
    if encoding:
        msg["Content-Transfer-Encoding"] = encoding
    headers, _ = _blocks(msg.as_bytes())
    return opts, headers


def part_preview(filename, options):
    _, headers = _part_headers(filename, options)
    return CRLF.join(block for _, block in headers).decode("ascii", errors="replace")


def _line_class(payload, allow_8bit):
    if b"\x00" in payload or any(len(line) > 998 for line in payload.split(CRLF)):
        raise core.MailProbeError("Payload has a NUL byte or a line over 998 bytes. Use Base64.")
    stripped = payload.replace(CRLF, b"")
    if b"\r" in stripped or b"\n" in stripped:
        raise core.MailProbeError("Payload requires CRLF lines for this encoding. Use Base64.")
    if not allow_8bit and not payload.isascii():
        raise core.MailProbeError("Payload needs 8bit, quoted-printable, or Base64.")


def build_part(filename, options, data):
    opts, headers = _part_headers(filename, options)
    cte = opts["encoding"].lower()
    if cte == "base64":
        payload = base64.encodebytes(data).replace(b"\n", CRLF)
        # MIME boundary framing supplies the line ending after the final Base64 line.
        payload = payload.removesuffix(CRLF)
    elif cte == "quoted-printable":
        payload = binascii.b2a_qp(data, istext=False, quotetabs=True).replace(b"\r\n", b"\n").replace(b"\n", CRLF)
    else:
        _line_class(data, cte == "8bit")
        payload = data
    return opts["group"], _assemble(headers, payload)


def _validate_wire(raw):
    core.validate_message(raw)
    top, payload = _blocks(raw)
    if any(not block.isascii() for _, block in top):
        raise core.MailProbeError("Raw UTF-8 headers aren't supported. Use encoded MIME headers.")
    _line_class(raw, True)
    for part in _parse(raw).walk():
        for key, value in part.raw_items():
            if any(ord(c) < 32 or ord(c) >= 127
                   for c in re.sub(r"\r?\n[ \t]+", " ", value).replace("\t", "")):
                raise core.MailProbeError(f"{key}: unsupported raw bytes in header.")
        for key in SINGLETON:
            if len(part.get_all(key, ())) > 1:
                raise core.MailProbeError(f"{key}: duplicate singleton header.")
        for key in ("Content-Type", "Content-Disposition"):
            if getattr(part.get(key), "defects", ()):
                raise core.MailProbeError(f"{key}: invalid MIME header.")
        cte = str(part.get("Content-Transfer-Encoding", "")).strip().lower()
        if cte not in ("", "7bit", "8bit", "base64", "quoted-printable"):
            raise core.MailProbeError("Content-Transfer-Encoding: unsupported; use Base64 for binary content.")
        wire_part = part.as_bytes(policy=WIRE).partition(SEP)[2]
        if cte in ("", "7bit") and not wire_part.isascii():
            raise core.MailProbeError("Content-Transfer-Encoding: non-ASCII content needs 8bit, Base64, or quoted-printable.")
        if part.is_multipart():
            if cte not in ("", "7bit", "8bit"):
                raise core.MailProbeError("Content-Transfer-Encoding conflicts with multipart/body structure.")
            continue
        part.get_payload(decode=True)
        if part.defects:
            raise core.MailProbeError("Invalid MIME transfer encoding in source part.")
        if cte == "base64":
            try:
                base64.b64decode(b"".join(wire_part.split()), validate=True)
            except ValueError:
                raise core.MailProbeError("Content-Transfer-Encoding: malformed Base64 payload.") from None
        if cte == "quoted-printable" and re.search(rb"=(?![0-9A-Fa-f]{2}|\r\n)", wire_part):
            raise core.MailProbeError("Content-Transfer-Encoding: malformed quoted-printable payload.")
    return not payload.isascii()


def envelope(value):
    value = core.envelope_address(value)
    try:
        parsed = Address(addr_spec=value)
        if not parsed.username or not parsed.domain:
            raise ValueError
    except (ValueError, TypeError):
        raise core.MailProbeError("Use bare ASCII envelope addresses, such as sender@example.com.") from None
    return value


def recipients_for(value):
    value_line(value)
    return tuple(envelope(item) for item in core.envelope_recipients(value))


def quick(name, raw, entered_to, override=None):
    recipients_for(entered_to)
    sender, recipients, outgoing = core.prepare_gui_message(_read(name, raw), entered_to, override)
    blocks, body = _blocks(outgoing)
    bcc = any(key.lower() == "bcc" for key, _ in blocks)
    if bcc:
        outgoing = _assemble([(k, b) for k, b in blocks if k.lower() != "bcc"], body)
    warnings = ("Bcc stripped; only entered To is used for delivery.",) if bcc else ()
    return Prepared(envelope(sender), tuple(recipients), outgoing, _validate_wire(outgoing), warnings)


def _same_type(proposed, actual):
    a, b = (_parse(_assemble([_header("Content-Type", v)], b""))["Content-Type"]
            for v in (proposed, actual))
    if a.defects or a.content_type != b.content_type:
        return False
    def normalized(h):
        return {k: str(v).lower() if k in {"charset", "type"} else str(v)
                for k, v in h.params.items()}
    left, right = normalized(a), normalized(b)
    # No charset means US-ASCII for text/plain. Other cases need real parameters.
    if a.content_type == "text/plain":
        left.setdefault("charset", "us-ascii")
        right.setdefault("charset", "us-ascii")
    return left == right


def _entity_type(entity):
    return _parse(entity).get_content_type()


def _wrap(group, parts, boundary=None, start=None):
    boundary = boundary or "mp-" + uuid.uuid4().hex
    if not re.fullmatch(r"[0-9A-Za-z'()+_,./:=? -]{1,70}", boundary) or boundary.endswith(" "):
        raise core.MailProbeError("Content-Type: invalid MIME boundary.")
    delimiter = b"--" + boundary.encode("ascii")
    if any(line.startswith(delimiter) for part in parts for line in part.split(CRLF)):
        raise core.MailProbeError("Content-Type: boundary conflicts with contained MIME bytes.")
    value = f'multipart/{group}; boundary="{boundary}"'
    if group == "related":
        root = next((p for p in parts if str(_parse(p)["Content-ID"]) == start), None) if start else parts[0]
        if root is None:
            raise core.MailProbeError("Content-Type: related start refers to an unavailable part.")
        value += f'; type="{_entity_type(root)}"'
        if start:
            if not re.fullmatch(r"<[^<>\s@]+@[^<>\s@]+>", start):
                raise core.MailProbeError("Content-Type: invalid related start Content-ID.")
            value += f'; start="{start}"'
    payload = b"".join(delimiter + CRLF + p + CRLF for p in parts) + delimiter + b"--" + CRLF
    out = [_header("Content-Type", value)]
    if not payload.isascii():
        out.append(_header("Content-Transfer-Encoding", "8bit"))
    return _assemble(out, payload)


def _entity(blocks, body):
    content = [(k, b) for k, b in blocks if k.lower().startswith("content-")]
    if not content:
        content = [_header("Content-Type", "text/plain; charset=us-ascii")]
    return _assemble(content, body)


def _children_and_header(entity, group):
    msg = _parse(entity)
    if msg.get_content_type() != f"multipart/{group}":
        return None, msg
    return [part.as_bytes(policy=WIRE) for part in msg.iter_parts()], msg


def _with_attachments(entity, attachments, requested_type):
    related = [part for group, part in attachments if group == "related"]
    mixed = [part for group, part in attachments if group == "mixed"]
    requested = (_parse(_assemble([_header("Content-Type", requested_type)], b""))
                 if requested_type else None)
    boundary = requested.get_boundary() if requested is not None else None
    existing, _ = _children_and_header(entity, "mixed")
    if existing is not None:
        main, *siblings = existing
        # Keep preamble/epilogue and original boundary only when path isn't rebuilt.
        # Descendant entities and their original content are retained.
    else:
        main, siblings = entity, []
    if related:
        children, related_source = _children_and_header(main, "related")
        top_related = not mixed and existing is None
        source_start = related_source.get_param("start") if children else None
        requested_start = requested.get_param("start") if top_related and requested is not None else None
        main = _wrap("related", (children or [main]) + related,
                     boundary if top_related else None, requested_start or source_start)
    if mixed or existing is not None:
        main = _wrap("mixed", [main] + siblings + mixed, boundary)
    return main


def advanced(name, raw, entered_to, edits, parts, *, auto_date=None, auto_id=None):
    recipients = recipients_for(entered_to)
    original, items = _source(name, raw)
    _, body = _blocks(original)
    rows = {h.key: (h, block) for h, block in items}
    for key, change in edits.items():
        label, value = change
        field_name(label)
        if value is not None:
            value_line(value)
        if label.lower() in PINNED and value is None:
            raise core.MailProbeError(f"{label}: required header cannot be removed.")
        base = rows.get(key)
        if base and label.lower() != base[0].name.lower():
            raise core.MailProbeError("Saved header edit no longer matches the template.")
        rows[key] = (Header(key, label, value, "Edited"), None)
    out, explicit, warnings = [], {}, []
    for header, block in rows.values():
        label, value = header.name, header.value
        k = label.lower()
        if k in STRUCTURE and header.origin == "Edited":
            explicit[k] = value
        if k == "bcc" and value is not None:
            if "Bcc stripped; only entered To is used for delivery." not in warnings:
                warnings.append("Bcc stripped; only entered To is used for delivery.")
        if k in ("to", "bcc") or value is None:
            continue
        if value == "Auto" and k == "date":
            value, block = auto_date or formatdate(localtime=False), None
        elif value == "Auto" and k == "message-id":
            value, block = auto_id or make_msgid(domain="mailprobe.invalid"), None
        if k in ("subject", "date") and not value.strip():
            raise core.MailProbeError(f"{label}: enter a value.")
        if k == "date":
            try:
                parsedate_to_datetime(value)
            except (TypeError, ValueError, OverflowError):
                raise core.MailProbeError("Date: enter a valid mail date or Auto.") from None
        if k == "message-id" and not re.fullmatch(r"<[^<>\s@]+@[^<>\s@]+>", value):
            raise core.MailProbeError("Message-ID: use <id@example.com> or Auto.")
        if not value and k not in {"from", "subject", "date"} and block is None:
            continue
        if k == "from" and not value.strip():
            raise core.MailProbeError("From: enter a valid sender for this template.")
        if k == "dkim-signature":
            warnings.append("Header or attachment edits can invalidate an imported DKIM signature.")
        out.append((label, block) if block else _header(label, value))
    out.insert(0, _header("To", ", ".join(recipients)))
    original_message = _parse(original)
    old_ct = str(original_message.get("Content-Type", "text/plain"))
    old_cte = str(original_message.get("Content-Transfer-Encoding", "7bit")).lower()
    if not parts:
        if "content-type" in explicit:
            value = explicit["content-type"] or "text/plain"
            if not _same_type(value, old_ct):
                raise core.MailProbeError("Content-Type: override conflicts with the original MIME body.")
        if "content-transfer-encoding" in explicit:
            value = (explicit["content-transfer-encoding"] or "7bit").lower()
            if value != old_cte:
                raise core.MailProbeError("Content-Transfer-Encoding: override conflicts with the original encoded body.")
    else:
        body_structure = {"content-type", "content-transfer-encoding"}
        original_structure = [(k, b) for k, b in _blocks(original)[0] if k.lower() in body_structure]
        for key in body_structure:
            if sum(k.lower() == key for k, _ in original_structure) > 1:
                raise core.MailProbeError(f"{key}: duplicate singleton in the original MIME body.")
        entity_fields = [(k, b) for k, b in out if k.lower().startswith("content-")
                         and k.lower() not in body_structure]
        entity = _entity(original_structure + entity_fields, body)
        root = _with_attachments(entity, parts, explicit.get("content-type"))
        actual_type = str(_parse(root)["Content-Type"])
        if "content-type" in explicit and (not explicit["content-type"] or not _same_type(explicit["content-type"], actual_type)):
            raise core.MailProbeError("Content-Type: override conflicts with the generated multipart body.")
        if "content-transfer-encoding" in explicit:
            value = (explicit["content-transfer-encoding"] or "").lower()
            if value not in ("", "7bit", "8bit") or (value != "8bit" and not root.isascii()):
                raise core.MailProbeError("Content-Transfer-Encoding: override conflicts with the multipart body.")
        wrapper_headers, body = _blocks(root)
        out = [(k, b) for k, b in out if not k.lower().startswith("content-")]
        if "content-type" in explicit:
            wrapper_headers = [(k, b) for k, b in wrapper_headers if k.lower() != "content-type"]
            wrapper_headers.insert(0, _header("Content-Type", explicit["content-type"]))
        if "content-transfer-encoding" in explicit:
            wrapper_headers = [(k, b) for k, b in wrapper_headers if k.lower() != "content-transfer-encoding"]
            if explicit["content-transfer-encoding"]:
                wrapper_headers.append(_header("Content-Transfer-Encoding", explicit["content-transfer-encoding"]))
        out.extend(wrapper_headers)
        if "mime-version" in explicit and explicit["mime-version"] != "1.0":
            raise core.MailProbeError("MIME-Version: added parts require MIME-Version 1.0.")
        if not any(k.lower() == "mime-version" for k, _ in out):
            out.append(_header("MIME-Version", "1.0"))
    if "mime-version" in explicit and explicit["mime-version"] not in ("1.0", None):
        raise core.MailProbeError("MIME-Version: use 1.0.")
    outgoing = _assemble(out, body)
    sender, _, _ = core.prepare_gui_message(outgoing, entered_to)
    return Prepared(envelope(sender), recipients, outgoing, _validate_wire(outgoing), tuple(warnings))
