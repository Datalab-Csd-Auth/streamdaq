import pytest
from fastapi.testclient import TestClient

from streamdaq.api.models import TaskConfig, TaskMetadata
from streamdaq.api.routes import get_session
from streamdaq.schema.base import SchemaContract
from unit.api.conftest import app, make_mock_session, test_session

client = TestClient(app)


@pytest.fixture(autouse=True)
def clear_tasks_store():
    # Setup: clear tasks before test
    test_session.get_tasks_store().clear()
    yield
    # Teardown: clear tasks after test
    test_session.get_tasks_store().clear()
    app.dependency_overrides.clear()


def test_create_task_invalid_measure_in_window_checks():
    payload = {
        "name": "My Task",
        "input": {"type": "kafka", "params": {}},
        "output": {"type": "jsonlines", "params": {}},
        "window_checks_config": {
            "window": {"type": "sliding", "params": {}},
            "checks": [
                {
                    "name": "test_check",
                    "measure": {
                        "type": "InRangeCount",
                        "params": {"column": "age"},
                    },  # missing low/high
                    "must_be": ">0",
                }
            ],
        },
    }
    response = client.post("/api/v1/bulk_create", json=[payload])
    assert response.status_code == 400
    assert "Invalid params for InRangeCount" in response.json()["detail"]


def test_create_task_invalid_instant_check():
    payload = {
        "name": "My Task 2",
        "input": {"type": "kafka", "params": {}},
        "output": {"type": "jsonlines", "params": {}},
        "instant_checks": [
            {
                "name": "test_instant",
                "check_class": "InRange",
                "params": {"column": "age"},  # missing low/high
            }
        ],
    }
    response = client.post("/api/v1/bulk_create", json=[payload])
    assert response.status_code == 400
    assert "Invalid params for InRange" in response.json()["detail"]


def test_create_task_valid():
    mock_session = make_mock_session()
    app.dependency_overrides[get_session] = lambda: mock_session

    io_skeleton = {
        "input": {"type": "kafka", "params": {}},
        "output": {"type": "jsonlines", "params": {}},
    }
    window_checks = {
        "window_checks_config": {
            "windowby_column": "age",
            "window": {"type": "sliding", "params": {}},
            "checks": [
                {
                    "name": "mean_ok",
                    "measure": {"type": "Mean", "params": {"column": "age"}},
                    "must_be": "[0, 100]",
                }
            ],
        },
    }
    instant_checks = {
        "instant_checks": [
            {
                "name": "test_instant",
                "check_class": "InRange",
                "params": {"column": "age", "low": 0, "high": 100},
            }
        ]
    }

    valid_payload_only_window_checks = {
        "name": "Window Only",
        "wait_for_late": 5,
        **io_skeleton,
        **window_checks,
    }
    valid_payload_only_instant_checks = {
        "name": "Instant Only",
        "wait_for_late": 5,
        **io_skeleton,
        **instant_checks,
    }
    valid_payload_window_instant_checks = {
        "name": "Window and Instant",
        **io_skeleton,
        **window_checks,
        **instant_checks,
    }

    response = client.post(
        "/api/v1/bulk_create",
        json=[
            valid_payload_only_window_checks,
            valid_payload_only_instant_checks,
            valid_payload_window_instant_checks,
        ],
    )
    assert response.status_code == 201
    assert response.json()["task_ids"] == ["Window Only", "Instant Only", "Window and Instant"]

    # Each new task name is dispatched to register_task (persistence + spawn live there)
    registered_names = [call.args[0].name for call in mock_session.register_task.call_args_list]
    assert registered_names == ["Window Only", "Instant Only", "Window and Instant"]


def test_delete_task_removes_everything_stored_for_it():
    config = TaskConfig(
        name="gone",
        input={"type": "jsonlines", "params": {"path": "x"}},
        output={"type": "jsonlines", "params": {"filename": "out.jsonl"}},
        schema_check={},
    )
    stores = {
        test_session.get_tasks_store: config,
        test_session.get_metadata_store: TaskMetadata(version=1),
        test_session.get_contracts_store: SchemaContract(fields={}),
    }
    for get_store, value in stores.items():
        get_store()["gone"] = value

    assert client.delete("/api/v1/tasks/gone").status_code == 204
    assert [name for name in stores if "gone" in name()] == []


def test_delete_an_unknown_task_is_not_found():
    assert client.delete("/api/v1/tasks/unknown").status_code == 404


def test_config_options_list_what_a_schema_policy_accepts():
    options = client.get("/api/v1/config/options").json()
    assert options["policy_conditions"] == ["expected", "field", "observed"]
    assert options["policy_types"] == ["bool", "float", "int", "json", "null", "str"]
    assert options["policy_groups"] == ["any", "numeric", "scalar"]
