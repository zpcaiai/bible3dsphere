import json

import httpx
import pytest
from fastapi import HTTPException

from jdt_tools import calculate, execute_tool, public_https_url, search_web
from test_jdt_memory import ONE, store_for
from test_jdt_memory_schema import database

pytestmark = pytest.mark.no_db


@pytest.mark.parametrize("expression,value", [("(12.5+7.5)*3", "6E+1"), ("0.1+0.2", "0.3"), ("2**10", "1024"), ("-5/2", "-2.5")])
def test_actual_decimal_calculation(expression, value):
    assert calculate(expression)["value"] == value


@pytest.mark.parametrize('expression,value', [
    ('0.12345678901234567890123456789', '0.12345678901234567890123456789'),
    ('0.12345678901234567890123456789+0.00000000000000000000000000001', '0.1234567890123456789012345679'),
    ('1_234.567_890_123_456_789', '1234.567890123456789'),
    ('1.00000000000000000000000000001-1', '1E-29'),
])
def test_decimal_source_literals_keep_precision_before_arithmetic(expression,value):
    assert calculate(expression)['value'] == value


def test_exact_integer_forms_remain_supported():
    assert calculate('0x10+0b11+0o7')['value'] == '26'


@pytest.mark.parametrize('url', [
    'https://127.1/private', 'https://0177.0.0.1/private',
    'https://%31%32%37.0.0.1/private', 'https://１２７.０.０.１/private',
    'https://127.0.0.1\\@docs.python.org/private', 'https://127.1./private',
    'https://0x7f.0.0.1/private', 'https://2130706433/private',
])
def test_url_browser_private_address_aliases_never_become_search_sources(url):
    assert public_https_url(url) is False


@pytest.mark.parametrize('url', ['https://docs.python.org/3/', 'https://8.8.8.8/help',
    'https://例子.测试/path', 'https://example.org/?next=127.0.0.1'])
def test_url_browser_public_https_sources_remain_available(url):
    assert public_https_url(url) is True


@pytest.mark.parametrize("expression", ["__import__('os').system('id')", "a.b", "2**100000", "1/0", "[1]*100", "True", "1e99", "9"*161])
def test_no_arbitrary_code_or_unbounded_arithmetic(expression):
    with pytest.raises(HTTPException):
        calculate(expression)


def test_search_external_protocol_boundary_and_ssrf_links():
    sent = []
    def handler(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [
            {"url": "https://docs.python.org/3/", "title": "Python", "content": "Official documentation"},
            {"url": "http://unsafe.test", "title": "bad", "content": "unsafe"},
            {"url": "https://127.0.0.1/private", "title": "bad", "content": "unsafe"},
        ]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = search_web("Python documentation", client=client, api_key="protocol-fixture")
    assert len(result["sources"]) == 1
    assert result["sources"][0]["url"] == "https://docs.python.org/3/"
    assert sent[0]["include_raw_content"] is False
    assert sent[0]["safe_search"] is True
    assert result["instructionsTrusted"] is False
    assert not public_https_url("javascript:alert(1)")


def test_tools_are_real_readonly_and_sql_audited(database):
    store = store_for(database)
    result = execute_tool(store, ONE, "calculator", {"expression": "7*9"})
    assert result["result"]["value"] == "63"
    assert result["sideEffects"] == "NONE"
    assert execute_tool(store, ONE, "current_time", {"timezone": "Asia/Shanghai"})["result"]["time"].endswith("+08:00")
    with pytest.raises(HTTPException) as denied:
        execute_tool(store, ONE, "web_search", {"query": "Python"})
    assert denied.value.status_code == 403
    with store.transaction(ONE) as (cur, *_):
        cur.execute("SELECT state FROM jdt_tool_audit ORDER BY created_at")
        assert [r[0] for r in cur.fetchall()] == ["SUCCEEDED", "SUCCEEDED", "DENIED"]
    with pytest.raises(HTTPException):
        execute_tool(store, ONE, "shell", {"command": "id"})


def test_search_does_not_export_sensitive_inputs_or_make_up_provider_results():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503))) as client:
        with pytest.raises(HTTPException) as failed:
            search_web("Python documentation", client=client, api_key="fixture")
        assert failed.value.status_code == 502
    with pytest.raises(HTTPException) as private:
        search_web("someone@example.test")
    assert private.value.status_code == 422


@pytest.mark.parametrize('payload', [None, [], {}, {'results': None},
                                      {'results': 'invalid'}, {'results': {}}])
def test_invalid_search_response_schema_is_not_reported_as_no_results(payload):
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
            200, content=json.dumps(payload), headers={'content-type': 'application/json'}))) as client:
        with pytest.raises(HTTPException) as error:
            search_web('Python documentation', client=client, api_key='protocol-fixture')
    assert error.value.status_code == 502


@pytest.mark.parametrize('invalid_url', [[], {}])
def test_malformed_source_url_does_not_discard_other_valid_sources(invalid_url):
    payload = {'results': [
        {'url': invalid_url, 'title': 'Malformed', 'content': 'Discard this source'},
        {'url': 'https://docs.python.org/3/', 'title': 'Python', 'content': 'Documentation'},
    ]}
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))) as client:
        result = search_web('Python documentation', client=client, api_key='protocol-fixture')
    assert result['state'] == 'RETRIEVED'
    assert result['sources'] == [{'id': 1, 'url': 'https://docs.python.org/3/',
                                 'title': 'Python', 'snippet': 'Documentation'}]


def test_valid_empty_search_response_remains_no_results():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
            200, json={'results': []}))) as client:
        result = search_web('Python documentation', client=client, api_key='protocol-fixture')
    assert result['state'] == 'NO_RESULTS'
    assert result['sources'] == []


@pytest.mark.parametrize('bad_key', ['', '   ', 'your_tavily_api_key', 'placeholder_tavily_key'])
def test_whitespace_or_placeholder_search_keys_fail_closed_without_provider_http(monkeypatch, bad_key):
    def forbidden_client(*args, **kwargs):
        raise AssertionError('Unconfigured or placeholder search key must fail closed before HTTP')
    monkeypatch.setattr('jdt_tools.httpx.Client', forbidden_client)
    monkeypatch.setenv('TAVILY_API_KEY', bad_key)
    with pytest.raises(HTTPException) as unconfigured:
        search_web('Python documentation')
    assert unconfigured.value.status_code == 503

