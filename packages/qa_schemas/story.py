"""A story with its acceptance criteria, as DI Definition gives it: the input of scenario drafts.

Only what tests are designed from is kept: key, title, readiness and the
criteria with their ``AC-n`` ids (pdi contract ``story.schema.json``,
``scenario``). Readiness is DI Definition's verdict; ``None`` when the source
does not say (a bare ``source`` object in a file).
"""

from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from qa_schemas.base import SchemaModel

StoryKey = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9]+-[0-9]+$", max_length=64)]
CriterionId = Annotated[str, StringConstraints(pattern=r"^AC-[1-9][0-9]{0,3}$")]
CriterionFormat = Literal["gwt", "ears", "free"]
Readiness = Literal["ready", "not_ready", "needs_attention"]

MAX_CRITERIA = 200
MAX_TEXT = 4000


class AcceptanceCriterion(SchemaModel):
    """One acceptance-criteria unit: a Given/When/Then scenario, an EARS sentence or free text."""

    id: CriterionId
    format: CriterionFormat
    text: Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT)]
    given: tuple[str, ...] = ()
    """GWT: conditions; EARS: state (While/Where)."""
    when: str | None = None
    """GWT: the first action; EARS: the trigger."""
    then: tuple[str, ...] = ()
    """The observable result."""


class Story(SchemaModel):
    key: StoryKey
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    type: str | None = None
    """``story``, ``bug``, ``task``, ... as DI Definition names it."""
    url: str | None = None
    readiness: Readiness | None = None
    blocking: tuple[str, ...] = ()
    """Why it is not ready, in DI Definition's words."""
    criteria: Annotated[tuple[AcceptanceCriterion, ...], Field(max_length=MAX_CRITERIA)] = ()
    unnumbered: tuple[str, ...] = ()
    """Acceptance criteria the source gave without ``AC-n`` ids; scenarios cannot name them."""

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        ids = [c.id for c in self.criteria]
        if len(set(ids)) != len(ids):
            raise ValueError("acceptance criteria ids must be unique")
        return self
