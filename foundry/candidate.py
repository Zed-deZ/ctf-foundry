"""Shared offline preflight, with no registry or execution capability."""
import re
from dataclasses import dataclass

from .contracts import canonical_uri, encode, entry_contract, normalized, parse, require, sha
from .files import File, public_scan, read_file, safe_path, snapshot


@dataclass(frozen=True)
class Candidate:
    entry: dict
    assets: dict
    fingerprint: str
    claims: set


def inspect(path):
    entry = entry_contract(parse(read_file(path, 1 << 20).data))
    pool = entry["pool"]
    assets = {}
    claims = {("source", canonical_uri(entry["source"]["uri"])),
              ("group", entry["source"]["group"])}
    if pool == "environment":
        declared = {safe_path(a["path"]): a["sha256"] for a in entry["assets"]}
        files = snapshot(path.parent / "assets")
        require(len(declared) == len(entry["assets"]) and
                declared == {k: sha(v.data) for k, v in files.items()}, "asset manifest mismatch")
        assets = {k: File(v.data) for k, v in files.items()}
        public_scan(assets)
        claims.update(("asset", h) for h in declared.values())
        claims.add(("content", sha(encode(sorted(declared.values())))))
        content = {k: entry[k] for k in ("kind", "software", "recipe")}
        content["assets"] = declared
    else:
        fields = entry.get("fields")
        content = entry["statement"] if pool == "exemplar" else fields
        texts = [content] if pool == "exemplar" else [fields["title"], fields["summary"]]
        for text in texts:
            shape = re.sub(r"[\W_]+", "", normalized(text))
            shape = re.sub(r"\d+", "#", shape)
            require(shape, "empty normalized content")
            claims.add(("content", sha(shape.encode())))
    return Candidate(entry, assets, sha(encode(content)), claims)
