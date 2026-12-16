"""Component initialization validates real schema data before binding callbacks."""
import json

from jsonschema.exceptions import SchemaError
import pytest

from ai_formation import spec_registry
from routers import ai_formation as formation


def forbidden_runtime_effect(*args, **kwargs):
    raise AssertionError('Catalog initialization must not execute a runtime callback')


@pytest.fixture(autouse=True)
def preserve_component_inputs(monkeypatch):
    previous = dict(formation._state)
    spec_registry._schemas.cache_clear()
    try:
        yield
    finally:
        formation._state.clear()
        formation._state.update(previous)
        spec_registry._schemas.cache_clear()


def initialize(callback):
    formation.init_ai_formation_router(
        get_db=callback, release_db=callback, get_session_user=callback, is_admin=callback,
    )


def test_cold_initialization_materializes_complete_catalog_before_binding(monkeypatch):
    paths = sorted(spec_registry.SPECS_ROOT.glob('batch_*/schemas/*.json'))
    assert len(paths) == 132
    expected = {path.name.removesuffix('.schema.json'): json.loads(path.read_text()) for path in paths}
    assert len(expected) == len(paths) and spec_registry._schemas.cache_info().currsize == 0
    monkeypatch.setenv('SUNDAY_SCHOOL_AI_FORMATION_ENABLED', 'false')
    initialize(forbidden_runtime_effect)
    assert spec_registry._schemas.cache_info().currsize == 1
    assert formation._enabled() is False
    assert all(formation._state[name] is forbidden_runtime_effect
               for name in ('get_db', 'release_db', 'get_session_user', 'is_admin'))
    actual = {entry['key']: entry['schema'] for entry in spec_registry.schema_catalog(include_schema=True)}
    assert actual == expected


def test_invalid_catalog_cannot_replace_existing_runtime_bindings(monkeypatch, tmp_path):
    initialize(forbidden_runtime_effect)
    previous = dict(formation._state)
    schemas = tmp_path / 'batch_01' / 'schemas'
    schemas.mkdir(parents=True)
    dialect = 'https://json-schema.org/draft/2020-12/schema'
    (schemas / 'a-valid.schema.json').write_text(json.dumps({'$schema': dialect, 'type': 'object'}))
    (schemas / 'z-invalid.schema.json').write_text(json.dumps({'$schema': dialect, 'type': 'invalid-schema-type'}))
    monkeypatch.setattr(spec_registry, 'SPECS_ROOT', tmp_path)
    spec_registry._schemas.cache_clear()
    assert spec_registry._schemas.cache_info().currsize == 0

    def replacement_callback(*args, **kwargs):
        raise AssertionError('Rejected initialization must not execute a replacement callback')

    with pytest.raises(SchemaError):
        initialize(replacement_callback)
    assert formation._state.keys() == previous.keys()
    assert all(formation._state[key] is value for key, value in previous.items())
    assert spec_registry._schemas.cache_info().currsize == 0
