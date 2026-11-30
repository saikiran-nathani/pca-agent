"""Intent: a plain-English requirement becomes a typed frame pointing at real symbols."""

from pca.intent.glossary import Glossary, GlossaryEntry
from pca.intent.resolve import (
    Frame,
    Pick,
    Resolution,
    candidates,
    frame,
    pick,
    resolve,
    structure_check,
)
from pca.intent.types import REQUIREMENT_TYPES, RequirementType

__all__ = [
    "REQUIREMENT_TYPES",
    "Frame",
    "Glossary",
    "GlossaryEntry",
    "Pick",
    "RequirementType",
    "Resolution",
    "candidates",
    "frame",
    "pick",
    "resolve",
    "structure_check",
]
