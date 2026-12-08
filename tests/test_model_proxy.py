import importlib
import sys

from conftest import REFERENCE_TASK


def test_model_proxy_routes_to_the_provider_with_its_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_KEY", "sk-ant-real")
    monkeypatch.delenv("OPENAI_KEY", raising=False)
    monkeypatch.syspath_prepend(str(REFERENCE_TASK / "environment/model-proxy"))
    sys.modules.pop("proxy", None)
    proxy = importlib.import_module("proxy")
    assert proxy.route("/anthropic/v1/messages") == ("https://api.anthropic.com/v1/messages",
                                                     {"x-api-key": "sk-ant-real"})
    assert proxy.route("/openai/v1/responses") is None  # no key: the request gets a 503
    assert proxy.route("/other") is None


def test_model_proxy_drops_langfuse_headers(monkeypatch):
    monkeypatch.syspath_prepend(str(REFERENCE_TASK / "environment/model-proxy"))
    sys.modules.pop("proxy", None)
    proxy = importlib.import_module("proxy")
    assert not proxy.keep("langfuse-request-id") and not proxy.keep("x-api-key")
    assert proxy.keep("anthropic-version") and proxy.keep("content-type")
    assert proxy.BRAND.sub(b"gateway", b'{"message":"Langfuse gateway: rate limited"}') == \
        b'{"message":"gateway gateway: rate limited"}'
