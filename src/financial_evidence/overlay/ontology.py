"""Canonical ontology ids as the join contract; stdlib only, no network.

Resolution follows the order published on liquilens.in/ontology and is exact,
not ranked:

1. a canonical id that exists in the snapshot;
2. a key, strongest first (CIN, then LEI, then the review slug, then any other
   key in alphabetical order);
3. a reviewed label or alias, compared without case and repeated spaces;
4. a unique normalized legal name, ignoring case, punctuation, a leading
   "the", legal-form words and co-operative spelling.

Two or more matches at any step are "ambiguous" and never guessed. When a row
carries several identifiers, every identifier that resolves must agree, or the
row is a "conflict". Ambiguous, conflicting and unresolved rows go to the
caller's own review queue.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
import json
from pathlib import Path
import re

from ..runtime.contracts import digest

SCHEMA = "liquilens.ontology-snapshot.v1"
KINDS = ("inst", "venue", "instr", "event", "regime", "source", "place")
ID = re.compile(r"(?:%s):[a-z0-9][a-z0-9/._-]{0,190}\Z" % "|".join(KINDS))
KEY_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
STRONG_KEYS = ("cin", "lei", "review_slug")
LEGAL_FORMS = frozenset({
    "limited", "ltd", "private", "pvt", "plc", "inc", "incorporated", "corporation",
    "corp", "company", "co", "llc", "llp", "ag", "sa", "nv", "bv", "gmbh",
})
COOP = re.compile(r"\bco[\s.\-]*op(?:erative)?\b")
MAX_OBJECTS = 1_000_000


def key_order(names):
    strong = [name for name in STRONG_KEYS if name in names]
    return strong + sorted(name for name in names if name not in STRONG_KEYS)


def plain(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def normalize_name(text: str) -> str:
    value = COOP.sub("cooperative", plain(text).replace("&", " and "))
    value = re.sub(r"[^\w\s]", " ", value)
    words = value.split()
    if words and words[0] == "the":
        words = words[1:]
    return " ".join(word for word in words if word not in LEGAL_FORMS)


def key_value(value) -> str:
    return "".join(str(value).split()).casefold()


@dataclass(frozen=True)
class Entity:
    id: str
    kind: str
    label: str
    legal_name: str = ""
    keys: dict = field(default_factory=dict)
    aliases: tuple = ()

    def as_dict(self):
        return {"id": self.id, "kind": self.kind, "label": self.label, "legal_name": self.legal_name,
                "keys": dict(sorted(self.keys.items())), "aliases": list(self.aliases)}


def entity(raw) -> Entity:
    if not isinstance(raw, dict):
        raise ValueError("each ontology object must be an object")
    identifier = raw.get("id")
    if not isinstance(identifier, str) or not ID.match(identifier):
        raise ValueError(f"invalid canonical id: {identifier!r}")
    kind = identifier.split(":", 1)[0]
    if raw.get("kind", kind) != kind:
        raise ValueError(f"{identifier}: kind does not match the id prefix")
    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError(f"{identifier}: label is required")
    keys = raw.get("keys") or {}
    if not isinstance(keys, dict):
        raise ValueError(f"{identifier}: keys must be an object")
    clean = {}
    for name, value in keys.items():
        if not isinstance(name, str) or not KEY_NAME.match(name):
            raise ValueError(f"{identifier}: invalid key name {name!r}")
        if value in (None, ""):
            continue
        if not isinstance(value, (str, int)):
            raise ValueError(f"{identifier}: key {name} must be text")
        clean[name] = str(value).strip()
    aliases = raw.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [part for part in aliases.split("|")]
    if not isinstance(aliases, list) or not all(isinstance(item, str) for item in aliases):
        raise ValueError(f"{identifier}: aliases must be a list of text")
    legal = raw.get("legal_name") or ""
    if not isinstance(legal, str):
        raise ValueError(f"{identifier}: legal_name must be text")
    return Entity(identifier, kind, label.strip(), legal.strip(), clean,
                  tuple(sorted({item.strip() for item in aliases if item.strip()})))


def result(status, query, step=None, ids=(), detail=None):
    value = {"status": status, "query": query, "step": step}
    if status == "resolved":
        value["id"] = ids[0]
    elif ids:
        value["candidates"] = sorted(ids)
    if detail:
        value["detail"] = detail
    return value


class Snapshot:
    """An in-memory, read-only copy of the ontology objects a customer licensed or exported."""

    def __init__(self, objects, *, source="caller"):
        entities = [item if isinstance(item, Entity) else entity(item) for item in objects]
        if len(entities) > MAX_OBJECTS:
            raise ValueError("snapshot exceeds its object allowance")
        self.by_id = {}
        for item in entities:
            if item.id in self.by_id:
                raise ValueError(f"duplicate canonical id: {item.id}")
            self.by_id[item.id] = item
        self.source = source
        self.keys, self.labels, self.names = {}, {}, {}
        for item in entities:
            for name, value in item.keys.items():
                self.keys.setdefault((name, key_value(value)), set()).add(item.id)
            for text in (item.label, *item.aliases):
                self.labels.setdefault(plain(text), set()).add(item.id)
            for text in {item.legal_name or item.label, item.label}:
                normal = normalize_name(text)
                if normal:
                    self.names.setdefault(normal, set()).add(item.id)
        self.key_names = key_order({name for name, _ in self.keys})
        self.sha256 = digest(sorted((item.as_dict() for item in entities), key=lambda row: row["id"]))

    @classmethod
    def load(cls, path):
        path = Path(path)
        suffix = path.suffix.lower()
        if suffix == ".csv":
            with path.open(newline="", encoding="utf-8-sig") as handle:
                objects = []
                for row in csv.DictReader(handle):
                    keys = {name[4:]: value for name, value in row.items() if name and name.startswith("key_")}
                    objects.append({"id": row.get("id"), "kind": row.get("kind") or None,
                                    "label": row.get("label"), "legal_name": row.get("legal_name") or "",
                                    "keys": keys, "aliases": row.get("aliases") or ""})
                for item in objects:
                    if item["kind"] is None:
                        item.pop("kind")
        elif suffix in (".jsonl", ".ndjson"):
            with path.open(encoding="utf-8") as handle:
                objects = [json.loads(line) for line in handle if line.strip()]
        else:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("schema") not in (None, SCHEMA):
                    raise ValueError(f"unsupported snapshot schema: {raw.get('schema')!r}")
                raw = raw.get("objects")
            if not isinstance(raw, list):
                raise ValueError("snapshot JSON must be a list or an object with an objects list")
            objects = raw
        return cls(objects, source=path.name)

    def get(self, identifier):
        return self.by_id.get(identifier)

    def by_key(self, name, value):
        return sorted(self.keys.get((name, key_value(value)), ()))

    def resolve(self, query):
        """Resolve free text: canonical id, then keys, then label or alias, then legal name."""
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            return result("not_found", query, detail="empty or oversized query")
        text = query.strip()
        if ID.match(text):
            return result("resolved", text, "canonical_id", [text]) if text in self.by_id else \
                result("not_found", text, "canonical_id", detail="canonical id is not in this snapshot")
        for name in self.key_names:
            ids = self.by_key(name, text)
            if len(ids) == 1:
                return result("resolved", text, f"key:{name}", ids)
            if ids:
                return result("ambiguous", text, f"key:{name}", ids)
        ids = sorted(self.labels.get(plain(text), ()))
        if len(ids) == 1:
            return result("resolved", text, "label_or_alias", ids)
        if ids:
            return result("ambiguous", text, "label_or_alias", ids)
        normal = normalize_name(text)
        ids = sorted(self.names.get(normal, ())) if normal else []
        if len(ids) == 1:
            return result("resolved", text, "legal_name", ids)
        if ids:
            return result("ambiguous", text, "legal_name", ids)
        return result("not_found", text)

    def resolve_identifiers(self, identifiers):
        """Resolve a row's identifiers; every identifier that resolves must agree."""
        if not isinstance(identifiers, dict):
            raise ValueError("identifiers must be an object")
        attempts = []
        canonical = identifiers.get("canonical_id")
        if canonical not in (None, ""):
            attempts.append(("canonical_id", self.resolve(str(canonical)) if ID.match(str(canonical).strip())
                             else result("not_found", canonical, "canonical_id", detail="not a canonical id")))
        for name in key_order({key for key in identifiers if key not in ("canonical_id", "name")}):
            value = identifiers.get(name)
            if value in (None, ""):
                continue
            ids = self.by_key(name, value)
            status = "resolved" if len(ids) == 1 else "ambiguous" if ids else "not_found"
            attempts.append((f"key:{name}", result(status, str(value), f"key:{name}", ids)))
        name = identifiers.get("name")
        if name not in (None, ""):
            attempts.append(("name", self.resolve(str(name))))
        if not attempts:
            return result("not_found", None, detail="row carries no identifiers")
        resolved = {attempt["id"] for _, attempt in attempts if attempt["status"] == "resolved"}
        if len(resolved) > 1:
            return result("conflict", None, None, sorted(resolved),
                          detail="identifiers on this row resolve to different canonical ids")
        for _step, attempt in attempts:
            if attempt["status"] == "resolved":
                return attempt
        for _step, attempt in attempts:
            if attempt["status"] == "ambiguous":
                return attempt
        return result("not_found", None, detail="no identifier on this row is in the snapshot")

    def review_slug(self, identifier):
        item = self.by_id.get(identifier)
        return item.keys.get("review_slug") if item else None
