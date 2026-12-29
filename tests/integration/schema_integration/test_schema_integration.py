"""
End-to-end integration tests for schema monitoring, inference and evolution.

Each test posts a task to a real ``streamdaq serve`` and reads the files the task writes.
"""

import json
from pathlib import Path
from typing import Any

from utils import (
    RunningApi,
    get_running_streamdaq_api,
    http_post_json,
    required_fields,
    wait_until,
)

from streamdaq.api.utils import API_PREFIX

INPUT_FILENAME = "input.jsonl"
OUTPUT_FILENAME = "output.jsonl"
ALERTS_FILENAME = "output_schema_alerts.jsonl"
OUTPUT_TIMEOUT_SECONDS = 30.0


def _payload(input_params: dict[str, Any], schema_check: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": "schema_task",
            "input": {
                "type": "jsonlines",
                "params": {"path": INPUT_FILENAME, "mode": "streaming", **input_params},
            },
            "output": {"type": "jsonlines", "params": {"filename": OUTPUT_FILENAME}},
            "instant_checks": [
                {
                    "name": "temp_ok",
                    "check_class": "InRange",
                    "params": {"column": "temp", "low": 0, "high": 50},
                }
            ],
            "schema_check": schema_check,
        }
    ]


def _append(work_dir: Path, *lines: str) -> None:
    with (work_dir / INPUT_FILENAME).open("a") as input_file:
        input_file.writelines(f"{line}\n" for line in lines)


def _create(api: RunningApi, payload: list[dict[str, Any]]) -> None:
    status, body = http_post_json(f"{api.base_url}{API_PREFIX}/bulk_create", payload)
    assert status == 201, f"bulk_create failed: {status} {body}"


def _read(path: Path) -> list[dict[str, Any]]:
    # Only whole lines: the task may be writing the last one
    lines = path.read_text().splitlines(keepends=True) if path.exists() else []
    return [json.loads(line) for line in lines if line.endswith("\n")]


def _wait_for_rows(api: RunningApi, filename: str, count: int) -> list[dict[str, Any]]:
    path = api.work_dir / filename
    try:
        wait_until(
            lambda: len(_read(path)) >= count,
            OUTPUT_TIMEOUT_SECONDS,
            f"{filename} to have {count} rows",
        )
    except TimeoutError as e:
        raise AssertionError(f"{e}. Server log:\n{api.server_log()}") from e
    return _read(path)


def _wait_for_row(api: RunningApi, ts: int, contract_version: int) -> dict[str, Any]:
    """The result of the record with this `ts`, once checked against this contract version."""

    def find() -> dict[str, Any] | None:
        for row in _read(api.work_dir / OUTPUT_FILENAME):
            version = row["_streamdaq_metadata"]["contract_version"]
            if (row["ts"], version) == (ts, contract_version):
                return row
        return None

    try:
        return wait_until(
            find, OUTPUT_TIMEOUT_SECONDS, f"ts={ts} on contract version {contract_version}"
        )
    except TimeoutError as e:
        raise AssertionError(f"{e}. Server log:\n{api.server_log()}") from e


class TestSchemaEndToEnd:
    def test_monitoring_splits_valid_records_from_alerts(self, request, tmp_path):
        _append(
            tmp_path,
            '{"ts": 1, "temp": 20}',
            '{"ts": 2, "temp": "hot"}',
            '{"ts": 3}',
            '{"ts": 4, "temp": 21, "extra": 1}',
            "{not json",
            '{"ts": 6, "temp": 99}',
        )
        schema = required_fields({"ts": "int", "temp": "int"})
        with get_running_streamdaq_api(tmp_path, request) as api:
            _create(api, _payload({"schema": schema}, {"include_raw": True}))
            results = _wait_for_rows(api, OUTPUT_FILENAME, 2)
            alerts = _wait_for_rows(api, ALERTS_FILENAME, 4)

        assert sorted((row["ts"], row["temp_ok"]) for row in results) == [(1, True), (6, False)]
        mismatch = {"field": "temp", "kind": "type_mismatch", "expected": "int", "got": "str"}
        expected_alerts = [
            ([mismatch], {"ts": 2, "temp": "hot"}),
            ([{"field": "temp", "kind": "missing"}], {"ts": 3}),
            (
                [{"field": "extra", "kind": "unexpected", "got": "int"}],
                {"ts": 4, "temp": 21, "extra": 1},
            ),
            ([{"kind": "malformed"}], "{not json"),
        ]
        actual_alerts = [(alert["issues"], alert["raw"]) for alert in alerts]
        assert sorted(actual_alerts, key=str) == sorted(expected_alerts, key=str)

    def test_an_inferred_schema_evolves_and_survives_a_restart(self, request, tmp_path):
        evolve = {
            "after_n": 3,
            "policies": [{"field": "sensor_.*", "observed": ["numeric"]}],
        }
        payload = _payload(
            {"infer_schema": {"sample_size": 2, "timeout_seconds": 15}},
            {"on_violations": {"on_unexpected": {"evolve": evolve}}},
        )
        _append(tmp_path, '{"ts": 1, "temp": 20}', '{"ts": 2, "temp": 21}')

        with get_running_streamdaq_api(tmp_path, request) as api:
            _create(api, payload)
            assert "sensor_h" not in _wait_for_row(api, ts=2, contract_version=1)

            # The third new field evolves the schema, and the task is hot-swapped onto it
            _append(
                tmp_path,
                *(json.dumps({"ts": ts, "temp": 22, "sensor_h": 1.5}) for ts in (3, 4, 5)),
            )
            assert _wait_for_row(api, ts=5, contract_version=2)["sensor_h"] == 1.5

        # Only a record the new server reads shows that it resumed on the evolved schema
        _append(tmp_path, '{"ts": 6, "temp": 23, "sensor_h": 2.5}')
        with get_running_streamdaq_api(tmp_path, request) as api:
            row = _wait_for_row(api, ts=6, contract_version=2)
            assert (row["sensor_h"], row["temp_ok"]) == (2.5, True)
