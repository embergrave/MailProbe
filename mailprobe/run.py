"""Plan immutable batches and run their desktop SMTP transactions."""
from dataclasses import dataclass, field
from email.parser import BytesHeaderParser
from email.utils import make_msgid
import random
import re
import time

from mailprobe import core
from mailprobe import message
from mailprobe.state import safe_filename


@dataclass
class TemplateRow:
    ref: object
    included: bool = False
    weight: str = "1"
    edits: dict = field(default_factory=dict)
    custom_headers: list[tuple[str, str]] = field(default_factory=list)
    to: str = ""


@dataclass
class AttachmentRow:
    ref: object
    enabled: bool = False
    route: str = "all"
    options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Job:
    name: str
    data: bytes
    to: str
    quick: bool = False
    sender: str | None = None
    edits: tuple = ()
    parts: tuple = ()
    auto_id: str | None = None

    def prepare(self):
        if self.quick:
            return message.quick(self.name, self.data, self.to, self.sender)
        return message.advanced(self.name, self.data, self.to, dict(self.edits), self.parts,
                                auto_id=self.auto_id)


class FormError(core.MailProbeError):
    def __init__(self, message, field, key=None):
        super().__init__(message)
        self.field, self.key = field, key


def positive(value, label, upper=None):
    if (not re.fullmatch(r"[0-9]+", str(value)) or len(str(value)) > 100
            or not (n := int(value)) or (upper is not None and n > upper)):
        limit = f"1–{upper}" if upper is not None else "a positive integer"
        raise core.MailProbeError(f"{label}: enter {limit}.")
    return n


def allocate(weights, count):
    total = sum(weights)
    shares = [divmod(w * count, total) for w in weights]
    counts = [floor for floor, _ in shares]
    remaining = count - sum(counts)
    for i in sorted(range(len(shares)), key=lambda i: (-shares[i][1], i))[:remaining]:
        counts[i] += 1
    return counts


def custom_edits_for(row, raw):
    """Resolve custom names against the same template bytes that will be sent."""
    occupied = [header.name for header in message.headers_for(row.ref.name, raw)]
    occupied.extend(name for name, _ in row.edits.values())
    return message.custom_header_edits(row.custom_headers, occupied)


def build_plan(mode, draft, *, choose=random.choice, check_stop=lambda: None):
    if mode == "quick":
        ref = draft["template"]
        if ref is None:
            raise FormError("Choose a template in the configured folder, or open Options.", "quick_template")
        try:
            message.recipients_for(draft["to"])
        except core.MailProbeError as error:
            raise FormError(str(error), "quick_to") from None
        job = Job(ref.name, ref.read(), draft["to"], True,
                  None if draft["use_template"] else draft["from"])
        try:
            return (job,), job.prepare().warnings
        except core.MailProbeError as error:
            if "From" in str(error):
                raise FormError(str(error), "quick_from") from None
            raise

    try:
        count = positive(draft["quantity"], "Quantity", 99)
    except core.MailProbeError as error:
        raise FormError(str(error), "quantity") from None
    selected = [(k, row) for k, row in draft["templates"].items() if row.included]
    if not selected:
        raise core.MailProbeError("Include at least one template.")
    # Validate included custom drafts even if weighting assigns them no copies.
    source_bytes, custom_edits = {}, {}
    for key, row in selected:
        if not any(name or value for name, value in row.custom_headers):
            continue
        check_stop()
        source_bytes[key] = row.ref.read()
        try:
            custom_edits[key] = custom_edits_for(row, source_bytes[key])
        except message.CustomHeaderError as error:
            raise FormError(f"{safe_filename(row.ref.name)}: {error}", "custom_header",
                            (key, error.index, error.field)) from None
    weights = []
    for key, row in selected:
        try:
            weights.append(positive(row.weight, f"{safe_filename(row.ref.name)} weight"))
        except core.MailProbeError as error:
            raise FormError(str(error), "weight", key) from None
    valid_routes = {k for k, _ in selected} | {"all", "random"}
    pools = {}
    for key, row in draft["attachments"].items():
        check_stop()
        if not row.enabled:
            continue
        if row.route not in valid_routes:
            raise FormError(f"{safe_filename(row.ref.name)}: choose an included template, All or Random, or turn it off.",
                            "placement", key)
        try:
            part = message.build_part(row.ref.name, row.options, row.ref.read())
        except core.MailProbeError as error:
            raise core.MailProbeError(f"{safe_filename(row.ref.name)}: {error}") from None
        pools.setdefault(row.route, []).append(part)

    jobs, warnings, ids = [], dict(), set()
    for (key, row), n in zip(selected, allocate(weights, count)):
        if not n:
            continue
        try:
            message.recipients_for(row.to)
        except core.MailProbeError as error:
            raise FormError(f"{safe_filename(row.ref.name)}: {error}", "advanced_to", key) from None
        check_stop()
        data = source_bytes[key] if key in source_bytes else row.ref.read()
        edits = row.edits | custom_edits.get(key, {})
        fixed = tuple(pools.get("all", ())) + tuple(pools.get(key, ()))
        variants = {}
        for _ in range(n):
            check_stop()
            picked = fixed + ((choose(pools["random"]),) if "random" in pools else ())
            job = Job(row.ref.name, data, row.to, edits=tuple(edits.items()),
                      parts=picked, auto_id=make_msgid(domain="mailprobe.invalid"))
            if picked not in variants:
                try:
                    sample = job.prepare()
                except core.MailProbeError as error:
                    raise core.MailProbeError(f"{safe_filename(row.ref.name)}: {error}") from None
                fixed_id = BytesHeaderParser().parsebytes(sample.raw).get("Message-ID")
                variants[picked] = fixed_id if fixed_id != job.auto_id else None
                warnings.update(dict.fromkeys(sample.warnings))
            pinned_id = variants[picked]
            if pinned_id and pinned_id in ids:
                warnings["A pinned Message-ID repeats in this run. Its submitted value is unchanged."] = None
            if pinned_id:
                ids.add(pinned_id)
            jobs.append(job)
    return tuple(jobs), tuple(warnings)


class Stopping(Exception):
    """A cancel requested before a transaction began."""


def execute(jobs, settings, gap, last_end, cancel, transport, emit, *, clock=time.monotonic):
    """Return one aggregate; individual outcomes contain only safe counts."""
    summary = dict(total=len(jobs), processed=0, accepted=0, partial=0,
                   refused=0, unknown=0, failed=0, stopped=False)
    halt = False
    any_failed = False
    for index, job in enumerate(jobs, start=1):
        if cancel.event.is_set():
            break
        remaining = gap - (clock() - last_end) if last_end is not None else 0
        if remaining > 0:
            emit("status", f"Waiting {remaining:.1f} s before the next email…")
            if cancel.event.wait(remaining):
                break
        if cancel.event.is_set():
            break
        try:
            ready = job.prepare()
        except core.MailProbeError as error:
            any_failed = True
            emit("log", f"{safe_filename(job.name)}: {error}; this copy was not submitted.")
            break
        if cancel.event.is_set():
            break
        emit("status", f"Sending {index}/{len(jobs)} · {safe_filename(job.name)}")
        result = transport.send(settings, ready.sender, ready.recipients, ready.raw,
                                ready.needs_8bit, cancel, lambda event: emit("debug", event))
        last_end = clock()
        if result.status in ("accepted", "partial", "refused", "unknown", "failed", "blocked"):
            summary["processed"] += 1
            summary["failed" if result.status == "blocked" else result.status] += 1
        emit("log", f"{safe_filename(job.name)}: {result.detail}")
        emit("progress", (summary["processed"], len(jobs)))
        if result.fatal or result.status == "stopped":
            halt = result.status == "stopped"
            break
    summary["stopped"] = cancel.event.is_set() or halt
    if summary["unknown"]:
        status = "Unknown acceptance"
    elif summary["stopped"]:
        status = "Stopped"
    elif summary["failed"] or any_failed:
        status = "Failed"
    elif summary["partial"]:
        status = "Partial refusal"
    elif summary["refused"]:
        status = "Refused" if not summary["accepted"] else "Completed with refusals"
    else:
        status = "Accepted"
    return summary | {"status": status}, last_end
