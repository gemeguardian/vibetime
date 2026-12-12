from vibetime.models import group_models, matches, model_family
from vibetime.timeutil import duration_obj


def key(n):
    return model_family(n)[0]


def test_variants_share_a_family():
    assert key("gemini-3.8-flash-high") == key("gemini-3.8-flash") == "gemini-3.8-flash"
    ds = {key(n) for n in ("DeepSeek-V4.1-Flash", "DeepSeek-V4.1-Flash-1017", "deepseek-v4.1-flash-uncensored",
                           "deepseek-v4.1-flash-free")}
    assert ds == {"deepseek-v4.1-flash"}
    assert model_family("DeepSeek-V4.1-Flash-1017")[1] == "DeepSeek V4.1 Flash"
    assert key("claude_sonnet_5_5") == key("claude-sonnet-5.5")
    assert key("claude-opus-4-6-thinking-high") == "claude-opus-4.6"
    assert key("claude-sonnet-4-5-20250929") == "claude-sonnet-4.5"
    assert key("claude-opus-5[1m]") == "claude-opus-5"
    assert key("gpt-5.6-terra-fast") == "gpt-5.6-terra"


def test_different_models_stay_apart():
    assert key("deepseek-v4-flash") != key("deepseek-v4.1-flash")
    assert key("gemini-3.7-flash") != key("gemini-3.8-flash")
    assert key("gpt-5.6-sol") != key("gpt-5.6-terra")
    assert key("gpt-5.4-mini") != key("gpt-5.4")
    assert key("qwen3.8-max") == "qwen3.8-max"
    assert key("deepseek-chat") == "deepseek-chat"
    assert key("llama-3.1-405b") == "llama-3.1-405b"


def test_custom_models_keep_their_name():
    assert model_family("MyCoolModel-v2-free") == ("mycoolmodel-v2", "MyCoolModel-v2")
    assert model_family("big-pickle") == ("big-pickle", "big-pickle")
    assert model_family(None) is None


def test_group_and_filter():
    acc = {"gemini-3.8-flash-high": 3_600_000, "gemini-3.8-flash": 600_000, None: 60_000, "grok-4.5": 120_000}
    out = group_models(acc, 4_380_000, duration_obj, "en")
    assert [x["name"] for x in out] == ["gemini-3.8-flash", "grok-4.5", "Unknown"]
    g = out[0]
    assert g["label"] == "Gemini 3.8 Flash" and g["total_seconds"] == 4200
    assert [v["name"] for v in g["variants"]] == ["gemini-3.8-flash-high", "gemini-3.8-flash"]
    assert matches("gemini-3.8-flash-high", ["gemini-3.8-flash"])
    assert matches("gemini-3.8-flash-high", ["gemini-3.8-flash-high"])
    assert not matches("gemini-3.7-flash", ["gemini-3.8-flash"])
