"""Local MailProbe catalogs and versioned state; no message bytes are persisted."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields, replace
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile


class StateError(ValueError):
    """An actionable state/catalog error safe to show in the UI."""


class FileChanged(StateError):
    """The indexed file is no longer readable as the same regular file."""


_TEMPLATE_TYPES = {".eml", ".mime", ".html", ".htm"}
_HEADER_NAME = re.compile(r"[!-9;-~]+", flags=re.ASCII)
_HISTORY_LIMIT = 50


@dataclass(frozen=True)
class FileStamp:
    dev: int
    ino: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def of(cls, info: os.stat_result) -> FileStamp:
        return cls(info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
                   info.st_ctime_ns)


    def matches_handle(self, handle: FileStamp) -> bool:
        # Windows can report different ctime values for a path and its handle.
        # Both views are still compared exactly against their own snapshots.
        if os.name == "nt":
            handle = replace(handle, ctime_ns=self.ctime_ns)
        return self == handle


def _reparse(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) &
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _regular(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and not _reparse(info)


def _key(path: Path) -> str:
    return os.path.normcase(os.fspath(path))


def safe_filename(name: str) -> str:
    """Don't treat an address-like or control-bearing filename as diagnostic text."""
    if not name or "@" in name or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return "file"
    return name


@dataclass(frozen=True)
class FileRef:
    path: Path
    stamp: FileStamp

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def key(self) -> str:
        return _key(self.path)

    def _check(self) -> None:
        canonical = self.path.parent.resolve(strict=True) / self.path.name
        info = self.path.lstat()
        if _key(canonical) != self.key or not _regular(info) or FileStamp.of(info) != self.stamp:
            raise FileChanged(f"{safe_filename(self.name)} changed. Refresh the folder and try again.")

    def read(self) -> bytes:
        """Read once and compare catalog identity against path and open handle."""
        fd = None
        error = f"{safe_filename(self.name)} is unavailable or changed. Refresh the folder and try again."
        try:
            self._check()
            flags = (os.O_RDONLY | getattr(os, "O_BINARY", 0) |
                     getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
            fd = os.open(self.path, flags)
            before = os.fstat(fd)
            opened = FileStamp.of(before)
            if not _regular(before) or not self.stamp.matches_handle(opened):
                raise FileChanged(error)
            with os.fdopen(fd, "rb") as source:
                fd = None
                data = source.read(self.stamp.size + 1)
                after = os.fstat(source.fileno())
                if not _regular(after) or FileStamp.of(after) != opened or len(data) != self.stamp.size:
                    raise FileChanged(error)
                self._check()
                return data
        except (OSError, RuntimeError):
            raise FileChanged(error) from None
        finally:
            if fd is not None:
                os.close(fd)


def catalog(path: str | Path, templates: bool) -> tuple[FileRef, ...]:
    """List direct regular files without following child symlinks."""
    label = "Templates" if templates else "Attachments"
    try:
        candidate = Path(path)
        if not candidate.is_absolute():
            raise ValueError("Expected absolute folder path.")
        root = candidate.resolve(strict=True)
        with os.scandir(root) as entries:
            refs = []
            for entry in entries:
                if entry.name in {".gitkeep", ".keep"}:
                    continue
                if templates and Path(entry.name).suffix.lower() not in _TEMPLATE_TYPES:
                    continue
                child = root / entry.name
                try:
                    # Windows DirEntry.stat omits the volume and file IDs.
                    info = child.lstat()
                except FileNotFoundError:
                    continue  # concurrently removed; next scan will also omit it
                if _regular(info):
                    refs.append(FileRef(child, FileStamp.of(info)))
    except (OSError, ValueError, RuntimeError):
        raise StateError(f"{label} folder is missing or unreadable. Check Folders in Options.") from None
    return tuple(sorted(refs, key=lambda ref: (ref.name.casefold(), ref.name)))


@dataclass(frozen=True)
class Preferences:
    templates: str
    attachments: str
    gap: float = 1
    debug: bool = False


@dataclass(frozen=True)
class TemplateState:
    ref: FileRef
    included: bool = False
    weight: int = 1
    edits: dict = field(default_factory=dict)
    custom_headers: tuple[tuple[str, str], ...] = ()
    to: str = ""


@dataclass(frozen=True)
class AttachmentState:
    ref: FileRef
    enabled: bool = False
    route: str = "all"
    options: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Setup:
    name: str
    advanced_to: str
    quantity: int
    templates: tuple[TemplateState, ...]
    attachments: tuple[AttachmentState, ...]


@dataclass(frozen=True)
class SetupResolution:
    setup: Setup
    issues: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.issues


def _require(condition: bool) -> None:
    if not condition:
        raise StateError("The record has invalid or unsupported fields.")


def _shape(obj: dict, names: set[str], *, subset: bool = False) -> None:
    _require(isinstance(obj, dict))
    _require(set(obj) <= names if subset else set(obj) == names)


def _one_line(value: str, limit: int, *, nonempty=False, allow_tab=False) -> str:
    _require(isinstance(value, str) and len(value) <= limit)
    _require(not nonempty or bool(value.strip()))
    _require(not any((ord(c) < 32 and (c != "\t" or not allow_tab)) or ord(c) == 127 for c in value))
    return value


def _path(value: str) -> Path:
    path = Path(_one_line(value, 32768, nonempty=True))
    _require(path.is_absolute() and ".." not in path.parts)
    return path


def _decode_preferences(record: dict) -> Preferences:
    _shape(record, {"templates", "attachments", "gap", "debug"})
    for name in ("templates", "attachments"):
        _path(record[name])
    gap = record["gap"]
    _require(type(gap) in (int, float) and 1 <= gap <= 600 and math.isfinite(gap))
    _require(type(record["debug"]) is bool)
    return Preferences(**record)


def _encode_ref(ref: FileRef) -> dict:
    return {"path": os.fspath(ref.path), "stamp": asdict(ref.stamp)}


def _decode_ref(obj: dict) -> FileRef:
    _shape(obj, {"path", "stamp"})
    path = _path(obj["path"])
    _require(path.name not in {"", ".", ".."})
    stamp = obj["stamp"]
    _shape(stamp, {f.name for f in fields(FileStamp)})
    _require(all(type(v) is int for v in stamp.values()) and
             all(stamp[k] >= 0 for k in ("dev", "ino", "size")))
    return FileRef(path, FileStamp(**stamp))


def _decode_edits(edits: dict) -> dict:
    _require(isinstance(edits, dict))
    result = {}
    for identifier, pair in edits.items():
        _require(isinstance(identifier, str) and isinstance(pair, (list, tuple)) and len(pair) == 2)
        name, value = pair
        _one_line(name, 998, nonempty=True)
        prefix, colon, index = identifier.rpartition(":")
        _require(bool(colon and re.fullmatch(r"[0-9]{1,9}", index) and prefix == name.lower()
                      and _HEADER_NAME.fullmatch(name) and prefix != "to"))
        if value is None:
            _require(prefix not in {"from", "subject", "date"})
        else:
            _one_line(value, 16384, allow_tab=True)
        result[identifier] = [name, value]
    return result


def _decode_custom_headers(rows, edits):
    _require(isinstance(rows, (list, tuple)))
    used = {"to", "from", "subject", "date"} | {name.casefold() for name, _ in edits.values()}
    result = []
    for pair in rows:
        _require(isinstance(pair, (list, tuple)) and len(pair) == 2)
        name, value = pair
        _one_line(name, 998, nonempty=True)
        _one_line(value, 16384, nonempty=True)
        key = name.casefold()
        _require(_HEADER_NAME.fullmatch(name) and key not in used)
        used.add(key)
        result.append((name, value))
    return tuple(result)


def _decode_mime(options: dict) -> dict:
    _shape(options, {"disposition", "group", "type", "filename", "cid", "encoding"}, subset=True)
    for value in options.values():
        _one_line(value, 8192)
    if "disposition" in options:
        _require(options["disposition"] in {"", "attachment", "inline"})
    if "group" in options:
        _require(options["group"] in {"mixed", "related"})
    if "encoding" in options:
        _require(options["encoding"] in {"", "base64", "quoted-printable", "7bit", "8bit"})
    return dict(options)


def _encode_setup(record: Setup) -> dict:
    return {
        "name": record.name, "advanced_to": "", "quantity": record.quantity,
        "templates": [{"ref": _encode_ref(row.ref), "included": row.included, "weight": row.weight,
                       "edits": row.edits, "to": row.to,
                       **({"custom_headers": row.custom_headers} if row.custom_headers else {})}
                      for row in record.templates],
        "attachments": [{"ref": _encode_ref(row.ref), "enabled": row.enabled, "route": row.route,
                         "options": row.options} for row in record.attachments],
    }


def _decode_setup(raw: dict) -> Setup:
    _shape(raw, {"name", "advanced_to", "quantity", "templates", "attachments"})
    name = _one_line(raw["name"], 70, nonempty=True)
    _require(name == name.strip())
    destination = _one_line(raw["advanced_to"], 16384)
    quantity = raw["quantity"]
    _require(type(quantity) is int and 1 <= quantity <= 99)
    _require(isinstance(raw["templates"], list) and isinstance(raw["attachments"], list))
    templates = []
    template_keys = set()
    for row in raw["templates"]:
        required = {"ref", "included", "weight", "edits"}
        _shape(row, required | {"custom_headers", "to"}, subset=True)
        _require(required <= set(row))
        ref = _decode_ref(row["ref"])
        _require(ref.key not in template_keys and ref.path.suffix.lower() in _TEMPLATE_TYPES)
        _require(type(row["included"]) is bool and type(row["weight"]) is int and row["weight"] > 0)
        edits = _decode_edits(row["edits"])
        custom = _decode_custom_headers(row.get("custom_headers", ()), edits)
        row_to = _one_line(row["to"], 16384) if "to" in row else destination if row["included"] else ""
        templates.append(TemplateState(ref, row["included"], row["weight"], edits, custom, row_to))
        template_keys.add(ref.key)
    attachments = []
    attachment_keys = set()
    for row in raw["attachments"]:
        _shape(row, {"ref", "enabled", "route", "options"})
        ref = _decode_ref(row["ref"])
        route = _one_line(row["route"], 32768)
        _require(ref.key not in attachment_keys and type(row["enabled"]) is bool and
                 (route in {"all", "random"} or route in template_keys))
        attachments.append(AttachmentState(ref, row["enabled"], route, _decode_mime(row["options"])))
        attachment_keys.add(ref.key)
    return Setup(name, destination, quantity, tuple(templates), tuple(attachments))


def _probe(ref: FileRef) -> None:
    """Check availability/identity without retaining or reading message bytes."""
    ref._check()
    fd = os.open(ref.path, os.O_RDONLY | getattr(os, "O_BINARY", 0) |
                 getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        opened = os.fstat(fd)
        if not _regular(opened) or not ref.stamp.matches_handle(FileStamp.of(opened)):
            raise FileChanged("The file changed.")
        ref._check()
    finally:
        os.close(fd)


def resolve_setup(record: Setup, templates: tuple[FileRef, ...],
                  attachments: tuple[FileRef, ...]) -> SetupResolution:
    """Return a proposed replacement and list of gaps; never change live state."""
    record = _decode_setup(_encode_setup(record))
    issues = []

    def verified(saved, current, label):
        indexed = {ref.key: ref for ref in current}
        result = {}
        for row in saved:
            ref = indexed.get(row.ref.key)
            display = safe_filename(row.ref.name)
            if ref is None:
                issues.append(f"{label} {display}: not in the configured folder.")
                continue
            if ref.stamp != row.ref.stamp:
                issues.append(f"{label} {display}: changed since this setup was saved.")
                continue
            try:
                _probe(ref)
            except (OSError, RuntimeError, FileChanged):
                issues.append(f"{label} {display}: unreadable or changed.")
                continue
            result[ref.key] = replace(row, ref=ref)
        return result

    valid_templates = verified(record.templates, templates, "Template")
    valid_attachments = verified(record.attachments, attachments, "Attachment")
    next_templates = tuple(valid_templates.get(ref.key, TemplateState(ref)) for ref in templates)
    included = {row.ref.key for row in next_templates if row.included}
    next_attachments = []
    for ref in attachments:
        row = valid_attachments.get(ref.key, AttachmentState(ref))
        if row.route not in {"all", "random"}:
            if row.route not in valid_templates:
                issues.append(f"Attachment {safe_filename(ref.name)}: saved target is unavailable; placement disabled.")
                row = AttachmentState(ref, False, "all", row.options)
            elif row.enabled and row.route not in included:
                issues.append(f"Attachment {safe_filename(ref.name)}: saved target is excluded; placement disabled.")
                row = AttachmentState(ref, False, row.route, row.options)
        next_attachments.append(row)
    return SetupResolution(Setup(record.name, record.advanced_to, record.quantity,
                                 next_templates, tuple(next_attachments)), tuple(issues))


_HISTORY_COUNTS = {"total", "processed", "accepted", "partial", "refused", "unknown"}
_HISTORY_FIELDS = {"time", "mode", "detail", "status"} | _HISTORY_COUNTS


def _history_item(record: dict) -> dict:
    _shape(record, _HISTORY_FIELDS)
    result = {}
    for key in ("time", "mode", "detail", "status"):
        value = _one_line(record[key], 255)
        # These summaries are supplied by the controller from safe labels/counts,
        # never address/exception/raw reply fields. Do not keep address-like text.
        result[key] = "file" if "@" in value else value
    for key in _HISTORY_COUNTS:
        _require(type(record[key]) is int and 0 <= record[key] <= 99)
        result[key] = record[key]
    _require(result["processed"] <= result["total"] and
             sum(result[key] for key in ("accepted", "partial", "refused", "unknown"))
             <= result["processed"])
    return result


def _default_directory() -> Path:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "MailProbe"
    root = os.environ.get("XDG_STATE_HOME")
    return (Path(root) if root and Path(root).is_absolute() else Path.home() / ".local" / "state") / "MailProbe"


def _unique_json(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


class Storage:
    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory) if directory is not None else _default_directory()

    def _load(self, area, default, parse):
        try:
            try:
                with (self.directory / f"{area}.json").open(encoding="utf-8") as source:
                    wrapper = json.load(source, object_pairs_hook=_unique_json)
            except FileNotFoundError:
                return default
            _shape(wrapper, {"version", "data"})
            _require(type(wrapper["version"]) is int and wrapper["version"] == 1)
            return parse(wrapper["data"])
        except (OSError, ValueError, RecursionError):
            raise StateError(f"Saved {area} could not be read. MailProbe left the existing file unchanged.") from None

    def _write(self, area, data):
        pending = None
        try:
            self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            # A file opened in the destination directory makes replacement atomic.
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             prefix=f".{area}-", suffix=".tmp",
                                             dir=self.directory, delete=False) as target:
                pending = Path(target.name)
                json.dump({"version": 1, "data": data}, target, ensure_ascii=False, allow_nan=False)
                target.write("\n")
                target.flush()
                os.fsync(target.fileno())
            os.replace(pending, self.directory / f"{area}.json")
        except (OSError, ValueError, RecursionError):
            raise StateError(f"MailProbe could not save {area}. The previous file was left in place.") from None
        finally:
            if pending is not None:
                try:
                    pending.unlink(missing_ok=True)
                except OSError:
                    pass

    def load_preferences(self, defaults: Preferences) -> Preferences:
        return self._load("preferences", defaults, _decode_preferences)

    def save_preferences(self, prefs: Preferences) -> None:
        data = {"templates": os.fspath(prefs.templates), "attachments": os.fspath(prefs.attachments),
                "gap": prefs.gap, "debug": prefs.debug}
        _decode_preferences(data)
        self.load_preferences(prefs)  # do not silently erase a corrupt or newer record
        self._write("preferences", data)

    def load_setups(self) -> tuple[Setup, ...]:
        def parse(raw):
            _require(isinstance(raw, list))
            setups = tuple(_decode_setup(row) for row in raw)
            _require(len({row.name.casefold() for row in setups}) == len(setups))
            return setups
        return self._load("setups", (), parse)

    def save_setup(self, record: Setup, active_name: str | None = None) -> None:
        data = _encode_setup(record)
        _decode_setup(data)
        items = list(self.load_setups())
        for i, existing in enumerate(items):
            if existing.name.casefold() == record.name.casefold():
                if active_name is None or existing.name.casefold() != active_name.casefold():
                    raise StateError("That setup name is in use. Choose another name.")
                items[i] = record
                break
        else:
            items.append(record)
        items.sort(key=lambda item: item.name.casefold())
        self._write("setups", [_encode_setup(row) for row in items])

    def load_history(self) -> tuple[dict, ...]:
        def parse(raw):
            _require(isinstance(raw, list) and len(raw) <= _HISTORY_LIMIT)
            return tuple(_history_item(row) for row in raw)
        return self._load("history", (), parse)

    def append_history(self, record: dict) -> None:
        item = _history_item(record)
        rows = self.load_history()
        self._write("history", [item, *rows[:_HISTORY_LIMIT - 1]])
