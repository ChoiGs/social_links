from anthropic.types.beta import BetaUsage

from social_links.claude import TokenUsage


def test_usage_sums_iterations_when_present() -> None:
    usage = BetaUsage.model_validate(
        {
            "input_tokens": 500,
            "output_tokens": 100,
            "iterations": [
                {
                    "type": "message",
                    "input_tokens": 1000,
                    "output_tokens": 200,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 0,
                },
                {
                    "type": "fallback_message",
                    "model": "claude-opus-4-8",
                    "input_tokens": 500,
                    "output_tokens": 100,
                    "cache_creation_input_tokens": 0,
                    "cache_read_input_tokens": 300,
                },
            ],
            "server_tool_use": {"web_search_requests": 2, "web_fetch_requests": 3},
        }
    )
    total = TokenUsage()
    total.add(usage)

    assert (total.input_tokens, total.output_tokens, total.cache_read_tokens) == (1500, 300, 300)
    assert (total.web_searches, total.web_fetches) == (2, 3)


def test_cost_and_description() -> None:
    usage = TokenUsage(input_tokens=100_000, output_tokens=10_000, web_searches=3)

    assert round(usage.cost_usd, 2) == 0.63  # 0.40 + 0.20 + 0.03
    assert usage.describe() == "입력 100,000 · 출력 10,000 토큰, 검색 3회 · 페이지 0회, 약 $0.63"


def test_usages_add_up() -> None:
    total = TokenUsage(input_tokens=1, web_fetches=1) + TokenUsage(input_tokens=2, output_tokens=5)
    assert (total.input_tokens, total.output_tokens, total.web_fetches) == (3, 5, 1)
