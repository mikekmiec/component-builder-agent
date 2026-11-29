"""Domain models: the workspace the agent builds components in, and what it exports.

These are the data contracts between the agent, the checker, and the
frontend. The frontend's `lib/types.ts` mirrors the serialized shapes.

A workspace is an in-memory set of files with a fixed layout:

    components/<tag>.js     one custom element per file
    components/<tag>.d.ts   its TypeScript declarations (next to the .js, so
                            TypeScript picks them up for that import)
    demos/<tag>.html        a usage example for that element

Nothing touches the real filesystem until an approved export.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

# A valid custom element name: starts with a lowercase letter, has a hyphen,
# no uppercase. (The spec allows more characters; this is a sensible subset.)
TAG_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)+$")
RESERVED_TAGS = {
    "annotation-xml",
    "color-profile",
    "font-face",
    "font-face-src",
    "font-face-uri",
    "font-face-format",
    "font-face-name",
    "missing-glyph",
}
PATH_RE = re.compile(
    r"^(components/(?P<c>[a-z0-9-]+)\.js"
    r"|components/(?P<t>[a-z0-9-]+)\.d\.ts"
    r"|demos/(?P<d>[a-z0-9-]+)\.html)$"
)


def tag_of(match: re.Match[str]) -> str:
    """The element tag a PATH_RE match belongs to."""
    return match.group("c") or match.group("t") or match.group("d")


Severity = Literal["error", "warning"]


class CheckIssue(BaseModel):
    rule: str
    severity: Severity
    message: str
    path: str
    line: int | None = None


class ComponentStatus(BaseModel):
    tag: str
    component_path: str | None
    demo_path: str | None
    types_path: str | None = None
    issues: list[CheckIssue]

    @property
    def errors(self) -> int:
        return sum(1 for i in self.issues if i.severity == "error")


class Export(BaseModel):
    package_name: str
    location: str  # path relative to the export root, for display
    files: list[str]


class Workspace(BaseModel):
    files: dict[str, str] = Field(default_factory=dict)
    exports: list[Export] = Field(default_factory=list)

    @property
    def tags(self) -> list[str]:
        tags = set()
        for path in self.files:
            m = PATH_RE.match(path)
            if m:
                tags.add(tag_of(m))
        return sorted(tags)

    def status(self) -> list[ComponentStatus]:
        from app.tools.checks import check_tag

        return [check_tag(tag, self.files) for tag in self.tags]

    def snapshot(self) -> dict:
        """Serialized form sent to the frontend and the eval graders."""
        components = [s.model_dump(mode="json") for s in self.status()]
        return {
            "files": [
                {"path": p, "content": c, "bytes": len(c.encode())}
                for p, c in sorted(self.files.items())
            ],
            "components": components,
            "error_count": sum(
                1 for c in components for i in c["issues"] if i["severity"] == "error"
            ),
            "exports": [e.model_dump(mode="json") for e in self.exports],
        }
