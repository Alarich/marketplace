import json
from datetime import timedelta

import pytest

from test_aiusage_accounting import load_aiusage

MODEL = "mai-code-2-flash"
RATES = {"input_cost_per_token": 0.000002, "output_cost_per_token": 0.000004}
PRICES = {f"github_copilot/{MODEL}": RATES}


def test_copilot_pricing_fallback_preserves_existing_rate_precedence():
    aiusage = load_aiusage()
    assert (
        aiusage.resolve_model_pricing(PRICES, "microsoft", MODEL, tool="copilot")
        == RATES
    )
    assert (
        aiusage.resolve_model_pricing(PRICES, "microsoft", MODEL, tool="codex") is None
    )
    assert (
        aiusage.resolve_model_pricing(PRICES, "github_copilot", MODEL, tool="codex")
        == RATES
    )
    assert (
        aiusage.resolve_model_pricing(
            PRICES, "", f"github_copilot/{MODEL}", tool="codex"
        )
        == RATES
    )

    existing_rates = {"input_cost_per_token": 0.000001}
    pricing = {**PRICES, f"microsoft/{MODEL}": existing_rates}
    assert (
        aiusage.resolve_model_pricing(pricing, "microsoft", MODEL, tool="copilot")
        == existing_rates
    )


def test_copilot_sync_prices_new_rows_and_heals_only_eligible_history(
    tmp_path, monkeypatch, capsys
):
    aiusage = load_aiusage()
    conn = aiusage.open_db(tmp_path / "usage.db")
    today = aiusage._today_utc().date()
    historic = (today - timedelta(days=90)).isoformat()
    current = today.isoformat()
    for tool, host, price in (
        ("copilot", "example", 0),
        ("copilot", "priced", 12),
        ("codex", "example", 0),
    ):
        aiusage.upsert_daily_row(
            conn,
            date=historic,
            host=host,
            tool=tool,
            provider="microsoft",
            model=MODEL,
            tokens={"input_tokens": 1000},
            cost_usd=price,
            source_raw="{}",
            last_ingested_at="x",
            today=current,
        )
    conn.commit()
    assert aiusage.unpriced_models(conn, PRICES) == [MODEL]
    monkeypatch.setattr(aiusage, "load_litellm_pricing", lambda **_: PRICES)
    monkeypatch.setattr(aiusage, "pricing_cache_age_seconds", lambda: 0.0)
    monkeypatch.setattr(
        aiusage,
        "_read_pricing_cache",
        lambda: (PRICES, aiusage._today_utc()),
    )
    monkeypatch.setattr(
        aiusage,
        "run_local_reader",
        lambda *_: {
            "exit_code": 0,
            "stdout": json.dumps(
                {
                    "daily": [
                        {
                            "date": current,
                            "provider": "microsoft",
                            "model": MODEL,
                            "input_tokens": 10000,
                        }
                    ]
                }
            ),
            "stderr": "",
        },
    )
    cfg = aiusage.Config(
        hosts=[aiusage.HostCfg("example")],
        tools=[aiusage.ToolCfg("copilot", "true")],
        pricing=aiusage.PricingCfg(),
    )
    day = current.replace("-", "")
    assert aiusage.sync_run(cfg, conn, day, day, None) == 0
    rows = dict(
        conn.execute(
            "SELECT date || '/' || tool || '/' || host, cost_usd FROM daily_usage"
        )
    )
    assert rows == pytest.approx(
        {
            f"{historic}/copilot/example": 0.002,
            f"{historic}/copilot/priced": 12,
            f"{historic}/codex/example": 0,
            f"{current}/copilot/example": 0.02,
        }
    )

    capsys.readouterr()
    assert aiusage.report_run(conn, 1, True) == 0
    report = capsys.readouterr().out
    assert "$0.02" in report
    assert "model(s) unpriced" not in report
