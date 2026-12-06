"""A closed, read-only tool registry; remote results never become instructions."""
import ast
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, localcontext
import ipaddress
import os
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
import httpx

from jdt_memory import SENSITIVE, identity
from crisis_engine import triage

TOOLS = ("calculator", "current_time", "web_search")
TAVILY_URL = "https://api.tavily.com/search"


def calculate(expression):
    if not isinstance(expression, str) or not expression.strip() or len(expression) > 160:
        raise HTTPException(422, "请输入不超过160字符的算式")
    try:
        tree = ast.parse(expression, mode="eval")
        if len(list(ast.walk(tree))) > 48:
            raise ValueError("expression complexity")

        def evaluate(node):
            if isinstance(node, ast.Constant) and type(node.value) in (int, float):
                literal = ast.get_source_segment(expression, node) if type(node.value) is float else str(node.value)
                result = Decimal(literal)
            elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                value = evaluate(node.operand)
                result = value if isinstance(node.op, ast.UAdd) else -value
            elif isinstance(node, ast.BinOp):
                left, right = evaluate(node.left), evaluate(node.right)
                if isinstance(node.op, ast.Add):
                    result = left + right
                elif isinstance(node.op, ast.Sub):
                    result = left - right
                elif isinstance(node.op, ast.Mult):
                    result = left * right
                elif isinstance(node.op, ast.Div):
                    result = left / right
                elif isinstance(node.op, ast.Mod):
                    result = left % right
                elif isinstance(node.op, ast.Pow) and right == right.to_integral_value() and abs(right) <= 12:
                    result = left ** int(right)
                else:
                    raise ValueError("unsupported operation")
            else:
                raise ValueError("only arithmetic nodes are allowed")
            if not result.is_finite() or abs(result) > Decimal("1e30"):
                raise ValueError("numeric bound")
            return result

        with localcontext() as context:
            context.prec = 30
            value = evaluate(tree.body)
            return {"expression": expression, "value": str(value.normalize()), "precision": 30}
    except (SyntaxError, ValueError, DecimalException, OverflowError, RecursionError):
        raise HTTPException(422, "算式无效或超出安全计算范围") from None


def public_https_url(value):
    if not isinstance(value, str) or len(value) > 2048 or '\\' in value or any(ord(c) <= 32 for c in value):
        return False
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").encode('idna').decode('ascii').lower().rstrip(".")
        if parsed.scheme != "https" or not host or parsed.username or parsed.password or parsed.port not in (None, 443):
            return False
        if '%' in host:
            return False
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            return False
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            # Browsers interpret numeric final labels as legacy IPv4, including
            # octal, hex and shortened addresses. Do not treat them as DNS names.
            last = host.rsplit('.', 1)[-1]
            if last.isdecimal() or last.startswith('0x'):
                return False
            return "." in host
        return address.is_global
    except (ValueError, TypeError):
        return False


def search_web(query, *, client=None, api_key=None):
    if not isinstance(query, str) or not 2 <= len(query.strip()) <= 200:
        raise HTTPException(422, "请输入2到200字符的公开检索关键词")
    query = query.strip()
    if SENSITIVE.search(query) or triage(query)["riskLevel"] != "green":
        raise HTTPException(422, "检索仅接受公开关键词，请移除个人身份、健康或危机叙述")
    raw_key = api_key if api_key is not None else os.getenv("TAVILY_API_KEY", "")
    key = raw_key.strip() if isinstance(raw_key, str) else ""
    if not key or key.startswith(("your_", "placeholder")):
        raise HTTPException(503, "联网检索尚未配置")
    owned = client is None
    client = client or httpx.Client(timeout=12, follow_redirects=False)
    try:
        response = client.post(TAVILY_URL, headers={"Authorization": f"Bearer {key}"}, json={
            "query": query, "search_depth": "basic", "max_results": 5,
            "include_answer": False, "include_raw_content": False,
            "include_images": False, "safe_search": True, "auto_parameters": False,
        })
        response.raise_for_status()
        if len(response.content) > 512000:
            raise ValueError("provider response bound")
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise ValueError("invalid search response schema")
        sources = []
        seen = set()
        for item in data["results"][:10]:
            if not isinstance(item, dict):
                continue
            url = item.get("url", "")
            title, content = item.get("title"), item.get("content")
            if not public_https_url(url) or url in seen or not isinstance(title, str) or not isinstance(content, str):
                continue
            seen.add(url)
            sources.append({"id": len(sources) + 1, "url": url, "title": title[:180], "snippet": content[:480]})
            if len(sources) == 5:
                break
        return {"query": query, "sources": sources, "retrievedAt": datetime.now(timezone.utc).isoformat(),
                "provider": "tavily", "state": "RETRIEVED" if sources else "NO_RESULTS",
                "instructionsTrusted": False}
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        raise HTTPException(502, "联网检索失败，本次没有已确认的搜索结果") from None
    finally:
        if owned:
            client.close()


def execute_tool(store, user, tool, arguments, *, search_consent=False, search_client=None, search_key=None):
    identity(user)
    if not isinstance(arguments, dict) or len(str(arguments)) > 1000 or tool not in TOOLS:
        raise HTTPException(422, "不支持的工具或参数")
    audit_id = store.audit(user, tool, arguments, "STARTED")
    try:
        if tool == "calculator" and set(arguments) == {"expression"}:
            result = calculate(arguments["expression"])
        elif tool == "current_time" and set(arguments) <= {"timezone"}:
            name = arguments.get("timezone", "Asia/Shanghai")
            if not isinstance(name, str) or len(name) > 60:
                raise HTTPException(422, "无效的时区")
            try:
                result = {"timezone": name, "time": datetime.now(ZoneInfo(name)).isoformat()}
            except (ZoneInfoNotFoundError, ValueError):
                raise HTTPException(422, "无效的时区") from None
        elif tool == "web_search" and set(arguments) == {"query"}:
            if search_consent is not True:
                raise HTTPException(403, "请先同意将公开检索关键词发送给搜索服务")
            result = search_web(arguments["query"], client=search_client, api_key=search_key)
        else:
            raise HTTPException(422, "工具参数不匹配")
    except HTTPException as exc:
        store.audit(user, tool, arguments, "DENIED" if exc.status_code in (401, 403, 422) else "FAILED", audit_id)
        raise
    store.audit(user, tool, arguments, "SUCCEEDED", audit_id)
    return {"tool": tool, "result": result, "auditId": audit_id, "sideEffects": "NONE"}
