"""radar 2 -> radar 3: form entries kept as JSONB
One-way migration.

Revision ID: 7e8597a03a37
Revises: b1fc3e475c02
Create Date: 2026-11-19 13:05:00.000000
"""

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from alembic import op
from sqlalchemy import func, select, text, update
from sqlmodel import Session, SQLModel

from form_fields.jsonb_form_fields import (
    COUNTRY_CODES,
    COUNTRY_OPTIONS,
    FORMS,
    SKIP,
    Skip,
)
from radar_models.radar3 import Country, Option

revision: str = "7e8597a03a37"
down_revision: str | Sequence[str] | None = "b1fc3e475c02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("alembic.runtime.migration")

FormFields = dict[str, str | type[SQLModel] | Skip]
FormCasts = dict[str, Callable[[Any], Any]]
OPTION_ID = f"{Option.__tablename__}.id"
COUNTRY_CODE = f"{Country.__tablename__}.country_code"

TABLES = list(
    dict.fromkeys(
        table
        for model, fields, _ in FORMS.values()
        for table in (model, *(f for f in fields.values() if isinstance(f, type)))
    )
)


def option_fields(model: type[SQLModel]) -> set[str]:
    """The model's fields with a foreign key to option.id."""
    return {
        column.name
        for column in model.__table__.columns
        if any(key.target_fullname == OPTION_ID for key in column.foreign_keys)
    }


def country_fields(model: type[SQLModel]) -> set[str]:
    """The model's fields with a foreign key to country.country_code."""
    return {
        column.name
        for column in model.__table__.columns
        if any(key.target_fullname == COUNTRY_CODE for key in column.foreign_keys)
    }


def parent_field(option_table: type[SQLModel], model: type[SQLModel]) -> str | None:
    """The option table's field pointing at the model's table."""
    for key in option_table.__table__.foreign_keys:
        if key.target_fullname == f"{model.__tablename__}.id":
            return key.parent.name
    return None


def trim(column: Any) -> Any:
    """The column's text with leading and trailing whitespace removed (spaces,
    tabs and line breaks, as Python's str.strip does)."""
    return func.regexp_replace(column, r"^\s+|\s+$", "", "g")


def trim_options(session: Session) -> None:
    """Removes leading and trailing whitespace from every radar 3 option's
    display label and store value."""
    session.execute(
        update(Option).values(
            display_label=trim(Option.display_label),
            store_value=trim(Option.store_value),
        )
    )
    session.flush()


def load_options(session: Session) -> dict[tuple[str, str], int]:
    """Returns every radar 3 option's id, by its option group and store
    value."""
    return {
        (option_group, store_value): option_id
        for option_group, store_value, option_id in session.execute(
            select(Option.option_group, Option.store_value, Option.id)
        )
    }


def load_country_codes(session: Session) -> dict[str, str | None]:
    """Returns the radar 3 country code of each answer in COUNTRY_OPTIONS, by
    the answer. An answer whose label is in COUNTRY_CODES gets the code given
    there (None: the answer names no country), with no lookup in the country
    table. Any other answer's label is looked up by name in the country table,
    and must match a name there exactly: an answer whose label is in neither
    is left out."""
    codes = dict(
        session.execute(select(Country.country_name, Country.country_code)).all()
    )
    found: dict[str, str | None] = {}
    for answer, label in COUNTRY_OPTIONS.items():
        if label in COUNTRY_CODES:
            found[answer] = COUNTRY_CODES[label]
        elif label in codes:
            found[answer] = codes[label]
    return found


def as_store_value(value: Any) -> str:
    """Returns value as text the way PostgreSQL's ->> gives it, which is how
    seed_form_options read each option's store value: text as it is, anything
    else as JSON (1, 1.5, true), with leading and trailing whitespace removed
    to match trim_options."""
    return (value if isinstance(value, str) else json.dumps(value)).strip()


def check_forms() -> None:
    """Checks that every field FORMS maps a key to is a field of that form's
    model, as model_validate ignores a field the model does not have; that
    every option table it maps a key to points at the form's table and has an
    option_id; that every key FORMS gives a cast for is a key it maps and
    does not skip; and that every label COUNTRY_CODES gives a code for is a
    label in COUNTRY_OPTIONS, as one that is not would never be used."""
    unknown_labels = COUNTRY_CODES.keys() - set(COUNTRY_OPTIONS.values())
    if unknown_labels:
        raise ValueError(
            "COUNTRY_CODES has labels that are not in COUNTRY_OPTIONS: "
            + "; ".join(sorted(unknown_labels))
        )

    for form_id, (model, fields, casts) in FORMS.items():
        unknown = {
            key: field
            for key, field in fields.items()
            if isinstance(field, str) and field not in model.model_fields
        }
        if unknown:
            raise ValueError(
                f"form {form_id} maps keys to fields {model.__name__} does not "
                "have: "
                + ", ".join(f"{key} -> {field}" for key, field in unknown.items())
            )

        unlinked = {
            key: table.__name__
            for key, table in fields.items()
            if isinstance(table, type)
            and (
                parent_field(table, model) is None
                or "option_id" not in table.model_fields
            )
        }
        if unlinked:
            raise ValueError(
                f"form {form_id} maps keys to option tables with no key to "
                f"{model.__tablename__} or no option_id: "
                + ", ".join(f"{key} -> {table}" for key, table in unlinked.items())
            )

        copied = {key for key, field in fields.items() if field is not SKIP}
        unused = casts.keys() - copied
        if unused:
            raise ValueError(
                f"form {form_id} has casts for keys it does not map or skips: "
                f"{', '.join(sorted(unused))}"
            )


def option_id(
    entry: Mapping[str, Any],
    key: str,
    value: Any,
    options: dict[tuple[str, str], int],
) -> int:
    """The id of the option value is in key's option group."""
    return options[f"{entry['slug']}.{key}", as_store_value(value)]


def country_code(
    entry: Mapping[str, Any],
    key: str,
    value: Any,
    country_codes: dict[str, str | None],
) -> str | None:
    """The code of the country value names, from load_country_codes; None if
    value names no country."""
    answer = as_store_value(value)
    if answer in country_codes:
        return country_codes[answer]
    where = f"radar 2 entry {entry['id']} ({entry['slug']}) has {key} {value!r}"
    if answer not in COUNTRY_OPTIONS:
        raise ValueError(f"{where}, which is not an answer in COUNTRY_OPTIONS")
    unmatched = [
        label for other, label in COUNTRY_OPTIONS.items() if other not in country_codes
    ]
    raise ValueError(
        f"{where} ({COUNTRY_OPTIONS[answer]}), which is not exactly a name in "
        "the country table: add it to COUNTRY_CODES with its country code, or "
        "None. Every label in COUNTRY_OPTIONS that is in neither: "
        f"{'; '.join(unmatched)}"
    )


def copy_form(
    session: Session,
    form_id: int,
    model: type[SQLModel],
    fields: FormFields,
    casts: FormCasts,
    options: dict[tuple[str, str], int],
    country_codes: dict[str, str | None],
) -> int:
    """Copies form form_id's entries into model's table, one row per entry,
    with each key in the entry's data in the model field fields maps it to,
    other than keys it maps to SKIP, which are left out, cast first if casts
    has a cast for the key, looked up in options if the field holds an option,
    and in country_codes if it holds a country; then adds a row to the option
    table a key is mapped to for each of its answers. Returns how many entries
    it copied."""
    entries = session.execute(
        text("""
        SELECT
            entries.id,
            entries.patient_id,
            forms.slug,
            entries.data
        FROM public.entries
        JOIN public.forms ON forms.id = entries.form_id
        WHERE entries.form_id = :form_id
        ORDER BY entries.patient_id, entries.data->>'date', entries.id
    """),
        {"form_id": form_id},
    ).mappings()

    holds_option = option_fields(model)
    holds_country = country_fields(model)
    rows: list[tuple[SQLModel, list[tuple[type[SQLModel], int]]]] = []
    for entry in entries:
        data = entry["data"] or {}

        unmapped = data.keys() - fields.keys()
        if unmapped:
            raise ValueError(
                f"radar 2 entry {entry['id']} ({entry['slug']}, form {form_id}) has "
                f"fields with no {model.__tablename__} column: "
                f"{', '.join(sorted(unmapped))}"
            )

        row: dict[str, Any] = {"patient_id": entry["patient_id"]}
        answers: list[tuple[type[SQLModel], int]] = []
        for key, field in fields.items():
            if field is SKIP:
                continue
            value = data.get(key)
            if value is not None and key in casts:
                value = casts[key](value)
            if not isinstance(field, str):
                answers += [
                    (field, option_id(entry, key, answer, options))
                    for answer in (value if isinstance(value, list) else [value])
                    if answer is not None
                ]
                continue
            if value is not None and field in holds_option:
                value = option_id(entry, key, value, options)
            elif value is not None and field in holds_country:
                value = country_code(entry, key, value, country_codes)
            row[field] = value

        rows.append((model.model_validate(row), answers))

    session.add_all([copy for copy, _ in rows])
    session.flush()

    session.add_all(
        [
            table.model_validate(
                {parent_field(table, model): copy.id, "option_id": answer_id}
            )
            for copy, answers in rows
            for table, answer_id in answers
        ]
    )
    session.flush()
    return len(rows)


def log_forms_not_copied(session: Session) -> None:
    """Logs each radar 2 form FORMS does not cover, with its count of
    entries."""
    rows = session.execute(
        text("""
        SELECT forms.id, forms.slug, count(entries.id)
        FROM public.forms
        LEFT JOIN public.entries ON entries.form_id = forms.id
        WHERE NOT forms.id = ANY(:copied)
        GROUP BY forms.id, forms.slug
        ORDER BY forms.id
    """),
        {"copied": list(FORMS)},
    ).all()
    for form_id, slug, count in rows:
        log.info(
            "form %d (%s): %s %s not copied, no radar 3 model",
            form_id,
            slug,
            f"{count:,}",
            "entry" if count == 1 else "entries",
        )


def upgrade() -> None:
    check_forms()

    bind = op.get_bind()
    bind.execution_options(schema_translate_map={None: "radar3"})
    try:
        for model in TABLES:
            if model.__table__.name != "clinical_letter":
                model.__table__.create(bind)

        with Session(bind=bind) as session:
            trim_options(session)
            options = load_options(session)
            country_codes = load_country_codes(session)
            for form_id, (model, fields, casts) in reversed(FORMS.items()):
                count = copy_form(
                    session, form_id, model, fields, casts, options, country_codes
                )
                log.info(
                    "%s: %s rows copied from form %d's entries",
                    model.__tablename__,
                    f"{count:,}",
                    form_id,
                )
            log_forms_not_copied(session)
    finally:
        bind.execution_options(schema_translate_map=None)


def downgrade() -> None:
    raise NotImplementedError("One-way migration: RaDaR2 -> RaDaR3.")
