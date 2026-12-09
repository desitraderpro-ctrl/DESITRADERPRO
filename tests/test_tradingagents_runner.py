"""Source isolation and original graph contract tests; fixtures are not market performance."""
import copy
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip('langchain_core')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'vendor' / 'TradingAgents'))

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import Runnable, RunnableLambda
from tradingagents.graph.propagation import Propagator

from desitraderpro.institutional.tradingagents_runner import (
    AGENT_NAMES,
    SourceEvidence,
    _decision,
    _validate_context,
    build_source_graph,
    run_review,
)


def context(instrument='BTCUSDT', direction='BUY'):
    return {'candidate_id': 'fixture-candidate', 'instrument': instrument,
            'source': 'tradfye' if instrument == 'BTCUSDT' else 'heatcharting',
            'timeframe': 'M1', 'config_generation': 2, 'source_timestamp_ms': 1794900000000,
            'candidate': {'direction': direction, 'entry_reference': 100, 'stop_reference': 99},
            'market': {'fixture': True, 'last_price': 100, 'bars': [], 'footprint': []}}


class FixtureLLM(Runnable):
    """Deterministic test double: exercises upstream factories/edges, no inference claim."""
    def __init__(self, direction='Buy', rating=None, tools=False, entry=100, stop=99):
        self.direction = direction
        self.rating = rating or direction
        self.tools = tools
        self.entry, self.stop = entry, stop
        self.prompts = []

    def invoke(self, value, config=None, **kwargs):
        self.prompts.append(str(value))
        return AIMessage(content='Fixture analyst report: source evidence only; unavailable facts unavailable.')

    def bind_tools(self, tools, **kwargs):
        def invoke(value):
            messages = value.to_messages() if hasattr(value, 'to_messages') else value
            if self.tools and isinstance(messages, list) and not any(isinstance(m, ToolMessage) for m in messages):
                selected = next((t for t in tools if t.name == 'get_verified_market_snapshot'), None)
                if selected is not None:
                    properties = selected.args
                    arguments = {}
                    for key, spec in properties.items():
                        if key in ('symbol', 'ticker'):
                            arguments[key] = 'BTCUSDT'
                        elif 'date' in key:
                            arguments[key] = '2026-11-17'
                        elif 'default' in spec:
                            arguments[key] = spec['default']
                    return AIMessage(content='', tool_calls=[{'name': selected.name, 'args': arguments,
                                                              'id': 'fixture-source-tool'}])
            return self.invoke(value)
        return RunnableLambda(invoke)

    def with_structured_output(self, schema, **kwargs):
        def invoke(value):
            self.prompts.append(str(value))
            fields = {'recommendation': self.direction, 'rationale': 'Fixture research evidence',
                      'strategic_actions': 'Review supplied references only',
                      'action': self.direction, 'reasoning': 'Fixture price structure',
                      'entry_price': self.entry, 'stop_loss': self.stop,
                      'rating': self.rating, 'executive_summary': 'Fixture review',
                      'investment_thesis': 'Fixture debate evidence',
                      'overall_band': 'Neutral', 'overall_score': 5, 'confidence': 'low',
                      'narrative': 'Unavailable authorized sentiment data; fixture report only.'}
            return schema.model_validate({key: fields[key] for key in schema.model_fields if key in fields})
        return RunnableLambda(invoke)


def execute(ctx, llm):
    graph, evidence, telemetry = build_source_graph(ctx, llm, llm, {'max_tool_rounds': 2})
    initial = Propagator().create_initial_state(ctx['instrument'], '2026-11-17',
                                              asset_type='crypto', instrument_context=json.dumps(ctx))
    state = graph.invoke(initial, config={'recursion_limit': 100})
    return _decision(state, telemetry, ctx), evidence, telemetry


@pytest.mark.parametrize('instrument', ['BTCUSDT', 'XAUUSD'])
@pytest.mark.parametrize('direction', ['BUY', 'SELL'])
def test_all_original_agent_nodes_execute_in_the_original_graph(instrument, direction, monkeypatch):
    import tradingagents.agents.analysts.sentiment_analyst as upstream_sentiment
    original = upstream_sentiment.fetch_reddit_posts

    def forbidden(*args, **kwargs):
        raise AssertionError('External vendor must never be called')

    monkeypatch.setattr(upstream_sentiment, 'fetch_reddit_posts', forbidden)
    ctx = context(instrument, direction)
    before = copy.deepcopy(ctx)
    result, _, telemetry = execute(ctx, FixtureLLM(direction.capitalize()))
    assert result['status'] == 'APPROVED'
    assert result['direction'] == direction
    assert set(telemetry.rows) == set(AGENT_NAMES)
    assert all(row['status'] == 'COMPLETED' for row in telemetry.rows.values())
    assert all(row['analysis_completed'] >= 1 for row in telemetry.rows.values())
    assert result['references']['entry_reference'] == 100
    assert result['reports']['Trader']['entry_price'] == 100
    assert result['execution_enabled'] is False
    assert ctx == before
    assert upstream_sentiment.fetch_reddit_posts is forbidden
    assert original is not forbidden


def test_original_market_analyst_executes_source_bound_tool():
    result, evidence, _ = execute(context(), FixtureLLM(tools=True))
    assert result['status'] == 'APPROVED'
    assert any(row['tool'] == 'get_verified_market_snapshot' for row in evidence.calls)


@pytest.mark.parametrize('action,rating,status', [
    ('Sell', 'Sell', 'REJECTED'), ('Buy', 'Sell', 'REJECTED'),
    ('Hold', 'Hold', 'NO_TRADE'), ('Buy', 'Overweight', 'NO_TRADE'),
])
def test_original_trader_and_pm_must_both_approve_same_direction(action, rating, status):
    result, _, _ = execute(context(), FixtureLLM(action, rating))
    assert result['status'] == status


def test_source_tools_report_missing_fields_and_never_fallback():
    evidence = SourceEvidence(context())
    for name in ('get_indicators', 'get_news', 'get_global_news', 'get_macro_indicators',
                 'get_fundamentals', 'get_prediction_markets', 'get_balance_sheet',
                 'fetch_stocktwits_messages', 'fetch_reddit_posts'):
        result = json.loads(evidence.read(name))
        assert result['available'] is False
        assert result['source'] == 'tradfye'
        assert result['instrument'] == 'BTCUSDT'
    mismatch = json.loads(evidence.read('get_verified_market_snapshot', {'ticker': 'XAUUSD'}))
    assert mismatch['reason'] == 'INSTRUMENT_MISMATCH'


@pytest.mark.parametrize('changes', [
    {'source': 'heatcharting'}, {'timeframe': 'M5'},
    {'candidate': {'instrument': 'XAUUSD'}}, {'market': {'source': 'heatcharting'}},
    {'events': [{'source': 'heatcharting', 'instrument': {'canonical_symbol': 'BTCUSDT'}}]},
    {'events': [{'source': 'tradfye', 'instrument': {'canonical_symbol': 'XAUUSD'}}]},
    {'market': {'metrics': {'sources': [{'source': 'heatcharting'}]}}},
])
def test_cross_instrument_source_or_timeframe_context_is_rejected(changes):
    with pytest.raises(ValueError):
        _validate_context({**context(), **changes})


def test_independent_graphs_do_not_share_tools_or_reports():
    btc, btc_evidence, _ = execute(context(), FixtureLLM())
    xau, xau_evidence, _ = execute(context('XAUUSD', 'SELL'), FixtureLLM('Sell'))
    assert btc['direction'] == 'BUY' and xau['direction'] == 'SELL'
    assert btc_evidence.context['source'] == 'tradfye'
    assert xau_evidence.context['source'] == 'heatcharting'
    assert btc_evidence.calls is not xau_evidence.calls


def test_actual_pipeline_context_uses_bias_and_stop_references():
    ctx = context()
    ctx['candidate'] = {'bias': 'BUY', 'entry': 100, 'stop': 99, 'targets': [{'price': 101}]}
    ctx['events'] = [{'source': 'tradfye', 'instrument': {'canonical_symbol': 'BTCUSDT',
                                                       'tick_size': 0.1}}]
    result, _, _ = execute(ctx, FixtureLLM())
    assert result['status'] == 'APPROVED'
    assert result['direction'] == 'BUY'
    assert result['references']['stop'] == 99


@pytest.mark.parametrize('entry,stop', [(999999, 99), (100, 1), (None, 1)])
def test_original_trader_cannot_invent_or_override_candidate_references(entry, stop):
    result, _, _ = execute(context(), FixtureLLM(entry=entry, stop=stop))
    assert result['status'] == 'REJECTED'
    assert result['reference_conflicts']
    assert result['references']['entry_reference'] == 100


def test_original_visual_context_reviews_never_become_actionable_signals():
    ctx = context()
    ctx['review_kind'] = 'VISUAL_CONTEXT'
    ctx['candidate'] = {'bias': None, 'entry': None, 'stop': None, 'targets': []}
    ctx['market'] = {'instrument': 'BTCUSDT', 'source': 'tradfye',
                     'observed_price': 100, 'data_quality': 'BROWSER_VISIBLE_OBSERVATION'}
    result, evidence, telemetry = execute(ctx, FixtureLLM('Buy', tools=True, entry=999999, stop=1))
    assert all(row['analysis_completed'] for row in telemetry.rows.values())
    assert result['status'] == 'CONTEXT_REVIEWED'
    assert result['review_kind'] == 'VISUAL_CONTEXT'
    assert result['direction'] is None
    assert result['actionable'] is False
    assert result['references']['stop'] is None
    assert result['final_rating'] == 'Buy'
    assert 'entry_price' not in result['reports']['Trader']
    assert result['unverified_reports']['Trader']['output']['entry_price'] == 999999
    assert not any(row['tool'] == 'get_verified_market_snapshot' for row in evidence.calls)


def test_ollama_original_clients_disable_thinking_for_the_local_cpu_runtime(monkeypatch):
    import tradingagents.llm_clients

    models = []

    class Client:
        def __init__(self):
            self.model = FixtureLLM()
            self.model.reasoning_effort = None
            models.append(self.model)

        def get_llm(self):
            return self.model

    monkeypatch.setattr(tradingagents.llm_clients, 'create_tier_client', lambda *args, **kwargs: Client())
    result = run_review(context(), {'provider': 'ollama', 'quick_model': 'fixture',
                                    'deep_model': 'fixture', 'backend_url': 'http://127.0.0.1:11434/v1'})
    assert result['status'] == 'APPROVED'
    assert len(models) == 2
    assert all(model.reasoning_effort == 'none' for model in models)
    assert all(model.extra_body == {'max_tokens': 768} for model in models)


def test_ollama_supported_token_cap_reaches_original_sdk_wire_request():
    import httpx
    from tradingagents.default_config import DEFAULT_CONFIG
    from tradingagents.llm_clients import create_tier_client

    requests = []

    def transport(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            'id': 'fixture-chat', 'object': 'chat.completion', 'created': 1,
            'model': 'qwen3:1.7b', 'choices': [{'index': 0, 'finish_reason': 'stop',
                                             'message': {'role': 'assistant', 'content': 'fixture'}}],
            'usage': {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2},
        })

    config = {**DEFAULT_CONFIG, 'llm_provider': 'ollama', 'quick_think_provider': None,
              'quick_think_llm': 'qwen3:1.7b', 'backend_url': 'http://127.0.0.1:11434/v1',
              'max_tokens': 128}
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        llm = create_tier_client(config, 'quick', http_client=client).get_llm()
        llm.reasoning_effort = 'none'
        llm.extra_body = {'max_tokens': 128}
        assert llm.invoke('fixture prompt').content == 'fixture'
    assert requests[0]['max_tokens'] == 128
    assert requests[0]['max_completion_tokens'] == 128
    assert requests[0]['reasoning_effort'] == 'none'


# Exact unsupported claims observed in the real timed-out Ollama acceptance.
# Replaying these strings checks containment, not model accuracy or performance.
UNSUPPORTED_PROSE = (
    'The price is hovering near the 200-day moving average (200 SMA). '
    'The price data is sourced from tradfye, a cryptocurrency exchange. '
    'BTCUSDT sentiment analysis based on three complementary data sources: '
    'news headlines, StockTwits messages, and Reddit posts.'
)


class HallucinatingLLM(FixtureLLM):
    def invoke(self, value, config=None, **kwargs):
        self.prompts.append(str(value))
        return AIMessage(content=UNSUPPORTED_PROSE)

    def with_structured_output(self, schema, **kwargs):
        original = super().with_structured_output(schema, **kwargs)

        def invoke(value):
            result = original.invoke(value)
            data = result.model_dump(mode='json')
            for key in ('rationale', 'strategic_actions', 'reasoning', 'executive_summary',
                        'investment_thesis', 'narrative'):
                if key in data:
                    data[key] = UNSUPPORTED_PROSE
            return schema.model_validate(data)

        return RunnableLambda(invoke)


def test_real_ollama_hallucinations_are_quarantined_before_debate_and_publication():
    llm = HallucinatingLLM()
    result, _, telemetry = execute(context(), llm)
    assert result['status'] == 'APPROVED'  # Opinion on the fixture's qualified references only.
    assert all(row['analysis_completed'] for row in telemetry.rows.values())
    for prompt in llm.prompts:
        assert UNSUPPORTED_PROSE not in prompt
    for row in result['agents']:
        assert UNSUPPORTED_PROSE not in row['report']
        assert 'SOURCE-BOUND EVIDENCE SUMMARY' in row['report']
        assert UNSUPPORTED_PROSE in row['unverified_report']
        assert row['unverified_report'].startswith('UNVERIFIED MODEL OUTPUT.')
    assert UNSUPPORTED_PROSE not in result['final_trade_decision']
    assert UNSUPPORTED_PROSE not in json.dumps(result['reports'])
    assert UNSUPPORTED_PROSE in json.dumps(result['unverified_reports'])
    assert result['reports']['Trader'] == {'action': 'Buy', 'entry_price': 100, 'stop_loss': 99}
    assert 'reasoning' not in result['reports']['Trader']
    assert all(row['verification'] == 'UNVERIFIED_MODEL_OUTPUT'
               for row in result['unverified_reports'].values())


def test_invented_references_are_not_passed_to_risk_agents_as_proposed_levels():
    llm = HallucinatingLLM(entry=999999, stop=1)
    result, _, _ = execute(context(), llm)
    assert result['status'] == 'REJECTED'
    assert result['reference_conflicts']
    assert 'entry_price' not in result['reports']['Trader']
    assert 'stop_loss' not in result['reports']['Trader']
    assert not any('999999' in prompt for prompt in llm.prompts)
    assert result['unverified_reports']['Trader']['output']['entry_price'] == 999999


def test_free_text_fallback_cannot_approve_a_signal_without_typed_proposals():
    class FreeTextLLM(FixtureLLM):
        def with_structured_output(self, *args, **kwargs):
            raise NotImplementedError

        def invoke(self, value, config=None, **kwargs):
            self.prompts.append(str(value))
            return AIMessage(content='Rating: Buy\nAction: Buy\n' + UNSUPPORTED_PROSE)

    result, _, _ = execute(context(), FreeTextLLM())
    assert result['status'] == 'NO_TRADE'
    assert result['actionable'] is False
    assert UNSUPPORTED_PROSE not in result['final_trade_decision']
