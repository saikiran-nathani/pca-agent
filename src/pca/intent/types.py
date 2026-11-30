"""The requirement types a sentence can be framed as, and the slots each one needs.

WHY: a model asked for "a plan" drifts; a model asked to fill named slots can be checked by
code. A slot left empty becomes a question for the user, never a guess.

DRAFT: decision R1 (the final list of types) is still open with the user. Treat this list as
provisional; changing it only means editing the table below.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RequirementType:
    name: str
    example: str
    required: tuple[str, ...]
    object_slots: tuple[str, ...]  # slots that name things in the project
    pure: tuple[str, ...] = ()  # steps of this type that need no model


def _t(name: str, example: str, required: str, objects: str = "", pure: tuple[str, ...] = ()) -> RequirementType:
    return RequirementType(
        name, example, tuple(required.split(", ")), tuple(objects.split(", ")) if objects else (), pure
    )


REQUIREMENT_TYPES: dict[str, RequirementType] = {
    t.name: t
    for t in (
        _t("fix-bug", "Login returns 500 when the email has a plus sign",
           "where, now, expected", "where"),
        _t("change-behaviour", "Sort search results newest first", "current, new, when"),
        _t("add-field", "Store each user's timezone",
           "entity, field, type, existing_value", "entity", ("add_field",)),
        _t("add-entry-point", "Add GET /orders/{id}/invoice",
           "kind, name, inputs, outputs, who"),
        _t("limit-or-lock",
           "Lock a user's account for 15 minutes after 5 failed login attempts",
           "counted, per, threshold, window, effect, reset", "counted"),
        _t("permission-rule", "Only admins can delete projects",
           "who, action, resource, denied", "resource"),
        _t("validation-rule", "Reject passwords under 12 characters",
           "input, rule, where, error", "where"),
        _t("rename-or-move", "Rename UserService to AccountService",
           "what, new_name, alias", "what", ("rename", "move")),
        _t("config-flag", "Make the lockout time configurable",
           "name, default, where", "where", ("add_setting",)),
        _t("general", "anything else", "spec"),
    )
}
