"""Strict validation of optional JSON-LD job metadata. All inputs are synthetic."""
from __future__ import annotations

import pytest

from app import page
from app.models import JobMetadata


POSTING = {"@type": "JobPosting", "jobLocationType": "TELECOMMUTE"}


@pytest.mark.parametrize(
    "value",
    [
        "FULL_TIME",
        "PART_TIME",
        "CONTRACTOR",
        "TEMPORARY",
        "INTERN",
        "VOLUNTEER",
        "PER_DIEM",
        "OTHER",
        "full_time",
    ],
)
def test_employment_type_accepts_only_schema_org_values(value):
    meta = page.extract_job_metadata({**POSTING, "employmentType": value})
    assert meta is not None
    assert meta.employment_type == value.upper()


def test_employment_type_accepts_a_list_of_schema_org_values():
    meta = page.extract_job_metadata(
        {**POSTING, "employmentType": ["full_time", "CONTRACTOR"]}
    )
    assert meta is not None
    assert meta.employment_type == "FULL_TIME, CONTRACTOR"


@pytest.mark.parametrize(
    "value",
    ["Permanent", "FULL_TIME, PART_TIME", "", "X" * 500, ["FULL_TIME", "Permanent"], []],
)
def test_employment_type_rejects_anything_else(value):
    meta = page.extract_job_metadata({**POSTING, "employmentType": value})
    assert meta is not None  # other fields still apply
    assert meta.employment_type is None


@pytest.mark.parametrize("currency", ["USD", "EUR", "GBP"])
def test_currency_accepts_three_letters(currency):
    salary = page.extract_job_metadata(
        {**POSTING, "baseSalary": {"currency": currency}}
    ).base_salary
    assert salary is not None
    assert salary.currency == currency


@pytest.mark.parametrize("currency", ["US", "USDD", "123", "U$D", "Currency"])
def test_currency_rejects_anything_else(currency):
    salary = page.extract_job_metadata(
        {**POSTING, "baseSalary": {"currency": currency}}
    ).base_salary
    assert salary is None


@pytest.mark.parametrize(
    "value, expected",
    [(100000, "100000"), ("100000", "100000"), (12.5, "12.5"), ("12.50", "12.50")],
)
def test_amount_accepts_numbers_and_numeric_strings(value, expected):
    salary = page.extract_job_metadata(
        {**POSTING, "baseSalary": {"value": {"minValue": value}}}
    ).base_salary
    assert salary is not None
    assert salary.min == expected


@pytest.mark.parametrize("value", ["about 100", "100 USD", "1,000", True, {}, ""])
def test_amount_rejects_anything_else(value):
    salary = page.extract_job_metadata(
        {**POSTING, "baseSalary": {"value": {"maxValue": value}}}
    ).base_salary
    assert salary is None


@pytest.mark.parametrize("unit", ["HOUR", "DAY", "WEEK", "MONTH", "YEAR"])
def test_salary_unit_accepts_known_units(unit):
    salary = page.extract_job_metadata(
        {**POSTING, "baseSalary": {"value": {"unitText": unit}}}
    ).base_salary
    assert salary is not None
    assert salary.unit == unit


@pytest.mark.parametrize("unit", ["FORTNIGHT", "year", "YEARLY", "X" * 500])
def test_salary_unit_rejects_anything_else(unit):
    salary = page.extract_job_metadata(
        {**POSTING, "baseSalary": {"value": {"unitText": unit}}}
    ).base_salary
    assert salary is None


def test_invalid_field_is_null_while_valid_fields_survive():
    salary = page.extract_job_metadata(
        {
            **POSTING,
            "baseSalary": {
                "currency": "USD",
                "value": {"minValue": "a lot", "maxValue": 150000, "unitText": "YEAR"},
            },
        }
    ).base_salary
    assert salary is not None
    assert salary.currency == "USD"
    assert salary.min is None
    assert salary.max == "150000"
    assert salary.unit == "YEAR"


def test_all_invalid_salary_fields_drop_base_salary_but_not_the_check():
    meta = page.extract_job_metadata(
        {
            **POSTING,
            "baseSalary": {
                "currency": "dollars",
                "value": {"minValue": "a lot", "maxValue": "a lot", "unitText": "annually"},
            },
        }
    )
    assert meta is not None
    assert meta.base_salary is None
    assert meta.is_remote is True


def test_fully_valid_metadata_is_populated():
    meta = page.extract_job_metadata(
        {
            **POSTING,
            "employmentType": "FULL_TIME",
            "baseSalary": {
                "currency": "USD",
                "value": {"minValue": 100000, "maxValue": 150000, "unitText": "YEAR"},
            },
        }
    )
    assert meta is not None
    assert isinstance(meta, JobMetadata)
    assert meta.model_dump() == {
        "base_salary": {
            "currency": "USD",
            "min": "100000",
            "max": "150000",
            "unit": "YEAR",
        },
        "employment_type": "FULL_TIME",
        "is_remote": True,
    }


@pytest.mark.parametrize("value", [None, 7, {"name": "FULL_TIME"}, ["FULL_TIME", None]])
def test_odd_metadata_shapes_never_raise(value):
    meta = page.extract_job_metadata({**POSTING, "employmentType": value})
    assert meta is None or isinstance(meta, JobMetadata)
